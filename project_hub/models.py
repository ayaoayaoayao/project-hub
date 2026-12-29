"""Immutable domain models and boundary configuration parsing for Project Hub."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_HOME = Path("~/.local/share/project-hub")
DEFAULT_CONFIG = Path("~/.config/project-hub/config.json")
VALID_MODES = frozenset({"normal", "restricted", "muted", "archived"})
VALID_LANGS = frozenset({"en", "zh"})
ALLOWED_CONFIG_KEYS = frozenset({
    "home",
    "owner",
    "lang",
    "include_archived",
    "local_roots",
    "restricted_repos",
    "expected_private",
    "muted_repos",
    "muted_until",
    "repo_overrides",
    "thresholds",
})
ALLOWED_THRESHOLD_KEYS = frozenset({
    "pr_stale_days",
    "issue_stale_days",
    "branch_stale_days",
    "local_unpushed_days",
    "repo_inactive_days",
    "pr_stack_limit",
})
ALLOWED_OVERRIDE_KEYS = frozenset({"local_path", "pr_stale_days"})


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_utc(stamp: str) -> datetime:
    if not isinstance(stamp, str) or not stamp.strip():
        raise ValueError("timestamp must be a non-empty string")
    raw = stamp.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError("timestamp must include timezone information")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_outside_repo(path: Path, repo_root: Path) -> Path:
    resolved = path.expanduser().resolve()
    root = repo_root.resolve()
    if resolved == root or resolved.is_relative_to(root):
        raise ValueError(f"path must be outside repository tree: {resolved}")
    return resolved


def resolve_config_path(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.expanduser()
    env_cfg = os.environ.get("PROJECT_HUB_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser()
    default_path = DEFAULT_CONFIG.expanduser()
    return default_path if default_path.is_file() else None


def validate_target_key(target: str) -> str:
    """Harden CLI target keys against agent hallucinations and control characters."""
    if not isinstance(target, str):
        raise ValueError("target must be a string")
    cleaned = target.strip()
    if not cleaned or len(cleaned) > 200:
        raise ValueError("target must be a non-empty string up to 200 characters")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("target must not contain control characters")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("target must not contain whitespace")
    if ".." in cleaned or any(ch in cleaned for ch in ("?", "%", "&", ";", "\\")):
        raise ValueError("target contains disallowed path or query characters")
    return cleaned


def _norm_name(name: str) -> str:
    return name.strip().lower()


def _parse_str_list(value: Any, field_name: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{field_name} must be a list of non-empty strings")
    return frozenset(_norm_name(item) for item in value)


def _parse_non_neg_int(value: Any, field_name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field_name} must be an integer >= {minimum}")
    return value


def _parse_muted_until(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("muted_until must be a JSON object")
    parsed: dict[str, str] = {}
    for repo_key, stamp in value.items():
        if not isinstance(repo_key, str) or not repo_key.strip():
            raise ValueError("muted_until keys must be non-empty repo strings")
        parsed[_norm_name(repo_key)] = format_utc(parse_utc(stamp))
    return parsed


@dataclass(frozen=True)
class Thresholds:
    pr_stale_days: int = 3
    issue_stale_days: int = 14
    branch_stale_days: int = 7
    local_unpushed_days: int = 1
    repo_inactive_days: int = 45
    pr_stack_limit: int = 3


def config_contract() -> dict[str, Any]:
    """Runtime introspection contract for config.json derived directly from code."""
    defaults = Thresholds()
    return {
        "env_vars": {
            "PROJECT_HUB_CONFIG": "Optional path to config.json outside repository",
            "PROJECT_HUB_HOME": "Optional path to private data directory outside repository",
        },
        "default_config_path": str(DEFAULT_CONFIG),
        "default_home_path": str(DEFAULT_HOME),
        "allowed_keys": sorted(ALLOWED_CONFIG_KEYS),
        "valid_langs": sorted(VALID_LANGS),
        "valid_modes": sorted(VALID_MODES),
        "override_keys": sorted(ALLOWED_OVERRIDE_KEYS),
        "thresholds": {
            key: getattr(defaults, key) for key in sorted(ALLOWED_THRESHOLD_KEYS)
        },
    }


@dataclass(frozen=True)
class RepoOverride:
    local_path: str | None = None
    pr_stale_days: int | None = None


@dataclass(frozen=True)
class Config:
    home: Path = field(default_factory=lambda: DEFAULT_HOME.expanduser())
    owner: str | None = None
    lang: str = "en"
    include_archived: bool = False
    local_roots: tuple[Path, ...] = ()
    restricted_repos: frozenset[str] = frozenset()
    expected_private: frozenset[str] = frozenset()
    muted_repos: frozenset[str] = frozenset()
    muted_until: dict[str, str] = field(default_factory=dict)
    repo_overrides: dict[str, RepoOverride] = field(default_factory=dict)
    thresholds: Thresholds = field(default_factory=Thresholds)

    def __post_init__(self) -> None:
        if self.lang not in VALID_LANGS:
            raise ValueError(f"lang must be one of: {', '.join(sorted(VALID_LANGS))}")
        normalized_restricted = frozenset(_norm_name(name) for name in self.restricted_repos)
        normalized_expected = frozenset(_norm_name(name) for name in self.expected_private) | normalized_restricted
        normalized_muted = frozenset(_norm_name(name) for name in self.muted_repos)
        normalized_muted_until = {_norm_name(k): format_utc(parse_utc(v)) for k, v in self.muted_until.items()}
        normalized_overrides = {_norm_name(k): v for k, v in self.repo_overrides.items()}
        object.__setattr__(self, "restricted_repos", normalized_restricted)
        object.__setattr__(self, "expected_private", normalized_expected)
        object.__setattr__(self, "muted_repos", normalized_muted)
        object.__setattr__(self, "muted_until", normalized_muted_until)
        object.__setattr__(self, "repo_overrides", normalized_overrides)

    @staticmethod
    def matches(names_set: frozenset[str], full_name: str) -> bool:
        full_norm = _norm_name(full_name)
        short_norm = full_norm.rsplit("/", 1)[-1]
        return full_norm in names_set or short_norm in names_set

    def override_for(self, full_name: str) -> RepoOverride | None:
        full_norm = _norm_name(full_name)
        if full_norm in self.repo_overrides:
            return self.repo_overrides[full_norm]
        short_norm = full_norm.rsplit("/", 1)[-1]
        return self.repo_overrides.get(short_norm)

    def muted_until_for(self, full_name: str) -> str | None:
        full_norm = _norm_name(full_name)
        if full_norm in self.muted_until:
            return self.muted_until[full_norm]
        short_norm = full_norm.rsplit("/", 1)[-1]
        return self.muted_until.get(short_norm)

    def is_temporarily_muted(self, full_name: str, now: datetime) -> bool:
        stamp = self.muted_until_for(full_name)
        if stamp is None:
            return False
        return now < parse_utc(stamp)


@dataclass(frozen=True)
class BranchFact:
    name: str
    committed_at: str | None = None
    merged_pr_number: int | None = None
    merged_pr_url: str | None = None


@dataclass(frozen=True)
class WorkItemFact:
    item_key: str
    repo: str
    kind: str
    number: int | None
    title: str | None
    url: str | None
    state: str
    is_draft: bool = False
    author: str | None = None
    mergeable: str | None = None
    ci_state: str | None = None
    head_ref: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True)
class VisibilityWatch:
    fingerprint: str
    seen_private: bool
    published_at: str | None = None
    event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepoFact:
    full_name: str
    repo_id: int
    is_private: bool
    is_archived: bool
    is_fork: bool
    mode: str
    default_branch: str | None = None
    head_sha: str | None = None
    ci_state: str | None = None
    pushed_at: str | None = None
    updated_at: str | None = None
    open_issues_count: int = 0
    extra_branches: tuple[BranchFact, ...] = ()
    latest_release: str | None = None
    url: str | None = None
    sync_gap: str | None = None
    work_items: tuple[WorkItemFact, ...] = ()


@dataclass(frozen=True)
class LocalFact:
    repo: str
    local_path: str
    branch: str | None = None
    head_sha: str | None = None
    dirty_count: int = 0
    untracked_count: int = 0
    ahead: int | None = None
    behind: int | None = None
    tracking: str = "untracked"
    submodule_dirty: int = 0
    submodule_drift: int = 0
    last_commit_at: str | None = None
    observed_at: str = ""
    sync_gap: str | None = None


@dataclass(frozen=True)
class Decision:
    target_key: str
    action: str
    reason: str
    snooze_until: str | None = None
    fingerprint: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class AttentionItem:
    level: str
    item_key: str
    repo: str
    kind: str
    summary: str
    recommendation: str
    evidence: str
    risk: str
    fingerprint: str
    next_actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Brief:
    generated_at: str
    total_repos: int
    urgent: tuple[AttentionItem, ...]
    quick: tuple[AttentionItem, ...]
    silent_repos: tuple[str, ...]
    restricted_quiet_count: int
    gaps: tuple[str, ...]
    deferred_quick_count: int = 0
    deferred_urgent_count: int = 0

    @property
    def is_quiet(self) -> bool:
        return not self.urgent and not self.quick and not self.gaps


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate config key: {key}")
        result[key] = value
    return result


def load_config(
    path: Path | None,
    *,
    home_override: Path | None = None,
    lang_override: str | None = None,
) -> Config:
    env_home = os.environ.get("PROJECT_HUB_HOME", "").strip()
    resolved_env_home = Path(env_home).expanduser() if env_home else None

    if path is None:
        return Config(
            home=(home_override or resolved_env_home or DEFAULT_HOME).expanduser(),
            lang=lang_override or "en",
        )

    raw_text = path.expanduser().read_text(encoding="utf-8")
    raw = json.loads(raw_text, object_pairs_hook=_no_duplicate_keys)
    if not isinstance(raw, dict):
        raise ValueError("config root must be a JSON object")

    unknown = set(raw.keys()) - ALLOWED_CONFIG_KEYS
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(sorted(unknown))}")

    home_val = raw.get("home")
    if home_override is not None:
        home = home_override.expanduser()
    elif resolved_env_home is not None:
        home = resolved_env_home
    elif home_val is None:
        home = DEFAULT_HOME.expanduser()
    elif isinstance(home_val, str) and home_val.strip():
        home = Path(home_val).expanduser()
    else:
        raise ValueError("home must be a non-empty string")

    owner = raw.get("owner")
    if owner is not None and (not isinstance(owner, str) or not owner.strip()):
        raise ValueError("owner must be a non-empty string or null")

    lang_val = lang_override if lang_override is not None else raw.get("lang", "en")
    if not isinstance(lang_val, str) or lang_val not in VALID_LANGS:
        raise ValueError(f"lang must be one of: {', '.join(sorted(VALID_LANGS))}")

    include_archived = raw.get("include_archived", False)
    if type(include_archived) is not bool:
        raise ValueError("include_archived must be a boolean")

    roots_raw = raw.get("local_roots", [])
    if not isinstance(roots_raw, list) or not all(isinstance(r, str) and r.strip() for r in roots_raw):
        raise ValueError("local_roots must be a list of non-empty strings")
    local_roots = tuple(Path(r).expanduser() for r in roots_raw)

    restricted = _parse_str_list(raw.get("restricted_repos", []), "restricted_repos")
    expected_private = _parse_str_list(raw.get("expected_private", []), "expected_private")
    muted = _parse_str_list(raw.get("muted_repos", []), "muted_repos")
    muted_until = _parse_muted_until(raw.get("muted_until", {}))

    overrides_raw = raw.get("repo_overrides", {})
    if not isinstance(overrides_raw, dict):
        raise ValueError("repo_overrides must be a JSON object")
    repo_overrides: dict[str, RepoOverride] = {}
    for repo_key, entry in overrides_raw.items():
        if not isinstance(repo_key, str) or not repo_key.strip() or not isinstance(entry, dict):
            raise ValueError("repo_overrides entries must map repo names to objects")
        bad_keys = set(entry.keys()) - ALLOWED_OVERRIDE_KEYS
        if bad_keys:
            raise ValueError(f"unknown override keys for {repo_key}: {', '.join(sorted(bad_keys))}")
        local_path = entry.get("local_path")
        if local_path is not None and (not isinstance(local_path, str) or not local_path.strip()):
            raise ValueError(f"invalid local_path for {repo_key}")
        pr_stale = entry.get("pr_stale_days")
        if pr_stale is not None:
            pr_stale = _parse_non_neg_int(pr_stale, f"repo_overrides.{repo_key}.pr_stale_days")
        repo_overrides[_norm_name(repo_key)] = RepoOverride(
            local_path=local_path,
            pr_stale_days=pr_stale,
        )

    th_raw = raw.get("thresholds", {})
    if not isinstance(th_raw, dict):
        raise ValueError("thresholds must be a JSON object")
    bad_th = set(th_raw.keys()) - ALLOWED_THRESHOLD_KEYS
    if bad_th:
        raise ValueError(f"unknown threshold keys: {', '.join(sorted(bad_th))}")
    thresholds = Thresholds(
        pr_stale_days=_parse_non_neg_int(th_raw.get("pr_stale_days", 3), "thresholds.pr_stale_days"),
        issue_stale_days=_parse_non_neg_int(th_raw.get("issue_stale_days", 14), "thresholds.issue_stale_days"),
        branch_stale_days=_parse_non_neg_int(th_raw.get("branch_stale_days", 7), "thresholds.branch_stale_days"),
        local_unpushed_days=_parse_non_neg_int(th_raw.get("local_unpushed_days", 1), "thresholds.local_unpushed_days"),
        repo_inactive_days=_parse_non_neg_int(th_raw.get("repo_inactive_days", 45), "thresholds.repo_inactive_days"),
        pr_stack_limit=_parse_non_neg_int(th_raw.get("pr_stack_limit", 3), "thresholds.pr_stack_limit", minimum=1),
    )

    return Config(
        home=home,
        owner=owner.strip() if owner else None,
        lang=lang_val,
        include_archived=include_archived,
        local_roots=local_roots,
        restricted_repos=restricted,
        expected_private=expected_private,
        muted_repos=muted,
        muted_until=muted_until,
        repo_overrides=repo_overrides,
        thresholds=thresholds,
    )
