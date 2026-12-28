"""Optional per-user macOS timer. No daemon, shell, log files or credentials in the plist."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[2]
LABEL = "local.project-hub.check-in"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def specification() -> dict:
    # launchd does not inherit shell startup files. Pass paths, never the caller's secrets.
    paths = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    for exe in ("gh", "git"):
        path = shutil.which(exe)
        if not path:
            raise ValueError(f"{exe} is required")
        paths.insert(0, str(Path(path).absolute().parent))
    env = {"PATH": os.pathsep.join(dict.fromkeys(paths))}
    for key in ("PROJECT_HUB_CONFIG", "PROJECT_HUB_HOME", "GH_CONFIG_DIR"):
        if os.environ.get(key):
            env[key] = str(Path(os.environ[key]).expanduser().resolve())
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-I", "-B", str(SCRIPT), "run"],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": env,
        "StartInterval": 3600,
        "RunAtLoad": True,
        "ProcessType": "Background",
    }


def notify(message: str) -> None:
    # All messages are constants. No report content reaches AppleScript or the lock screen.
    subprocess.run(
        ["/usr/bin/osascript", "-e", f'display notification "{message}" with title "Project Hub"'],
        check=True, capture_output=True, timeout=10,
    )


def run_once() -> int:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT.with_name("check_in.py"))],
            cwd=ROOT, capture_output=True, timeout=350,
        )
        report = json.loads(result.stdout)
        if result.returncode not in (0, 2) or not isinstance(report, dict) or type(report.get("notify")) is not bool:
            raise ValueError("invalid check-in")
        urgent = any(item["level"] == "urgent" for item in report["items"])
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        notify("巡检失败，请运行 Project Hub doctor 检查环境。")
        return 1
    if report["notify"]:
        if urgent and report.get("gaps"):
            notify("有紧急事项，巡检覆盖不完整，请查看简报。")
        elif report.get("gaps"):
            notify("巡检覆盖不完整，请查看简报。")
        elif urgent:
            notify("有紧急事项，请查看简报。")
        else:
            notify("项目状态有变化，请查看简报。")
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "run"))
    action = parser.parse_args().action
    if sys.platform != "darwin" or os.getuid() == 0:
        parser.error("Run on macOS as the signed-in user, without sudo.")
    if action == "run":
        return run_once()
    os.chdir(ROOT)
    domain = f"gui/{os.getuid()}"
    if PLIST.is_symlink():
        parser.error("Refusing a symlinked LaunchAgent.")
    if action == "uninstall":
        with PLIST.open("rb") as stream:
            if plistlib.load(stream).get("Label") != LABEL:
                parser.error("Unexpected LaunchAgent label.")
        subprocess.run(["/bin/launchctl", "bootout", domain, str(PLIST)], check=True)
        PLIST.unlink()
        print("Removed the timer. Local Project Hub data is unchanged.")
        return 0

    spec = specification()
    # Verify with the same restricted environment as the timer, without temporary token variables.
    env = {"HOME": str(Path.home()), **spec["EnvironmentVariables"]}
    subprocess.run([sys.executable, "-E", "-B", "-m", "project_hub", "doctor"], check=True, env=env)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if PLIST.exists():
        parser.error("The timer already exists. Uninstall it before replacing it.")
    with PLIST.open("xb") as stream:
        try:
            os.fchmod(stream.fileno(), 0o600)
            plistlib.dump(spec, stream)
            stream.flush()
            subprocess.run(["/bin/launchctl", "bootstrap", domain, str(PLIST)], check=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            PLIST.unlink()
            raise
    print("Installed one hourly check-in. Review local_roots and allow notifications on this Mac.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
