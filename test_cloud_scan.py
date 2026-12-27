"""Boundaries between credentials, summary, baseline and portable evidence."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cloud_scan
from review import ROOT, read
from test_overview import config, target


class CloudTests(unittest.TestCase):
    def test_different_read_scopes_and_opaque_output(self):
        scope = config(target(profile="sandbox"), target(id="vault", repo_id=2, repo="example/private"))
        def get(endpoint, fields, *, token):
            vault = endpoint == "repos/example/private"
            self.assertEqual(token, "limited" if vault else "standard")
            if "/issues?" in endpoint:
                return [[7, "open", False]]
            if "/pulls?" in endpoint:
                return [[12, 1, "open", False]]
            return dict(id=2 if vault else 1, full_name=endpoint[6:], visibility="private",
                        pushed_at="2026-01-02T08:55:00Z", has_issues=True)
        with patch("scan.get", side_effect=get) as requests:
            packet = cloud_scan.collect(scope, "standard", "limited")
        self.assertEqual(sum(c.kwargs["token"] == "limited" for c in requests.call_args_list), 1)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            summary = directory / "job.md"
            self.assertFalse(cloud_scan.publish(packet, directory, summary))
            self.assertIn("`#12`", summary.read_text())
            self.assertNotIn("example/", summary.read_text() + json.dumps(packet))
            self.assertEqual(read(directory / "evidence.json"), packet)

    def test_disallowed_credential_and_scope_stop_before_collection(self):
        with patch("github_checks.collect") as collect:
            for scope, standard, limited in (
                (config(target()), "all", "all"), (config(target()), "all", ""),
                (config(target(enable=["readme"])), "app", "limited"),
                (dict(config(target(display_name="hidden")), version="0.4"), "app", "limited"),
                (read(ROOT / "examples/extended.json"), "app", "limited"),
            ):
                with self.assertRaises(ValueError):
                    cloud_scan.collect(scope, standard, limited)
            with patch.dict(os.environ, {"GITHUB_REF": "refs/heads/other"}), patch("sys.argv", ["tool", "scan"]):
                self.assertEqual(cloud_scan.main(), 1)
            collect.assert_not_called()

    def test_invalid_baseline_and_gaps_never_turn_into_success(self):
        before = read(ROOT / "examples/before.json")
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "previous.json").write_text(json.dumps(before))
            packet = dict(before, reference_at="2026-01-03T00:00:00Z", rows=[])
            summary = directory / "report"
            self.assertTrue(cloud_scan.publish(packet, directory, summary))
            self.assertIn("核心覆盖不完整", summary.read_text())
            self.assertIn("不可比较", summary.read_text())
            self.assertEqual(read(directory / "evidence.json"), packet)
            with self.assertRaises(ValueError):
                cloud_scan.cloud_summary(read(ROOT / "examples/after.json"))
