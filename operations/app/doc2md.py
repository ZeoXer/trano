#!/usr/bin/env python3
"""Backward-compatible entry point for the doc2md CLI."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
# When this file is imported from the repository root, expose the src package
# path so `import doc2md.api` is not shadowed by this compatibility entry point.
__path__ = [str(ROOT / "src" / "doc2md")]

from doc2md.converter import convert  # noqa: E402
from doc2md.cli import main  # noqa: E402

__all__ = ["convert", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
