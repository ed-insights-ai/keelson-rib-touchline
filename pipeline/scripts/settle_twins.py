"""Settle misread opponent sides across a whole data home (src/twins.py).

    uv run settle-twins                      # every season of the data home
    uv run settle-twins --season 2025        # one season (repeatable)
    uv run settle-twins --check              # write nothing; exit 1 if a side would move

One line per re-pointed side, then a count. The data home is
``TOUCHLINE_DATA_DIR`` (else the current directory), or ``--home``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts.collect_board import _dedupe_fixtures
from src.paths import data_root
from src.twins import settle_home


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--home", type=Path, default=None)
    parser.add_argument("--season", type=int, action="append", default=None)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    home = args.home.resolve() if args.home else data_root()
    settled = settle_home(
        home / "data" / "fixtures",
        args.season,
        write=not args.check,
        fold=_dedupe_fixtures,
    )
    for item in settled:
        print(item.line())
    verb = "would change" if args.check else "changed"
    print(f"settle-twins: {verb} {len(settled)} row(s) in {home}")
    return 1 if args.check and settled else 0


if __name__ == "__main__":
    sys.exit(main())
