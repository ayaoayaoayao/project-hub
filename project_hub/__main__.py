"""Allow running Project Hub via `python -m project_hub`."""

from __future__ import annotations

from project_hub.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
