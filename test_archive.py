"""Exercise the complete local data path with synthetic, offline evidence."""
import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import archive
import artifact_reader
from review import ROOT, read
from test_artifact_reader import IDENTITY, REPO, artifact, run, archive as zipped


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder = Path(t.name)
        self.db = archive.connect(self.folder)
        self.addCleanup(self.db.close)
        self.first = read(ROOT / "examples/before.json")
        self.last = read(ROOT / "examples/after.json")

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return archive.main(["--home", str(self.folder), *map(str, args)])

    def test_idempotent_receipt_rollback_and_core_baseline(self):
        row, adequate = archive.save(self.db, self.first)
        self.assertTrue(adequate)
        self.assertEqual(archive.save(self.db, self.first), (row, True))
        partial = dict(self.first, reference_at="2026-01-04T09:00:00Z", rows=[])
        self.assertFalse(archive.save(self.db, partial)[1])
        self.assertEqual(archive.latest(self.db, "local")["reference_at"], partial["reference_at"])
        archive.save(self.db, self.last)
        self.assertEqual(archive.latest(self.db, "local")["comparison"]["from_at"], self.first["reference_at"])
        archive.save(self.db, self.first, 1, "origin")
        with self.assertRaises(ValueError):
            archive.save(self.db, partial, 1, "origin")
        with self.assertRaises(ValueError):
            archive.save(self.db, dict(self.first, rows=[]), 9, "origin")
        self.assertEqual(self.db.execute("SELECT count(*) FROM imports").fetchone()[0], 1)
        self.assertEqual(archive.latest(self.db, "cloud")["reference_at"], self.first["reference_at"])

    def test_sync_retry_and_combined_board(self):
        archive.save(self.db, self.last)
        remote = dict(self.first, reference_at="2026-01-03T09:00:00Z", rows=[])
        for expected, downloads, code in (([b"broken", zipped(self.first)], 2, 2),
                                          ([zipped(remote)], 1, 0), ([], 0, 0)):
            with patch.object(artifact_reader, "get", side_effect=[
                IDENTITY, [run(2), run(1)], [artifact(22, 2), artifact(11, 1)]
            ]), patch.object(artifact_reader, "_download", side_effect=expected) as download:
                self.assertEqual(self.invoke("sync", REPO), code)
                self.assertEqual(download.call_count, downloads)
        page = (self.folder / "latest.html").read_text()
        for label in ("云端快照", "本地 Git · 独立采集", "有变更", "2026-01-03", "2026-01-08"):
            self.assertIn(label, page)
        self.assertNotIn(REPO, page)
        with patch.object(artifact_reader, "get", return_value=dict(IDENTITY, id=10)) as get:
            self.assertEqual(self.invoke("sync", REPO), 2)
            self.assertEqual(get.call_count, 1)
        with patch.object(artifact_reader, "get") as get:
            self.assertEqual(self.invoke("sync", "fixture/other"), 1)
            get.assert_not_called()

    def test_offline_round_trip_and_sqlite_backup(self):
        for packet in (self.first, self.last):
            src = self.folder / ("sample" + packet["version"])
            src.write_text(json.dumps(packet))
            self.assertEqual(self.invoke("import", src), 0)
        exported = self.folder / "export.json"
        self.assertEqual(self.invoke("export", 1, exported), 0)
        self.assertEqual(read(exported), self.first)
        self.assertEqual(self.invoke("export", 2, exported), 1)
        self.assertEqual(self.invoke("trends", "--days", 30, "--output", self.folder / "report"), 0)
        self.assertIn("归档巡检 2 次", (self.folder / "report").read_text())
        self.assertTrue((self.folder / "week.md").is_file())
        self.assertEqual(self.invoke("projects", "--output", self.folder / "titles"), 0)
        self.assertIn("待复核 #6", (self.folder / "titles").read_text())
        backup = self.folder / "backup.db"
        self.assertEqual(self.invoke("backup", backup), 0)
        self.assertEqual(self.invoke("backup", backup), 1)
        with archive.closing(archive.sqlite3.connect(backup)) as restored:
            self.assertEqual(len(archive.recent(restored, "local", 30)), 2)
        for name in ("project-hub.db", "latest.html", "export.json", "backup.db"):
            self.assertEqual(stat.S_IMODE((self.folder / name).stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            archive.connect(ROOT / "private")
