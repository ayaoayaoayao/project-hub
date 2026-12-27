"""Allow running Project Hub v2 via `python -m hub`."""

from __future__ import annotations

from hub.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
