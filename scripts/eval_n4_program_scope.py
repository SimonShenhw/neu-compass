"""Compare N4 scope decisions to an existing report outside the checkout.

中文：按编号对齐改前报告，只在仓库外新建改后报告。
"""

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
    parser.add_argument("--before", type=Path, required=True, help="read-only pre-N4 report")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    directory = args.out_dir.resolve()
    if directory.is_relative_to(ROOT):
        parser.error("choose an output directory outside the checkout")

    from eval.n4_program_scope import run_eval

    try:
        before = json.loads(args.before.read_text(encoding="utf-8"))
        if not isinstance(before, dict):
            raise ValueError("expected an object")
        report = run_eval(before)
    except (OSError, ValueError) as exc:
        parser.error(f"cannot compare the baseline: {exc}")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "n4_program_scope_after.json").open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except OSError as exc:
        parser.error(f"cannot create a new report: {exc.strerror}")
    print(json.dumps({key: report[key] for key in ("by_rule", "by_language", "total", "transitions")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
