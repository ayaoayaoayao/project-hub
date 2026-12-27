"""Offline unit tests for project_hub.models and architecture isolation invariant."""

from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hub.models import (
    Config,
    ensure_outside_repo,
    load_config,
    parse_utc,
    resolve_config_path,
    validate_target_key,
)


class TestModels(unittest.TestCase):
    def test_architecture_high_cohesion_low_coupling_invariant(self) -> None:
        pkg_dir = Path(__file__).resolve().parent.parent / "project_hub"
        core_modules = {"remote_github", "local_git", "store", "triage"}
        for path in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            deps: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("project_hub."):
                            deps.add(alias.name.split(".", 1)[1])
                elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("project_hub."):
                    deps.add(node.module.split(".", 1)[1])
            if path.stem == "models":
                self.assertEqual(deps, set(), f"models must have zero internal imports, found {deps}")
            elif path.stem in core_modules:
                self.assertEqual(deps, {"models"}, f"{path.stem} must depend only on models, found {deps}")

    def test_default_config_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PROJECT_HUB_HOME": str(Path(tmp) / "env-home"), "PROJECT_HUB_CONFIG": str(Path(tmp) / "cfg.json")}
            with patch.dict(os.environ, env, clear=False):
                self.assertEqual(resolve_config_path(None), Path(tmp) / "cfg.json")
                cfg = load_config(None)
                self.assertEqual(cfg.home, Path(tmp) / "env-home")
                self.assertEqual(cfg.lang, "en")

    def test_restricted_automatically_expected_private(self) -> None:
        cfg = Config(restricted_repos=frozenset({"Example/Private-Vault", "Shared-Notes"}))
        self.assertTrue(Config.matches(cfg.expected_private, "example/private-vault"))
        self.assertFalse(Config.matches(cfg.expected_private, "other/private-vault"))
        self.assertTrue(Config.matches(cfg.expected_private, "other/shared-notes"))

    def test_load_config_validates_and_rejects_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(
                json.dumps({
                    "home": str(Path(tmp) / "data"),
                    "lang": "zh",
                    "local_roots": [tmp],
                    "restricted_repos": ["Example/Secret-Notes"],
                    "repo_overrides": {"Example/App": {"local_path": tmp, "pr_stale_days": 2}},
                    "thresholds": {"pr_stale_days": 4, "pr_stack_limit": 2},
                }),
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            self.assertEqual(cfg.lang, "zh")
            self.assertTrue(Config.matches(cfg.expected_private, "example/secret-notes"))
            self.assertEqual(cfg.override_for("example/app").pr_stale_days, 2)

            for bad in (
                json.dumps({"bogus": True}),
                json.dumps({"lang": "fr"}),
                json.dumps({"thresholds": {"pr_stale_days": -1}}),
                '{"owner":"a","owner":"b"}',
            ):
                cfg_file.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(cfg_file)

    def test_ensure_outside_repo_parse_utc_and_target_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            with self.assertRaises(ValueError):
                ensure_outside_repo(repo / "data.db", repo)
            self.assertEqual(ensure_outside_repo(Path(tmp) / "out.db", repo), (Path(tmp) / "out.db").resolve())
        self.assertEqual(parse_utc("2026-12-27T05:00:00Z"), parse_utc("2026-12-27T05:00:00+00:00"))
        with self.assertRaises(ValueError):
            parse_utc("2026-12-27T05:00:00")
        self.assertEqual(validate_target_key("example/app#pr:1"), "example/app#pr:1")
        for bad_target in ("", "example/app?x=1", "example/../secret", "a b", "bad\x07key", "a;rm"):
            with self.assertRaises(ValueError):
                validate_target_key(bad_target)


if __name__ == "__main__":
    unittest.main()
