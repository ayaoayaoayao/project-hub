"""Normalized SQLite storage (5 tables), append-only decisions.tsv, and consistent backup."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from project_hub.models import (
    BranchFact,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    VisibilityWatch,
    WorkItemFact,
    format_utc,
)

DB_APPLICATION_ID = 0x50485632  # "PHV2"
DB_USER_VERSION = 2
TSV_HEADER = "ts\ttarget\taction\treason\tsnooze_until\tevidence\n"
CI_FAILURE_STATES = frozenset({"FAILURE", "ERROR", "TIMED_OUT"})
_LOCAL_WORK = """dirty_count > 0 OR untracked_count > 0 OR COALESCE(ahead, 0) > 0
                 OR submodule_dirty > 0 OR submodule_drift > 0"""
DB_SCHEMA_TABLES: dict[str, tuple[str, ...]] = {
    "runs": ("id", "started_at", "source", "repo_count", "gap_count", "duration_ms", "gaps_json"),
    "repos": (
        "full_name",
        "repo_id",
        "is_private",
        "is_archived",
        "is_fork",
        "mode",
        "default_branch",
        "head_sha",
        "ci_state",
        "pushed_at",
        "updated_at",
        "open_issues_count",
        "extra_branches_json",
        "latest_release",
        "url",
        "last_synced_at",
        "sync_gap",
    ),
    "work_items": (
        "item_key",
        "repo",
        "kind",
        "number",
        "title",
        "url",
        "state",
        "is_draft",
        "author",
        "mergeable",
        "ci_state",
        "head_ref",
        "first_seen_at",
        "updated_at",
        "last_seen_at",
        "closed_at",
    ),
    "local_state": (
        "repo",
        "local_path",
        "branch",
        "head_sha",
        "dirty_count",
        "untracked_count",
        "ahead",
        "behind",
        "tracking",
        "submodule_dirty",
        "submodule_drift",
        "last_commit_at",
        "observed_at",
        "sync_gap",
    ),
    "decisions": ("target_key", "action", "reason", "snooze_until", "fingerprint", "created_at"),
}


def storage_contract() -> dict[str, Any]:
    """Runtime introspection contract for SQLite storage and append-only ledger."""
    return {
        "db_file": "project-hub.db",
        "application_id": f"0x{DB_APPLICATION_ID:08X}",
        "user_version": DB_USER_VERSION,
        "journal_mode": "WAL",
        "permissions": {"dir": "0700", "files": "0600"},
        "tables": {name: list(cols) for name, cols in DB_SCHEMA_TABLES.items()},
        "ledger": {
            "file": "decisions.tsv",
            "columns": TSV_HEADER.strip().split("\t"),
            "sanitization": "strips tabs/newlines; prefixes leading =,+,-,@ with single quote",
        },
    }


def _sanitize_tsv_cell(value: str | None) -> str:
    if not value:
        return ""
    cleaned = value.replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
    if cleaned.startswith(("=", "+", "-", "@")):
        return "'" + cleaned
    return cleaned


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"home path must be a regular directory: {path}")
    with suppress(OSError):
        os.chmod(path, 0o700)


class Store:
    def __init__(
        self, home: Path, *, restricted_repos: frozenset[str] = frozenset(),
        expected_private: frozenset[str] = frozenset(),
    ) -> None:
        self.expected_private = expected_private | restricted_repos
        self.restricted_repos = restricted_repos
        self.home = home.expanduser()
        _ensure_private_dir(self.home)
        self.db_path = self.home / "project-hub.db"
        self.tsv_path = self.home / "decisions.tsv"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _bindings(self, conn: sqlite3.Connection) -> set[tuple[int, str]]:
        # An existing snapshot also seeds identity before the first post-upgrade discovery.
        bindings = {
            (row["number"], row["repo"])
            for row in conn.execute("SELECT number, repo FROM work_items WHERE kind='privacy_binding'")
            if row["repo"] in self.expected_private
        }
        for row in conn.execute("SELECT repo_id, full_name FROM repos WHERE repo_id>0"):
            for rule in self._matching_rules(row["full_name"]):
                bindings.add((row["repo_id"], rule))
        return bindings

    def _matching_rules(self, name: str) -> frozenset[str]:
        name = name.lower()
        return self.expected_private.intersection((name, name.rsplit("/", 1)[-1]))

    def protected_ids(self, *, restricted_only: bool = False) -> frozenset[int]:
        with closing(self._connect()) as conn:
            return frozenset(
                rid for rid, rule in self._bindings(conn) if not restricted_only or rule in self.restricted_repos
            )

    def protection_gaps(self, repos: list[RepoFact]) -> list[str]:
        with closing(self._connect()) as conn:
            bindings = self._bindings(conn)
        visible = {repo.repo_id for repo in repos}
        matched = {rule for repo in repos for rule in self._matching_rules(repo.full_name)}
        matched.update(rule for rid, rule in bindings if rid in visible)
        missing = (self.expected_private - matched) | {rule for rid, rule in bindings if rid not in visible}
        return [f"{rule}: protected_repo_missing" for rule in sorted(missing)]

    def cached_gaps(self) -> list[str]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT gaps_json FROM runs WHERE source='remote' ORDER BY id DESC LIMIT 1").fetchone()
            return json.loads(row[0]) if row else []

    def _snapshot(self) -> sqlite3.Connection:
        # Restrict rows before reading titles, counting, or applying LIMIT, even without a new sync.
        conn = self._connect()
        restricted = {rid for rid, rule in self._bindings(conn) if rule in self.restricted_repos}
        conn.create_function(
            "restricted", 2, lambda name, rid: rid in restricted or Config.matches(self.restricted_repos, name)
        )
        conn.executescript("""
            CREATE TEMP VIEW detail_repos AS
                SELECT full_name FROM repos WHERE mode='normal' AND NOT restricted(full_name, repo_id);
            CREATE TEMP VIEW visible_items AS
                SELECT * FROM work_items WHERE repo IN detail_repos;
            CREATE TEMP VIEW visible_locals AS
                SELECT * FROM local_state WHERE repo IN detail_repos;
            BEGIN;
        """)
        return conn

    def _init_db(self) -> None:
        if self.db_path.is_symlink():
            raise ValueError("database path must not be a symlink")
        if not self.db_path.exists():
            fd = os.open(self.db_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            has_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
            if app_id == 0 and version == 0 and not has_tables:
                with conn:
                    conn.execute(f"PRAGMA application_id={DB_APPLICATION_ID}")
                    conn.execute(f"PRAGMA user_version={DB_USER_VERSION}")
                    conn.executescript(
                        """
                        CREATE TABLE runs (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            started_at TEXT NOT NULL,
                            source TEXT NOT NULL,
                            repo_count INTEGER NOT NULL,
                            gap_count INTEGER NOT NULL,
                            duration_ms INTEGER NOT NULL,
                            gaps_json TEXT NOT NULL DEFAULT '[]'
                        );

                        CREATE TABLE repos (
                            full_name TEXT PRIMARY KEY,
                            repo_id INTEGER NOT NULL,
                            is_private INTEGER NOT NULL,
                            is_archived INTEGER NOT NULL,
                            is_fork INTEGER NOT NULL,
                            mode TEXT NOT NULL,
                            default_branch TEXT,
                            head_sha TEXT,
                            ci_state TEXT,
                            pushed_at TEXT,
                            updated_at TEXT,
                            open_issues_count INTEGER NOT NULL,
                            extra_branches_json TEXT NOT NULL,
                            latest_release TEXT,
                            url TEXT,
                            last_synced_at TEXT NOT NULL,
                            sync_gap TEXT
                        );

                        CREATE TABLE work_items (
                            item_key TEXT PRIMARY KEY,
                            repo TEXT NOT NULL,
                            kind TEXT NOT NULL,
                            number INTEGER,
                            title TEXT,
                            url TEXT,
                            state TEXT NOT NULL,
                            is_draft INTEGER NOT NULL DEFAULT 0,
                            author TEXT,
                            mergeable TEXT,
                            ci_state TEXT,
                            head_ref TEXT,
                            first_seen_at TEXT NOT NULL,
                            updated_at TEXT,
                            last_seen_at TEXT NOT NULL,
                            closed_at TEXT
                        );

                        CREATE TABLE local_state (
                            repo TEXT PRIMARY KEY,
                            local_path TEXT NOT NULL,
                            branch TEXT,
                            head_sha TEXT,
                            dirty_count INTEGER NOT NULL,
                            untracked_count INTEGER NOT NULL,
                            ahead INTEGER,
                            behind INTEGER,
                            tracking TEXT NOT NULL,
                            submodule_dirty INTEGER NOT NULL DEFAULT 0,
                            submodule_drift INTEGER NOT NULL DEFAULT 0,
                            last_commit_at TEXT,
                            observed_at TEXT NOT NULL,
                            sync_gap TEXT
                        );

                        CREATE TABLE decisions (
                            target_key TEXT PRIMARY KEY,
                            action TEXT NOT NULL,
                            reason TEXT NOT NULL,
                            snooze_until TEXT,
                            fingerprint TEXT,
                            created_at TEXT NOT NULL
                        );

                        CREATE INDEX idx_work_items_repo_state ON work_items(repo, state);
                        CREATE INDEX idx_work_items_kind_seen ON work_items(kind, last_seen_at);
                        """
                    )
            elif app_id == DB_APPLICATION_ID and version == 1:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute("PRAGMA user_version").fetchone()[0] == 1:
                        conn.execute("ALTER TABLE runs ADD COLUMN gaps_json TEXT NOT NULL DEFAULT '[]'")
                        conn.execute(f"PRAGMA user_version={DB_USER_VERSION}")
            elif (app_id, version) != (DB_APPLICATION_ID, DB_USER_VERSION):
                raise ValueError("unsupported or incompatible project-hub database")
        with suppress(OSError):
            os.chmod(self.db_path, 0o600)

    def has_remote_sync(self) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM runs WHERE source='remote' LIMIT 1").fetchone() is not None

    def _save_visibility(
        self, conn: sqlite3.Connection, repos: list[RepoFact], synced_at: str, publications: dict[int, dict[str, str]]
    ) -> None:
        bindings = self._bindings(conn)
        for repo in repos:
            bindings.update((repo.repo_id, rule) for rule in self._matching_rules(repo.full_name))
        conn.executemany(
            """
            INSERT OR IGNORE INTO work_items (item_key, repo, kind, number, state, first_seen_at, last_seen_at)
            VALUES (?, ?, 'privacy_binding', ?, 'open', ?, ?)
            """,
            ((f"policy:{rid}:{rule}", rule, rid, synced_at, synced_at) for rid, rule in bindings),
        )
        # Seed from pre-upgrade snapshots before overwriting or pruning them.
        conn.execute("""
            INSERT OR IGNORE INTO work_items (item_key, repo, kind, number, state, first_seen_at, last_seen_at)
            SELECT 'private:' || repo_id, full_name, 'private_watch', 1, 'open', last_synced_at, last_synced_at
            FROM repos WHERE is_private=1 AND repo_id>0
        """)
        # Zero means public on first observation, pending explicit review.
        conn.executemany(
            """
            INSERT INTO work_items (item_key, repo, kind, number, state, first_seen_at, last_seen_at)
            VALUES (?, ?, 'private_watch', ?, 'open', ?, ?)
            ON CONFLICT(item_key) DO UPDATE SET
                repo=excluded.repo, number=work_items.number+1, last_seen_at=excluded.last_seen_at,
                state='open', closed_at=NULL
            WHERE excluded.number=1
            """,
            (
                (f"private:{r.repo_id}", r.full_name, int(r.is_private), synced_at, synced_at)
                for r in repos if r.repo_id > 0
            ),
        )
        # Deduplicate by GitHub event ID, never by local acknowledgement time.
        for repo in repos:
            for event_id, occurred in publications.get(repo.repo_id, {}).items():
                inserted = conn.execute(
                    """
                    INSERT OR IGNORE INTO work_items
                        (item_key, repo, kind, number, state, first_seen_at, updated_at, last_seen_at)
                    VALUES (?, ?, 'public_event', ?, 'open', ?, ?, ?)
                    """,
                    (f"publication:{repo.repo_id}:{event_id}", repo.full_name, repo.repo_id,
                     synced_at, occurred, synced_at),
                )
                if inserted.rowcount:
                    conn.execute(
                        "UPDATE work_items SET state='open', number=number+1, closed_at=NULL WHERE item_key=?",
                        (f"private:{repo.repo_id}",),
                    )

    def save_remote(
        self,
        repos: list[RepoFact],
        synced_at: str,
        duration_ms: int,
        *,
        complete_discovery: bool = True,
        publications: dict[int, dict[str, str]] | None = None,
        gaps: list[str] | None = None,
    ) -> int:
        gap_count = sum(1 for r in repos if r.sync_gap)
        active_names = {r.full_name for r in repos}
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._save_visibility(conn, repos, synced_at, publications or {})
            # Local snapshots are keyed by name. Do not transfer one to a new
            # GitHub repository reusing that name, even on a remote-only sync.
            conn.executemany(
                """DELETE FROM local_state WHERE repo IN (
                       SELECT full_name FROM repos WHERE full_name=? AND repo_id<>?)""",
                ((r.full_name, r.repo_id) for r in repos),
            )
            for repo in repos:
                branch_rows = []
                for branch in repo.extra_branches:
                    entry: dict[str, Any] = {"name": branch.name, "committed_at": branch.committed_at}
                    if branch.merged_pr_number is not None and branch.merged_pr_url is not None:
                        entry["merged_pr_number"] = branch.merged_pr_number
                        entry["merged_pr_url"] = branch.merged_pr_url
                    branch_rows.append(entry)
                branches_payload = json.dumps(branch_rows, separators=(",", ":"))
                conn.execute(
                    """
                    INSERT INTO repos (
                        full_name, repo_id, is_private, is_archived, is_fork, mode,
                        default_branch, head_sha, ci_state, pushed_at, updated_at,
                        open_issues_count, extra_branches_json, latest_release, url,
                        last_synced_at, sync_gap
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(full_name) DO UPDATE SET
                        repo_id=excluded.repo_id,
                        is_private=excluded.is_private,
                        is_archived=excluded.is_archived,
                        is_fork=excluded.is_fork,
                        mode=excluded.mode,
                        default_branch=excluded.default_branch,
                        head_sha=excluded.head_sha,
                        ci_state=excluded.ci_state,
                        pushed_at=excluded.pushed_at,
                        updated_at=excluded.updated_at,
                        open_issues_count=excluded.open_issues_count,
                        extra_branches_json=excluded.extra_branches_json,
                        latest_release=excluded.latest_release,
                        url=excluded.url,
                        last_synced_at=excluded.last_synced_at,
                        sync_gap=excluded.sync_gap
                    """,
                    (
                        repo.full_name,
                        repo.repo_id,
                        int(repo.is_private),
                        int(repo.is_archived),
                        int(repo.is_fork),
                        repo.mode,
                        repo.default_branch,
                        repo.head_sha,
                        repo.ci_state,
                        repo.pushed_at,
                        repo.updated_at,
                        repo.open_issues_count,
                        branches_payload,
                        repo.latest_release,
                        repo.url,
                        synced_at,
                        repo.sync_gap,
                    ),
                )

                if repo.mode == "normal":
                    seen_keys: set[str] = set()
                    for item in repo.work_items:
                        seen_keys.add(item.item_key)
                        conn.execute(
                            """
                            INSERT INTO work_items (
                                item_key, repo, kind, number, title, url, state, is_draft,
                                author, mergeable, ci_state, head_ref, first_seen_at, updated_at,
                                last_seen_at, closed_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                            ON CONFLICT(item_key) DO UPDATE SET
                                repo=excluded.repo,
                                kind=excluded.kind,
                                number=excluded.number,
                                title=excluded.title,
                                url=excluded.url,
                                state='open',
                                is_draft=excluded.is_draft,
                                author=excluded.author,
                                mergeable=excluded.mergeable,
                                ci_state=excluded.ci_state,
                                head_ref=excluded.head_ref,
                                updated_at=excluded.updated_at,
                                last_seen_at=excluded.last_seen_at,
                                closed_at=NULL
                            """,
                            (
                                item.item_key,
                                repo.full_name,
                                item.kind,
                                item.number,
                                item.title,
                                item.url,
                                "open",
                                int(item.is_draft),
                                item.author,
                                item.mergeable,
                                item.ci_state,
                                item.head_ref,
                                item.created_at or synced_at,
                                item.updated_at,
                                synced_at,
                            ),
                        )

                    if repo.sync_gap is None:
                        existing_open = conn.execute(
                            """
                            SELECT item_key FROM work_items
                            WHERE repo=? AND kind IN ('pr', 'issue') AND state='open'
                            """,
                            (repo.full_name,),
                        ).fetchall()
                        for row in existing_open:
                            if row["item_key"] not in seen_keys:
                                conn.execute(
                                    "UPDATE work_items SET state='closed', closed_at=? WHERE item_key=?",
                                    (synced_at, row["item_key"]),
                                )

                    if repo.ci_state in CI_FAILURE_STATES:
                        sha_part = (repo.head_sha or "unknown")[:7]
                        branch_part = repo.default_branch or "default"
                        ci_key = f"{repo.full_name}#ci:{branch_part}:{sha_part}"
                        conn.execute(
                            """
                            INSERT INTO work_items (
                                item_key, repo, kind, number, title, url, state, is_draft,
                                author, mergeable, ci_state, head_ref, first_seen_at, updated_at,
                                last_seen_at, closed_at
                            ) VALUES (?, ?, 'ci_failure', NULL, ?, ?, 'open', 0, NULL, NULL, ?, NULL, ?, ?, ?, NULL)
                            ON CONFLICT(item_key) DO UPDATE SET
                                state='open',
                                ci_state=excluded.ci_state,
                                updated_at=excluded.updated_at,
                                last_seen_at=excluded.last_seen_at,
                                closed_at=NULL
                            """,
                            (
                                ci_key,
                                repo.full_name,
                                f"CI {repo.ci_state} on {branch_part} ({sha_part})",
                                repo.url,
                                repo.ci_state,
                                synced_at,
                                synced_at,
                                synced_at,
                            ),
                        )
                    elif repo.ci_state == "SUCCESS":
                        conn.execute(
                            """
                            UPDATE work_items SET state='closed', closed_at=?
                            WHERE repo=? AND kind='ci_failure' AND state='open'
                            """,
                            (synced_at, repo.full_name),
                        )

            # Loss of visibility is not evidence that any PR or issue was closed.
            if complete_discovery:
                stored_names = [row["full_name"] for row in conn.execute("SELECT full_name FROM repos")]
                for stale_name in stored_names:
                    if stale_name not in active_names:
                        conn.execute("DELETE FROM repos WHERE full_name=?", (stale_name,))
                        conn.execute("DELETE FROM local_state WHERE repo=?", (stale_name,))

            cursor = conn.execute(
                """INSERT INTO runs (started_at, source, repo_count, gap_count, duration_ms, gaps_json)
                   VALUES (?, 'remote', ?, ?, ?, ?)""",
                (synced_at, len(repos), gap_count + len(gaps or []), duration_ms, json.dumps(gaps or [])),
            )
            return int(cursor.lastrowid)

    def pending_local_paths(self) -> dict[str, str]:
        """Remember where a scan is owed, never use cached counts as live evidence."""
        with closing(self._snapshot()) as conn:
            rows = conn.execute(
                f"""SELECT repo, local_path FROM visible_locals
                    WHERE {_LOCAL_WORK} OR sync_gap IN ('local_unavailable', 'ahead_unavailable')"""
            )
            return {row["repo"]: row["local_path"] for row in rows}

    def save_local(
        self, locals_list: list[LocalFact], synced_at: str, duration_ms: int, *, scanned: list[str] | None = None
    ) -> int:
        gap_count = sum(1 for item in locals_list if item.sync_gap)
        with closing(self._connect()) as conn, conn:
            # Invalidate missing checkouts only within the attempted scan.
            if scanned:
                conn.executemany("DELETE FROM local_state WHERE repo=?", ((name,) for name in scanned))
            for item in locals_list:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO local_state (
                        repo, local_path, branch, head_sha, dirty_count, untracked_count,
                        ahead, behind, tracking, submodule_dirty, submodule_drift,
                        last_commit_at, observed_at, sync_gap
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.repo,
                        item.local_path,
                        item.branch,
                        item.head_sha,
                        item.dirty_count,
                        item.untracked_count,
                        item.ahead,
                        item.behind,
                        item.tracking,
                        item.submodule_dirty,
                        item.submodule_drift,
                        item.last_commit_at,
                        item.observed_at or synced_at,
                        item.sync_gap,
                    ),
                )
            cursor = conn.execute(
                "INSERT INTO runs (started_at, source, repo_count, gap_count, duration_ms) VALUES (?, 'local', ?, ?, ?)",
                (synced_at, len(locals_list), gap_count, duration_ms),
            )
            return int(cursor.lastrowid)

    def load_state(self) -> tuple[list[RepoFact], dict[str, LocalFact], dict[str, Decision]]:
        with closing(self._snapshot()) as conn:
            work_by_repo: dict[str, list[WorkItemFact]] = {}
            for row in conn.execute(
                "SELECT * FROM visible_items WHERE state='open' AND kind IN ('pr', 'issue') ORDER BY item_key"
            ):
                work_by_repo.setdefault(row["repo"], []).append(
                    WorkItemFact(
                        item_key=row["item_key"],
                        repo=row["repo"],
                        kind=row["kind"],
                        number=row["number"],
                        title=row["title"],
                        url=row["url"],
                        state=row["state"],
                        is_draft=bool(row["is_draft"]),
                        author=row["author"],
                        mergeable=row["mergeable"],
                        ci_state=row["ci_state"],
                        head_ref=row["head_ref"],
                        created_at=row["first_seen_at"],
                        updated_at=row["updated_at"],
                    )
                )

            repos: list[RepoFact] = []
            for row in conn.execute("SELECT *, restricted(full_name, repo_id) AS protected FROM repos ORDER BY lower(full_name)"):
                if row["mode"] == "restricted" or row["protected"]:
                    repos.append(RepoFact(
                        full_name=row["full_name"],
                        repo_id=int(row["repo_id"]),
                        is_private=bool(row["is_private"]),
                        is_archived=bool(row["is_archived"]),
                        is_fork=bool(row["is_fork"]),
                        mode="restricted",
                        pushed_at=row["pushed_at"],
                        updated_at=row["updated_at"],
                        open_issues_count=row["open_issues_count"],
                        url=row["url"],
                    ))
                    continue
                raw_branches = json.loads(row["extra_branches_json"])
                branches = tuple(
                    BranchFact(
                        name=b["name"],
                        committed_at=b.get("committed_at"),
                        merged_pr_number=b.get("merged_pr_number"),
                        merged_pr_url=b.get("merged_pr_url"),
                    )
                    for b in raw_branches
                )
                repos.append(
                    RepoFact(
                        full_name=row["full_name"],
                        repo_id=int(row["repo_id"]),
                        is_private=bool(row["is_private"]),
                        is_archived=bool(row["is_archived"]),
                        is_fork=bool(row["is_fork"]),
                        mode=row["mode"],
                        default_branch=row["default_branch"],
                        head_sha=row["head_sha"],
                        ci_state=row["ci_state"],
                        pushed_at=row["pushed_at"],
                        updated_at=row["updated_at"],
                        open_issues_count=int(row["open_issues_count"]),
                        extra_branches=branches,
                        latest_release=row["latest_release"],
                        url=row["url"],
                        sync_gap=row["sync_gap"],
                        work_items=tuple(work_by_repo.get(row["full_name"], ())),
                    )
                )

            locals_map: dict[str, LocalFact] = {}
            for row in conn.execute("SELECT * FROM visible_locals"):
                locals_map[row["repo"]] = LocalFact(
                    repo=row["repo"],
                    local_path=row["local_path"],
                    branch=row["branch"],
                    head_sha=row["head_sha"],
                    dirty_count=int(row["dirty_count"]),
                    untracked_count=int(row["untracked_count"]),
                    ahead=row["ahead"],
                    behind=row["behind"],
                    tracking=row["tracking"],
                    submodule_dirty=int(row["submodule_dirty"]),
                    submodule_drift=int(row["submodule_drift"]),
                    last_commit_at=row["last_commit_at"],
                    observed_at=row["observed_at"],
                    sync_gap=row["sync_gap"],
                )

            decisions: dict[str, Decision] = {}
            for row in conn.execute("SELECT * FROM decisions"):
                decisions[row["target_key"]] = Decision(
                    target_key=row["target_key"],
                    action=row["action"],
                    reason=row["reason"],
                    snooze_until=row["snooze_until"],
                    fingerprint=row["fingerprint"],
                    created_at=row["created_at"],
                )

        return repos, locals_map, decisions

    def list_decisions(self) -> list[Decision]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM decisions ORDER BY created_at DESC, target_key ASC").fetchall()
        return [
            Decision(
                target_key=row["target_key"],
                action=row["action"],
                reason=row["reason"],
                snooze_until=row["snooze_until"],
                fingerprint=row["fingerprint"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def _append_tsv(
        self,
        ts: str,
        target: str,
        action: str,
        reason: str,
        snooze_until: str | None,
        evidence: str,
    ) -> None:
        if self.tsv_path.is_symlink():
            raise ValueError("decisions.tsv must not be a symlink")
        if not self.tsv_path.exists():
            fd = os.open(self.tsv_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(TSV_HEADER)
        row = "\t".join([
            _sanitize_tsv_cell(ts),
            _sanitize_tsv_cell(target),
            _sanitize_tsv_cell(action),
            _sanitize_tsv_cell(reason),
            _sanitize_tsv_cell(snooze_until),
            _sanitize_tsv_cell(evidence),
        ])
        with self.tsv_path.open("a", encoding="utf-8") as stream:
            stream.write(row + "\n")

    @staticmethod
    def _watch_fingerprint(row: sqlite3.Row) -> str:
        return hashlib.sha256(f"{row['item_key']}:{row['number']}".encode()).hexdigest()[:12]

    def public_watches(self) -> dict[int, VisibilityWatch]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN")
            events: dict[int, dict[str, str]] = {}
            for event in conn.execute(
                "SELECT number, item_key, updated_at FROM work_items WHERE kind='public_event' AND state='open'"
            ):
                events.setdefault(event["number"], {})[event["item_key"]] = event["updated_at"]
            rows = conn.execute("""
                SELECT r.repo_id, w.item_key, w.number FROM repos r
                JOIN work_items w ON w.item_key='private:' || r.repo_id
                WHERE w.kind='private_watch' AND w.state='open'
            """)
            watches = {}
            for row in rows:
                pending = events.get(row["repo_id"], {})
                watches[row["repo_id"]] = VisibilityWatch(
                    self._watch_fingerprint(row), seen_private=row["number"] > 0,
                    published_at=max(pending.values(), default=None), event_ids=tuple(sorted(pending)),
                )
            return watches

    def confirm_public(self, decision: Decision, evidence: str = "") -> None:
        """Close just this watch, never install a lasting suppression decision."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            # Reject ambiguous names left by a partial discovery during a rename.
            watch = conn.execute(
                """
                SELECT r.repo_id, w.item_key, w.number FROM repos r
                JOIN work_items w ON w.item_key='private:' || r.repo_id
                WHERE r.full_name=? AND r.is_private=0 AND w.kind='private_watch' AND w.state='open'
                  AND NOT EXISTS (SELECT 1 FROM repos a WHERE a.repo_id=r.repo_id AND a.full_name<>r.full_name)
                """,
                (decision.target_key.removesuffix("#visibility"),),
            ).fetchone()
            if not watch or self._watch_fingerprint(watch) != decision.fingerprint:
                raise ValueError("no matching public exposure in the current snapshot")
            if any(rid == watch["repo_id"] for rid, _ in self._bindings(conn)):
                raise ValueError("cannot override a protected repository ID")
            conn.execute(
                "UPDATE work_items SET state='closed', closed_at=? WHERE kind='public_event' AND number=? AND state='open'",
                (decision.created_at, watch["repo_id"]),
            )
            conn.execute(
                "UPDATE work_items SET state='closed', closed_at=? WHERE item_key=?",
                (decision.created_at, watch["item_key"]),
            )
            self._append_tsv(decision.created_at, decision.target_key, "confirm-public", decision.reason, None, evidence)

    def set_decision(self, decision: Decision, evidence: str = "") -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO decisions (target_key, action, reason, snooze_until, fingerprint, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_key) DO UPDATE SET
                    action=excluded.action,
                    reason=excluded.reason,
                    snooze_until=excluded.snooze_until,
                    fingerprint=excluded.fingerprint,
                    created_at=excluded.created_at
                """,
                (
                    decision.target_key,
                    decision.action,
                    decision.reason,
                    decision.snooze_until,
                    decision.fingerprint,
                    decision.created_at,
                ),
            )
        self._append_tsv(
            decision.created_at,
            decision.target_key,
            decision.action,
            decision.reason,
            decision.snooze_until,
            evidence,
        )

    def remove_decision(self, target_key: str, timestamp: str) -> bool:
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute("DELETE FROM decisions WHERE target_key=?", (target_key,))
            removed = cursor.rowcount > 0
        if removed:
            self._append_tsv(timestamp, target_key, "unmute", "decision removed", None, "")
        return removed

    def query_stats(self, days: int, now: datetime) -> dict[str, Any]:
        if days < 1 or days > 3650:
            raise ValueError("days must be between 1 and 3650")
        cutoff = format_utc(now - timedelta(days=days))
        inactive_cutoff = format_utc(now - timedelta(days=45))
        with closing(self._snapshot()) as conn:
            runs_count = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE started_at >= ?", (cutoff,)
            ).fetchone()[0]
            active_repos = [
                row["full_name"]
                for row in conn.execute(
                    "SELECT full_name FROM repos WHERE pushed_at >= ? ORDER BY pushed_at DESC",
                    (cutoff,),
                )
            ]
            closed_items_count = conn.execute(
                "SELECT COUNT(*) FROM visible_items WHERE closed_at >= ? AND kind IN ('pr', 'issue')",
                (cutoff,),
            ).fetchone()[0]
            open_items_count = conn.execute(
                "SELECT COUNT(*) FROM visible_items WHERE state='open' AND kind IN ('pr', 'issue')"
            ).fetchone()[0]
            recurring_ci = [
                {"repo": row["repo"], "failures": int(row["cnt"])}
                for row in conn.execute(
                    """
                    SELECT repo, COUNT(*) AS cnt FROM visible_items
                    WHERE kind='ci_failure' AND last_seen_at >= ?
                    GROUP BY repo ORDER BY cnt DESC, repo ASC
                    """,
                    (cutoff,),
                )
            ]
            longest_open = [
                {
                    "item_key": row["item_key"],
                    "repo": row["repo"],
                    "kind": row["kind"],
                    "title": row["title"],
                    "first_seen_at": row["first_seen_at"],
                }
                for row in conn.execute(
                    """
                    SELECT item_key, repo, kind, title, first_seen_at FROM visible_items
                    WHERE state='open' AND kind IN ('pr', 'issue')
                    ORDER BY first_seen_at ASC LIMIT 10
                    """
                )
            ]
            inactive_repos = [
                {"repo": row["full_name"], "pushed_at": row["pushed_at"]}
                for row in conn.execute(
                    """
                    SELECT full_name, pushed_at FROM repos
                    WHERE is_archived=0 AND full_name IN detail_repos AND (pushed_at IS NULL OR pushed_at < ?)
                    ORDER BY COALESCE(pushed_at, '') ASC
                    """,
                    (inactive_cutoff,),
                )
            ]
            unpushed_locals = [
                {
                    "repo": row["repo"],
                    "dirty_count": int(row["dirty_count"]),
                    "untracked_count": int(row["untracked_count"]),
                    "ahead": row["ahead"],
                    "submodule_dirty": int(row["submodule_dirty"]),
                    "submodule_drift": int(row["submodule_drift"]),
                }
                for row in conn.execute(
                    f"""
                    SELECT repo, dirty_count, untracked_count, ahead, submodule_dirty, submodule_drift
                    FROM visible_locals
                    WHERE {_LOCAL_WORK}
                    ORDER BY repo ASC
                    """
                )
            ]

        return {
            "window_days": days,
            "since": cutoff,
            "runs_count": int(runs_count),
            "active_repos": active_repos,
            "open_items_count": int(open_items_count),
            "closed_items_count": int(closed_items_count),
            "recurring_ci_failures": recurring_ci,
            "longest_open_items": longest_open,
            "inactive_repos": inactive_repos,
            "unpushed_locals": unpushed_locals,
        }

    def backup(self, output_path: Path) -> None:
        target = output_path.expanduser()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        try:
            with closing(self._connect()) as src, closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
        except Exception:
            target.unlink(missing_ok=True)
            raise
