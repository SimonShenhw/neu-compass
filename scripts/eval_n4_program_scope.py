"""Measure the pre-N4 deterministic layer. Write a new JSON file outside the checkout."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    directory = args.out_dir.resolve()
    if directory.is_relative_to(ROOT):
        parser.error("choose an output directory outside the checkout")

    from eval.n4_program_scope import run_eval

    report = run_eval()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "n4_program_scope_before.json").open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except OSError as exc:
        parser.error(f"cannot create a new report: {exc.strerror}")
    print(json.dumps({"by_rule": report["by_rule"], "total": report["total"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
