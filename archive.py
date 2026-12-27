"""本地私有 SQLite 归档。导入、导出与重放均不写入 GitHub。"""
import hashlib
import json
import os
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from jsonschema.exceptions import ValidationError

import artifact_reader
import briefing
import cloud_scan
import dashboard
import github_checks
import history
import overview
import reporting
import scan
import trends
from diagnostics import outside_project, private_file
from policy import CORE, VERSION, resolve, snapshot_policy
from review import read, unique, utc

HOME = Path.home() / "Library/Application Support/project-hub"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
DB_ID = 0x50485542


def connect(folder):
    folder = outside_project(folder.expanduser())
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = folder.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("use a private directory")
    path = folder / "project-hub.db"
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDWR | os.O_CREAT | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                or st.st_mode & 0o077):
            raise ValueError("unsafe database")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=15)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        with db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            if version == app_id == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                db.execute(f"PRAGMA application_id={DB_ID}")
                db.execute("PRAGMA user_version=1")
                db.execute("""CREATE TABLE runs (
                    id INTEGER PRIMARY KEY, source TEXT NOT NULL, stamp TEXT NOT NULL,
                    adequate INTEGER NOT NULL, packet TEXT NOT NULL, UNIQUE(source, stamp))""")
                db.execute("CREATE TABLE imports (artifact INTEGER PRIMARY KEY, run INTEGER NOT NULL)")
                db.execute("CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            elif (version, app_id) != (1, DB_ID):
                raise ValueError("unsupported database")
        return db
    except Exception:
        db.close()
        raise


def save(db, packet, artifact=None, repo_key=None):
    """Never replace an older observation. Receipt and snapshot commit together."""
    source = "cloud" if artifact is not None else "local"
    report = cloud_scan.cloud_summary(packet) if artifact is not None else overview.summarize(packet)
    stamp = report["reference_at"]
    if utc(stamp) > scan.now():
        raise ValueError("invalid date")
    content = json.dumps(packet, sort_keys=True, separators=(",", ":"))
    adequate = not CORE.intersection(report["gaps"])
    with db:
        if artifact is not None:
            if not repo_key:
                raise ValueError("missing source")
            db.execute("INSERT OR IGNORE INTO state VALUES('origin',?)", (repo_key,))
            if state(db, "origin") != repo_key:
                raise ValueError("different origin")
        db.execute("INSERT OR IGNORE INTO runs(source,stamp,adequate,packet) VALUES(?,?,?,?)",
                   (source, stamp, int(adequate), content))
        row, existing = db.execute("SELECT id,packet FROM runs WHERE source=? AND stamp=?",
                                   (source, stamp)).fetchone()
        if existing != content:
            raise ValueError("conflicting snapshot")
        if artifact is not None:
            db.execute("INSERT OR IGNORE INTO imports VALUES(?,?)", (artifact, row))
            if db.execute("SELECT run FROM imports WHERE artifact=?", (artifact,)).fetchone()[0] != row:
                raise ValueError("conflicting receipt")
    return row, adequate


def state(db, name):
    result = db.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
    return result[0] if result else None


def synchronize(db, repo):
    label = hashlib.sha256(artifact_reader.validate_repo(repo).lower().encode()).hexdigest()
    existing = state(db, "origin")
    if existing and not existing.startswith(label + "/"):
        raise ValueError("use a separate archive for another source")
    key = None
    def check(repo_id):
        nonlocal key
        key = f"{label}/{repo_id}"
        if existing and key != existing:
            raise ValueError("source repository identity changed")
    def known(identifier):
        return db.execute("SELECT 1 FROM imports WHERE artifact=?", (identifier,)).fetchone() is not None
    counts = artifact_reader.sync(repo, known, lambda n, data: save(db, data, n, key), verify_source=check)
    status = dict(at=scan.now().strftime(STAMP), **counts)
    with db:
        db.execute("INSERT OR REPLACE INTO state VALUES('sync',?)", (json.dumps(status),))
    return counts


def decode(row):
    if not row:
        raise ValueError("no matching evidence")
    packet = json.loads(row[0], object_pairs_hook=unique)
    return packet, overview.summarize(packet)


def latest(db, source):
    _, current = decode(db.execute("SELECT packet FROM runs WHERE source=? ORDER BY stamp DESC LIMIT 1",
                                  (source,)).fetchone())
    before = db.execute("""SELECT packet FROM runs WHERE source=? AND adequate=1 AND stamp<?
                           ORDER BY stamp DESC LIMIT 1""", (source, current["reference_at"])).fetchone()
    if before:
        current["comparison"] = history.compare(decode(before)[1], current)
    return current


def local_facts(db):
    row = db.execute("SELECT packet FROM runs WHERE source='local' ORDER BY stamp DESC LIMIT 1").fetchone()
    if not row:
        return []
    packet, summary = decode(row)
    projects = {p["id"]: p for p in summary["projects"]}
    result = []
    for target in packet["policy"]:
        if "local_git" not in target["checks"]:
            continue
        project = projects[target["id"]]
        value = project["observations"].get("local_git")
        label = reporting._format_observation("local_git", value) if value else "未知"
        stamp = project["observed_at"] or "无观测"
        result.append((target["id"], stamp, label))
    return result


def board(db, source):
    report = latest(db, source)
    report["archive_origin"] = "云端" if source == "cloud" else "本地"
    report["archive_at"] = scan.now().strftime(STAMP)
    if source == "cloud":
        report["archive_local"] = local_facts(db)
        report["archive_sync"] = json.loads(state(db, "sync") or "null")
    sections = briefing.sections(report) if "comparison" in report else None
    return dashboard.render(report, sections)


def update_file(target, content):
    marker = "<!-- project-hub generated archive -->\n"
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError("unsafe dashboard destination")
    if target.exists():
        with target.open(encoding="utf-8") as existing:
            if existing.read(len(marker)) != marker:
                raise ValueError("unmanaged dashboard")
    with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(marker + content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def refresh(db, folder):
    source = "cloud" if state(db, "origin") else "local"
    update_file(folder / "latest.html", board(db, source))
    update_file(folder / "week.md", trends.markdown(recent(db, source, 7)))


def project_rows(report):
    """Copy-ready titles for GitHub Projects draft items. Never write to Projects."""
    actions = {a["id"]: a["action"] for a in report["next_actions"]}
    lines = []
    for project in report["projects"]:
        alias = project["id"]
        parts = [alias, reporting.STAGE_LABELS[project["stage"]]]
        parts.extend(reporting._overview_cell(project, report["gaps"], fields) for fields in
                     (("ci",), ("paired_revision", "upstream_sync"), ("security_status",),
                      ("pull_requests", "issues")))
        parts.append(reporting.ACTION_LABELS[actions.get(alias, "none")])
        lines.append(" · ".join(part for part in parts if part != "—"))
    return "\n".join(lines)


def recent(db, source, days):
    if not 1 <= days <= 366:
        raise ValueError("invalid period")
    stamp = db.execute("SELECT max(stamp) FROM runs WHERE source=?", (source,)).fetchone()[0]
    if not stamp:
        raise ValueError("no records")
    cutoff = (utc(stamp) - timedelta(days=days)).strftime(STAMP)
    rows = db.execute("SELECT packet FROM runs WHERE source=? AND stamp>? ORDER BY stamp", (source, cutoff))
    return [decode(row)[1] for row in rows]


def arguments(argv):
    parser = overview.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--home", type=Path, default=HOME, help="独立私有目录，权限 0700")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sync", help="增量读取私有 Actions 证据").add_argument("repo", metavar="OWNER/NAME")
    sub.add_parser("import", help="导入本地证据").add_argument("path", type=Path)
    sub.add_parser("scan", help="按本地清单巡检并归档").add_argument("path", type=Path)
    sub.add_parser("list", help="列出近期批次与同步状态")
    for name, label in (("board", "离线看板"), ("trends", "以最近一轮为基准复盘"),
                        ("projects", "导出 Projects 草稿文本，每个项目一行")):
        cmd = sub.add_parser(name, help=label)
        cmd.add_argument("--source", choices=["cloud", "local"])
        cmd.add_argument("--output", type=Path)
        if name == "trends":
            cmd.add_argument("--days", type=int, default=7)
    export = sub.add_parser("export", help="导出指定批次的原始证据")
    export.add_argument("id", type=int)
    export.add_argument("output", type=Path)
    sub.add_parser("backup", help="生成一致的 SQLite 副本").add_argument("output", type=Path)
    return parser.parse_args(argv)


def execute(db, args):
    command = args.command
    if command == "sync":
        counts = synchronize(db, args.repo)
        print(json.dumps(counts, sort_keys=True))
        if db.execute("SELECT 1 FROM runs WHERE source='cloud'").fetchone():
            refresh(db, args.home)
        return 2 if counts["failed"] or counts["expired"] else 0
    if command in ("scan", "import"):
        data = read(outside_project(args.path))
        if command == "scan":
            items = resolve(data)
            rows = github_checks.collect(items)
            data = dict(version=VERSION, policy=snapshot_policy(items), rows=rows,
                        reference_at=scan.now().strftime(STAMP))
        row, adequate = save(db, data)
        refresh(db, args.home)
        print(f"本地批次 {row} · " + ("核心已覆盖" if adequate else "核心有缺口"))
        return 0 if adequate else 2
    if command == "list":
        print("最近同步", state(db, "sync") or "尚未执行")
        for n, source, stamp, ok in db.execute("SELECT id,source,stamp,adequate FROM runs ORDER BY stamp DESC LIMIT 50"):
            print(n, source, stamp, "核心已覆盖" if ok else "核心有缺口")
        return 0
    if command == "backup":
        with private_file(args.output):
            pass
        with closing(sqlite3.connect(args.output)) as other:
            db.backup(other)
        return 0
    if command == "export":
        packet, _ = decode(db.execute("SELECT packet FROM runs WHERE id=?", (args.id,)).fetchone())
        content = json.dumps(packet, sort_keys=True, indent=2)
    else:
        source = args.source or ("cloud" if state(db, "origin") else "local")
        if command == "projects":
            content = project_rows(latest(db, source))
        elif command == "board":
            content = board(db, source)
        else:
            content = trends.markdown(recent(db, source, args.days))
    if args.output:
        with private_file(args.output) as stream:
            stream.write(content.rstrip() + "\n")
    else:
        print(content)
    return 0


def main(argv=None):
    args = arguments(argv)
    args.home = args.home.expanduser()
    try:
        with closing(connect(args.home)) as db:
            return execute(db, args)
    except (sqlite3.Error, OSError, ValueError, ValidationError, RuntimeError, OverflowError, KeyError):
        print("ARCH001 检查私有目录权限、来源、批次、证据及输出路径。禁止覆盖已有导出文件。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
