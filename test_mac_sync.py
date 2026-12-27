"""Offline coverage for the optional macOS schedule."""
import io
import os
import plistlib
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

import mac_sync


class MacSyncTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "LaunchAgents" / (mac_sync.LABEL + ".plist")
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{mac_sync.LABEL}"
        self.run = self.enter_patch("mac_sync.subprocess.run")
        self.which = self.enter_patch("mac_sync.shutil.which", return_value="/opt/homebrew/bin/gh")
        self.enter_patch("mac_sync.agent_file", return_value=self.path)
        self.enter_patch("mac_sync.sys.platform", "darwin")
        self.enter_patch("mac_sync.sys.executable", "/virtual environment/bin/python")

    def enter_patch(self, target, *args, **kwargs):
        patcher = patch(target, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
            code = mac_sync.main(args)
        return code, error.getvalue()

    def test_install_and_uninstall_use_a_private_plist_and_argument_vectors(self):
        self.run.side_effect = [
            subprocess.CompletedProcess([], 113),
            subprocess.CompletedProcess([], 0),
            subprocess.CompletedProcess([], 0, b"\tpath = " + os.fsencode(self.path) + b"\n"),
            subprocess.CompletedProcess([], 0),
        ]
        self.assertEqual(self.invoke("install", "example/demo"), (0, ""))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with self.path.open("rb") as stream:
            data = plistlib.load(stream)
        self.assertEqual(
            data["ProgramArguments"],
            ["/virtual environment/bin/python", "-B", str(mac_sync.ARCHIVE), "sync", "example/demo"],
        )
        self.assertTrue(data["RunAtLoad"])
        self.assertEqual(data["StartCalendarInterval"], {"Hour": 9, "Minute": 17})
        self.assertEqual(data["StandardOutPath"], "/dev/null")
        self.assertEqual(data["StandardErrorPath"], "/dev/null")
        self.assertEqual(data["EnvironmentVariables"], {"PATH": mac_sync.DEFAULT_PATH})
        self.assertEqual(self.which.call_args, call("gh", path=mac_sync.DEFAULT_PATH))
        self.assertEqual(self.invoke("uninstall"), (0, ""))
        self.assertFalse(self.path.exists())
        self.assertEqual(
            [invocation.args[0] for invocation in self.run.call_args_list],
            [
                [mac_sync.LAUNCHCTL, "print", self.target],
                [mac_sync.LAUNCHCTL, "bootstrap", self.domain, str(self.path)],
                [mac_sync.LAUNCHCTL, "print", self.target],
                [mac_sync.LAUNCHCTL, "bootout", self.target],
            ],
        )

    def test_bootstrap_failure_removes_new_definition_and_hides_raw_output(self):
        self.run.side_effect = [
            subprocess.CompletedProcess([], 113),
            subprocess.CompletedProcess([], 5, b"private launchctl output"),
            subprocess.CompletedProcess([], 113),
        ]
        code, error = self.invoke("install", "example/demo")
        self.assertEqual(code, 1)
        self.assertIn("definition was removed", error)
        self.assertNotIn("private launchctl output", error)
        self.assertFalse(self.path.exists())

    def test_unrelated_file_is_preserved(self):
        self.path.parent.mkdir()
        self.path.write_bytes(plistlib.dumps({"Label": mac_sync.LABEL, "Program": "/bin/false"}))
        self.run.return_value = subprocess.CompletedProcess([], 113)
        original = self.path.read_bytes()
        self.assertEqual(self.invoke("install", "example/demo")[0], 1)
        self.assertEqual(self.invoke("uninstall")[0], 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.run.call_count, 1)

    def test_other_platform_does_not_access_launchd(self):
        with patch.object(mac_sync.sys, "platform", "linux"):
            self.assertEqual(self.invoke("install", "example/demo")[0], 1)
        self.run.assert_not_called()
        self.assertFalse(self.path.exists())
