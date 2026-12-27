"""Install a per-user macOS LaunchAgent for the local Actions archive."""
import argparse
import os
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

from artifact_reader import validate_repo

LABEL = "io.project-hub.archive-sync"
LAUNCHCTL = "/bin/launchctl"
DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ARCHIVE = Path(__file__).resolve().with_name("archive.py")


class AgentError(Exception):
    """An installation or removal failure safe to report."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("use install OWNER/NAME or uninstall")


def agent_file():
    return Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def gh_path():
    if shutil.which("gh", path=DEFAULT_PATH):
        return DEFAULT_PATH
    executable = shutil.which("gh")
    if executable and Path(executable).is_absolute():
        return str(Path(executable).parent) + os.pathsep + DEFAULT_PATH
    raise AgentError("GitHub CLI was not found on an absolute path.")


def definition(repo, python, path):
    return {
        "Label": LABEL,
        "ProgramArguments": [python, "-B", str(ARCHIVE), "sync", repo],
        "RunAtLoad": True,
        "StartCalendarInterval": {"Hour": 9, "Minute": 17},
        "EnvironmentVariables": {"PATH": path},
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def launchctl(*args):
    try:
        return subprocess.run(
            [LAUNCHCTL, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        raise AgentError("Could not run launchctl.") from None


def registered_path(domain):
    result = launchctl("print", f"{domain}/{LABEL}")
    if result.returncode in {3, 113}:
        return None
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            if line.startswith(b"\tpath = "):
                return os.fsdecode(line.removeprefix(b"\tpath = "))
    raise AgentError("Could not verify the registered LaunchAgent.")


def remove_file(path, original):
    current = path.lstat()
    if not os.path.samestat(current, original):
        raise AgentError("The LaunchAgent definition changed during the operation.")
    path.unlink()


def install(repo, path, domain):
    if registered_path(domain) is not None:
        raise AgentError("A LaunchAgent with this label is already registered.")
    payload = plistlib.dumps(definition(repo, sys.executable, gh_path()))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not stat.S_ISDIR(path.parent.lstat().st_mode):
        raise AgentError("The LaunchAgents directory is not a regular directory.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise AgentError("A LaunchAgent definition already exists.") from None
    original = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        result = launchctl("bootstrap", domain, str(path))
    except (OSError, AgentError):
        remove_file(path, original)
        raise
    if result.returncode:
        try:
            registered = registered_path(domain)
        except AgentError:
            registered = None
        if registered == str(path) and launchctl("bootout", f"{domain}/{LABEL}").returncode:
            raise AgentError("Registration failed and the LaunchAgent could not be unregistered.")
        remove_file(path, original)
        raise AgentError("Could not register the LaunchAgent. The definition was removed.")


def read_owned_file(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        original = os.fstat(stream.fileno())
        if not stat.S_ISREG(original.st_mode) or original.st_uid != os.getuid():
            raise AgentError("The LaunchAgent definition is not owned by this user.")
        try:
            existing = plistlib.load(stream)
            python, _, _, _, repo = existing["ProgramArguments"]
            path_value = existing["EnvironmentVariables"]["PATH"]
            if (
                Path(python).is_absolute()
                and isinstance(path_value, str)
                and existing == definition(validate_repo(repo), python, path_value)
            ):
                return original
        except (KeyError, TypeError, ValueError, ExpatError, OverflowError, plistlib.InvalidFileException):
            pass
    raise AgentError("The LaunchAgent definition does not belong to this checkout.")


def uninstall(path, domain):
    original = read_owned_file(path)
    if original is None:
        return False
    registered = registered_path(domain)
    if registered is not None:
        if registered != str(path):
            raise AgentError("The registered LaunchAgent uses a different definition.")
        if launchctl("bootout", f"{domain}/{LABEL}").returncode:
            raise AgentError("Could not unregister the LaunchAgent.")
    remove_file(path, original)
    return True


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("install", help="sync at login and daily at 09:17 local time").add_argument(
        "repo", metavar="OWNER/NAME"
    )
    commands.add_parser("uninstall", help="remove the scheduled sync")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print("Scheduled archive sync requires macOS.", file=sys.stderr)
        return 1
    try:
        path = agent_file()
        domain = f"gui/{os.getuid()}"
        if args.command == "install":
            try:
                repo = validate_repo(args.repo)
            except ValueError:
                raise AgentError("Use a valid GitHub repository in OWNER/NAME form.") from None
            install(repo, path, domain)
            print("Installed archive sync for login and 09:17 local time.")
        elif uninstall(path, domain):
            print("Removed the archive sync schedule.")
        else:
            print("The archive sync definition was already absent.")
    except AgentError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("Could not access the LaunchAgent definition.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
