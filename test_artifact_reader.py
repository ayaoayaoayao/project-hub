"""Offline checks for Actions artifact provenance and packet validation."""
import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

import artifact_reader
from review import ROOT, read

REPO = "fixture/hub"
IDENTITY = dict(id=9, full_name=REPO, private=True, visibility="private")
SHA = "a" * 40


def run(run_id, **changes):
    data = dict(id=run_id, run_attempt=1, path=artifact_reader.WORKFLOW, status="completed",
                event="schedule", head_branch="main", head_sha=SHA, repo_id=9, head_repo_id=9)
    return {**data, **changes}


def artifact(artifact_id, run_id, **changes):
    origin = dict(id=run_id, repository_id=9, head_repository_id=9, head_branch="main", head_sha=SHA)
    data = dict(id=artifact_id, name=f"hub-evidence-{run_id}-1", size_in_bytes=100,
                expired=False, run=origin, created_at="2025-12-25T12:00:00Z")
    return {**data, **changes}


def archive(packet, name="evidence.json", extra=False):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr(name, json.dumps(packet))
        if extra:
            output.writestr("extra.json", "{}")
    return stream.getvalue()


class ArtifactReaderTests(unittest.TestCase):
    def setUp(self):
        self.packet = read(ROOT / "examples" / "after.json")
        self.packet["policy"][0]["checks"].remove("local_git")
        del self.packet["rows"][0]["checks"]["local_git"]
        self.data = archive(self.packet)

    def test_sync_checks_provenance_skips_known_and_expired_and_continues_after_bad_digest(self):
        runs = [run(1), run(2), run(3), run(4, event="push"), run(5, head_repo_id=8),
                run(6, path=".github/workflows/else.yml"), run(7, status="in_progress"),
                run(8, head_branch="feature"), run(9), run(10)]
        artifacts = [artifact(101, 1), artifact(102, 2, expired=True),
                     artifact(103, 3, digest="sha256:" + "0" * 64),
                     *(artifact(100 + i, i) for i in range(4, 9)),
                     artifact(109, 9, run=artifact(999, 5)["run"]),
                     artifact(110, 10, digest="sha256:" + hashlib.sha256(self.data).hexdigest())]
        with patch.object(artifact_reader, "get", side_effect=[IDENTITY, runs, artifacts]) as get, \
             patch.object(artifact_reader, "_download", return_value=self.data) as download:
            store = Mock()
            counts = artifact_reader.sync(REPO, {101}.__contains__, store)
        self.assertEqual(counts, dict(saved=1, skipped=1, failed=2, expired=1))
        store.assert_called_once_with(110, self.packet)
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [f"repos/{REPO}", f"repos/{REPO}/actions/workflows/"
                          "hub-scan.yml/runs?branch=main&per_page=100&page=1",
                          f"repos/{REPO}/actions/artifacts?per_page=100&page=1"])
        self.assertEqual([call.args[0] for call in download.call_args_list],
                         [f"repos/{REPO}/actions/artifacts/{item}/zip" for item in (103, 110)])

    def test_latest_only_uses_newest_compatible_artifact(self):
        artifacts = [artifact(11, 1), artifact(12, 2, created_at="2025-12-26T12:00:00Z"),
                     artifact(13, 3, created_at="2025-12-27T12:00:00Z")]
        with patch.object(artifact_reader, "get", side_effect=[IDENTITY, [run(i) for i in (1, 2, 3)], artifacts]), \
             patch.object(artifact_reader, "_download", return_value=self.data):
            store = Mock(side_effect=[ValueError(), None])
            counts = artifact_reader.sync(REPO, lambda _: False, store, latest_only=True)
        self.assertEqual(counts, dict(saved=1, skipped=0, failed=1, expired=0))
        self.assertEqual([call.args[0] for call in store.call_args_list], [13, 12])

    def test_rejects_public_repo_and_unsafe_repo_paths(self):
        with patch.object(artifact_reader, "get", return_value=dict(IDENTITY, private=False)) as get:
            with self.assertRaises(ValueError):
                artifact_reader.sync("fixture/..", Mock(), Mock())
            self.assertEqual(artifact_reader.sync(REPO, Mock(), Mock()),
                             dict(saved=0, skipped=0, failed=1, expired=0))
            get.assert_called_once()

    def test_archive_requires_one_root_evidence_file_and_no_local_git(self):
        packets = [archive(self.packet, "../evidence.json"), archive(self.packet, extra=True)]
        self.packet["policy"][0]["checks"].append("local_git")
        packets.append(archive(self.packet))
        for data in packets:
            with self.subTest(data_size=len(data)), self.assertRaises(ValueError):
                artifact_reader._packet(data, None)
