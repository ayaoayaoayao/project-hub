"""Offline unit tests for hub.models."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from hub.models import Config, ensure_outside_repo, load_config, parse_utc


class TestModels(unittest.TestCase):
    def test_default_config_works_without_file(self) -> None:
        cfg = load_config(None)
        self.assertFalse(cfg.include_archived)
        self.assertEqual(cfg.thresholds.pr_stale_days, 3)
        self.assertEqual(cfg.thresholds.pr_stack_limit, 3)

    def test_restricted_automatically_expected_private(self) -> None:
        cfg = Config(restricted_repos=frozenset({"Example/Private-Vault", "Shared-Notes"}))
        self.assertTrue(Config.matches(cfg.expected_private, "example/private-vault"))
        self.assertFalse(Config.matches(cfg.expected_private, "other/private-vault"))
        self.assertTrue(Config.matches(cfg.expected_private, "other/shared-notes"))

    def test_load_config_validates_and_normalizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(
                json.dumps({
                    "home": str(Path(tmp) / "data"),
                    "local_roots": [tmp],
                    "restricted_repos": ["Example/Secret-Notes"],
                    "muted_repos": ["Example/Old-Demo"],
                    "repo_overrides": {
                        "Example/App": {"local_path": tmp, "role": "primary", "pr_stale_days": 2}
                    },
                    "thresholds": {"pr_stale_days": 4, "pr_stack_limit": 2},
                }),
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            self.assertEqual(cfg.home, Path(tmp) / "data")
            self.assertTrue(Config.matches(cfg.restricted_repos, "example/secret-notes"))
            self.assertTrue(Config.matches(cfg.expected_private, "example/secret-notes"))
            self.assertEqual(cfg.override_for("example/app").pr_stale_days, 2)
            self.assertEqual(cfg.thresholds.pr_stack_limit, 2)

    def test_load_config_rejects_unknown_keys_and_bad_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "bad.json"
            cfg_file.write_text(json.dumps({"bogus": True}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg_file)

            cfg_file.write_text(json.dumps({"thresholds": {"pr_stale_days": -1}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg_file)

            cfg_file.write_text(json.dumps({"thresholds": {"pr_stack_limit": 0}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg_file)

            cfg_file.write_text('{"owner":"a","owner":"b"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg_file)

    def test_ensure_outside_repo_rejects_interior_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            with self.assertRaises(ValueError):
                ensure_outside_repo(repo / "data.db", repo)
            outside = ensure_outside_repo(Path(tmp) / "outside.db", repo)
            self.assertEqual(outside, (Path(tmp) / "outside.db").resolve())

    def test_parse_utc_accepts_z_and_offset(self) -> None:
        dt_z = parse_utc("2026-12-27T05:00:00Z")
        dt_off = parse_utc("2026-12-27T05:00:00+00:00")
        self.assertEqual(dt_z, dt_off)
        with self.assertRaises(ValueError):
            parse_utc("2026-12-27T05:00:00")


if __name__ == "__main__":
    unittest.main()
