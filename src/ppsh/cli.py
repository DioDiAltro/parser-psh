"""CLI entry point placeholder for `ppsh`."""

from __future__ import annotations

import sys

from ppsh import __version__


def main() -> int:
    print(f"ppsh {__version__} (scaffold — see DESIGN.md for v0.1 roadmap)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
