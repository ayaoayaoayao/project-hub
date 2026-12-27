"""Private outputs are opt-in. Never log exception text or API payloads."""
import json
import logging
import os
import re
import sys
import time
from uuid import uuid4

from review import ROOT
from scan import now

APP_VERSION = "1.0.0-rc.3"


def outside_project(path):
    if path.resolve().is_relative_to(ROOT):
        raise ValueError("private path inside worktree")
    return path


def private_file(path):
    outside_project(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


class Diagnostics:
    def __init__(self, level, path=None):
        self.run_id = uuid4().hex
        self.started = time.monotonic()
        self.level = logging.getLevelName(level)
        self.failed = False
        self.stream = None
        if path:
            try:
                self.stream = private_file(path)
            except (OSError, ValueError, RuntimeError):
                self.fail()

    def fail(self):
        if not self.failed:
            print("ERROR LOG001 诊断日志保存失败", file=sys.stderr)
        self.failed = True

    def __call__(self, level, event, *, code=None, alias=None, **fields):
        if logging.getLevelName(level) < self.level:
            return
        if not re.fullmatch(r"[a-z][a-z_0-9]{0,48}", event):
            return
        data = dict(timestamp=now().isoformat().replace("+00:00", "Z"), run_id=self.run_id,
                    app_version=APP_VERSION, level=level, event=event)
        if code and re.fullmatch(r"[A-Z]{2,5}[0-9]{3}", code):
            data["code"] = code
        if alias and re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", alias):
            data["alias"] = alias
        for key in ("duration_ms", "page", "expected", "covered", "gaps", "http_status"):
            if type(fields.get(key)) is int:
                data[key] = fields[key]
        line = " ".join(f"{k}={v}" for k, v in data.items() if k not in
                        ("run_id", "timestamp", "app_version", "level", "event"))
        print(f"[{level}] {event} {line}".rstrip(), file=sys.stderr)
        if self.stream and not self.failed:
            try:
                self.stream.write(json.dumps(data) + "\n")
                self.stream.flush()
            except OSError:
                self.fail()

    def close(self):
        if self.stream:
            try:
                self.stream.close()
            except OSError:
                self.fail()
