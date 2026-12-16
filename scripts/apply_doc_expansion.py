"""Apply doc-expansion JSONL to a DB + build the acronym glossary (ADR-0020).

Three subcommands in one script (all idempotent):

  filter   Doc2Query-- style relevance filtering: score every generated
           query against its source course's raw_text with the production
           reranker and drop pairs below --min-sigmoid. Run this INSIDE the
           NAS container (the PC venv's torch is broken; the int8 OpenVINO
           reranker is the production scorer anyway). Writes a filtered
           JSONL next to the input.
  apply    ALTER courses ADD search_expansion (if missing) + UPDATE each
           course's expansion text from the JSONL. Dry-run unless --commit.
  glossary Aggregate mined acronyms into data/acronym_glossary.json
           ({ACRO: [senses...]}, max 3 senses, junk filtered).

Typical sequence:
  PC : uv run python scripts/generate_doc_expansion.py --db-path ...
  NAS: docker run ... python scripts/apply_doc_expansion.py filter \
         --jsonl /data/doc_expansion/expansions.jsonl
  NAS: docker run ... python scripts/apply_doc_expansion.py apply \
         --jsonl /data/doc_expansion/expansions.filtered.jsonl \
         --db-path /data/courses.db --commit
  PC : same apply against ~/neu-compass-data/courses.db (dev parity)
  PC : uv run python scripts/apply_doc_expansion.py glossary \
         --jsonl data/doc_expansion/expansions.filtered.jsonl --commit
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ACRO_OK_RE = re.compile(r"^[A-Za-z]{2,6}$")


class DocExpansionInputError(Exception):
    """The JSONL input is unusable: unreadable, a line that is not JSON, or a
    line that is not a JSON object. Raised instead of silently skipping a bad
    line, so a mistyped file never looks like a successful run of 0 rows.

    中文:JSONL 输入不可用 —— 读不了、某行不是合法 JSON、或某行不是 JSON
    对象。用异常代替过去对坏行的静默跳过,免得把一份读错的文件跑成
    "成功处理 0 行"。
    """


def _load_jsonl(path: Path) -> list[dict]:
    """Read the JSONL. Blank lines are skipped; every other line must be a
    JSON object, and a torn tail line is an error rather than a silent skip.

    中文:读取 JSONL。空行跳过;其余每一行都必须是 JSON 对象,被截断的
    最后一行也是错误,不再静默跳过。
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DocExpansionInputError(f"cannot read {path}: {exc}") from exc

    rows: list[dict] = []
    for lineno, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise DocExpansionInputError(
                f"{path}: line {lineno} is not valid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise DocExpansionInputError(
                f"{path}: line {lineno} is not a JSON object "
                f"(got {type(row).__name__})")
        rows.append(row)
    return rows


def _check_rows(rows: list[dict], src: Path) -> None:
    """apply + filter row contract: a course_id and, where present, list-of-
    string query/keyword fields. One bad row anywhere rejects the whole file.

    中文:apply 与 filter 的行契约:必须有 course_id;出现的 query / 关键词
    字段必须是字符串列表。任何一行不合格,整份文件都被拒。
    """
    for i, row in enumerate(rows, start=1):
        course_id = row.get("course_id")
        if not isinstance(course_id, str) or not course_id.strip():
            raise DocExpansionInputError(
                f"{src}: row {i} has no non-empty course_id")
        for field in ("student_queries", "keywords", "zh_keywords"):
            if field not in row:
                continue
            value = row[field]
            if not isinstance(value, list) or not all(
                isinstance(item, str) for item in value
            ):
                raise DocExpansionInputError(
                    f"{src}: row {i}: {field} must be a list of strings")


def _expansion_text(row: dict) -> str:
    parts = (
        row.get("student_queries", [])
        + row.get("keywords", [])
        + row.get("zh_keywords", [])
    )
    return "\n".join(p.strip() for p in parts if p and p.strip())


def _jsonl_error(args) -> int:
    print(f"!! jsonl file not found: {args.jsonl}. Nothing was written.",
          file=sys.stderr)
    return 1


def _db_error(db_path) -> int:
    # sqlite3.connect() creates a missing file: a mistyped --db-path used to
    # leave an empty database behind and only then fail on the missing table.
    # 中文:sqlite3.connect() 遇到不存在的文件会直接新建 —— 路径写错时,
    # 过去会先留下一个空库,再因为缺表报错。
    print(f"!! database not found: {db_path}; pass --db-path. "
          "Nothing was created.", file=sys.stderr)
    return 1


def _input_error(exc: DocExpansionInputError) -> int:
    print(f"!! {exc}. Nothing was written.", file=sys.stderr)
    return 1


def _discard(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _publish(tmp: Path, out: Path) -> None:
    """os.replace tmp onto out with the mode open(out, "w") would have given:
    mkstemp makes the file 0600, which would lock other users out of the output.

    中文:用 os.replace 把临时文件换到 out 上,权限照 open(out, "w") 会给的来:
    mkstemp 建出的文件是 0600,不改的话别的用户就读不了输出。
    """
    if out.exists():
        shutil.copymode(out, tmp)
    else:
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)
    os.replace(tmp, out)


def cmd_filter(args) -> int:
    """Reranker-score (query, course raw_text) pairs; drop weak queries.

    Doc2Query-- (ECIR'23): pruning hallucinated/irrelevant generated
    queries beats indexing everything (+16% effectiveness in their runs).
    zh_keywords / keywords are kept as-is — they're terms, not queries,
    and the cross-encoder isn't calibrated for bare keyword inputs.
    """
    import structlog  # noqa: PLC0415

    src = Path(args.jsonl)
    out = src.with_suffix(".filtered.jsonl")

    # Every check runs before the reranker is built and before the output
    # file is touched, so a bad run never replaces a good previous output.
    # 中文:所有检查都在构建 reranker 之前、在触碰输出文件之前完成,
    # 坏的一次运行绝不会覆盖掉之前的好输出。
    if not src.is_file():
        return _jsonl_error(args)
    if not Path(args.db_path).is_file():
        return _db_error(args.db_path)
    try:
        rows = _load_jsonl(src)
        _check_rows(rows, src)
    except DocExpansionInputError as exc:
        return _input_error(exc)

    from api.main import _build_inference_stack  # noqa: PLC0415
    from db.connection import connect  # noqa: PLC0415

    print(f"=> {len(rows)} expansion rows from {src}")

    _, reranker = _build_inference_stack(structlog.get_logger("docexp_filter"))
    if reranker is None:
        print("ERROR: reranker unavailable; cannot filter")
        return 1

    try:
        conn = connect(args.db_path)
    except sqlite3.Error as exc:
        print(f"!! could not open {args.db_path}: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1

    # Write to a sibling temp file and only os.replace it onto the real output
    # once the whole run succeeded: a crash mid-run leaves the previous output
    # byte-for-byte intact and no half-written file behind.
    # 中文:先写同目录下的临时文件,整轮跑成功后才用 os.replace 覆盖真正的
    # 输出:中途崩溃时,旧输出逐字节不变,也不会留下半截文件。
    tmp_out: Path | None = None
    kept = dropped = 0
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(out.parent), prefix=f"{out.name}.", suffix=".tmp")
        tmp_out = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for i, row in enumerate(rows):
                r = conn.execute(
                    "SELECT COALESCE(raw_text,'') AS t FROM courses "
                    "WHERE course_id = ?",
                    (row["course_id"],),
                ).fetchone()
                if r is None or not r["t"]:
                    continue
                queries = row.get("student_queries", [])
                if queries:
                    # One reranker pass per course: query-vs-own-doc.
                    scores = [
                        reranker.score(q, [r["t"]])[0] for q in queries
                    ]
                    keep = [
                        q for q, s in zip(queries, scores)
                        if s >= args.min_sigmoid
                    ]
                    dropped += len(queries) - len(keep)
                    kept += len(keep)
                    row["student_queries"] = keep
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                if (i + 1) % 500 == 0:
                    print(f"   {i + 1}/{len(rows)} (kept={kept} dropped={dropped})")
        _publish(tmp_out, out)
        tmp_out = None
    except Exception as exc:  # noqa: BLE001 — any failure keeps the old output
        _discard(tmp_out)
        print(f"!! filter failed: {type(exc).__name__}: {exc}; "
              f"{out} left unchanged.", file=sys.stderr)
        return 1
    finally:
        conn.close()
        _discard(tmp_out)

    print(f"=> queries kept={kept} dropped={dropped} -> {out}")
    return 0


def cmd_apply(args) -> int:
    from db.connection import connect  # noqa: PLC0415

    src = Path(args.jsonl)
    if not src.is_file():
        return _jsonl_error(args)
    if not Path(args.db_path).is_file():
        return _db_error(args.db_path)
    try:
        rows = _load_jsonl(src)
        _check_rows(rows, src)
    except DocExpansionInputError as exc:
        return _input_error(exc)

    conn = connect(args.db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(courses)")}
        column_missing = "search_expansion" not in cols
        if column_missing:
            print("=> ALTER TABLE courses ADD COLUMN search_expansion TEXT")

        updated = 0
        if not args.commit:
            for row in rows:
                if not _expansion_text(row):
                    continue
                updated += 1
            print(f"=> would update {updated} courses (DRY RUN)")
            return 0

        # Python's sqlite3 auto-begins only around DML, so the transaction is
        # opened explicitly here: the optional ALTER and every UPDATE are one
        # unit, committed once at the end or rolled back together.
        # 中文:Python 的 sqlite3 只在 DML 前自动开启事务,所以这里显式开启:
        # 可选的 ALTER 与所有 UPDATE 构成一个整体,最后一次性提交,
        # 或者整体回滚。
        if not conn.in_transaction:
            conn.execute("BEGIN")
        if column_missing:
            conn.execute(
                "ALTER TABLE courses ADD COLUMN search_expansion TEXT"
            )
        for row in rows:
            text = _expansion_text(row)
            if not text:
                continue
            cur = conn.execute(
                "UPDATE courses SET search_expansion = ? WHERE course_id = ?",
                (text, row["course_id"]),
            )
            updated += cur.rowcount
        conn.commit()
        print(f"=> updated {updated} courses (committed)")
    except sqlite3.Error as exc:
        conn.rollback()
        print(f"!! database error while writing {args.db_path}: "
              f"{type(exc).__name__}: {exc}; rolled back, nothing was committed.",
              file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


def cmd_glossary(args) -> int:
    src = Path(args.jsonl)
    # Checked before anything is created — glossary makes its output's parent
    # folder, so a mistyped --jsonl must fail first.
    # 中文:在任何创建动作之前检查 —— glossary 会建出输出文件的父目录,
    # 所以 --jsonl 写错时必须先失败。
    if not src.is_file():
        return _jsonl_error(args)
    try:
        rows = _load_jsonl(src)
    except DocExpansionInputError as exc:
        return _input_error(exc)

    from rag.hybrid import STOPWORDS  # noqa: PLC0415

    senses: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        for a in row.get("acronyms", []):
            acro = (a.get("acronym") or "").strip().upper()
            exp = (a.get("expansion") or "").strip()
            if not _ACRO_OK_RE.match(acro) or not exp:
                continue
            if acro.lower() in STOPWORDS:
                continue
            # Junk guard: an "expansion" that's just the acronym again, or
            # implausibly short, carries no retrieval signal.
            if len(exp) < 6 or exp.upper() == acro:
                continue
            senses[acro][exp.lower()] += 1

    glossary = {
        acro: [s for s, _ in counter.most_common(3)]
        for acro, counter in sorted(senses.items())
        if counter
    }
    out = Path(args.out)
    print(f"=> {len(glossary)} acronyms mined "
          f"(multi-sense: {sum(1 for v in glossary.values() if len(v) > 1)})")
    if args.commit:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(glossary, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        print(f"=> wrote {out}")
    else:
        sample = dict(list(glossary.items())[:8])
        print(json.dumps(sample, indent=2, ensure_ascii=False))
        print("   (DRY RUN — pass --commit to write)")
    return 0


def cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_filter = sub.add_parser("filter")
    p_filter.add_argument("--jsonl", required=True)
    p_filter.add_argument("--db-path", default="/data/courses.db")
    p_filter.add_argument(
        "--min-sigmoid", type=float, default=0.2,
        help="Drop generated queries scoring below this against their own "
        "course text (Doc2Query-- pruning).",
    )

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--jsonl", required=True)
    p_apply.add_argument("--db-path", required=True)
    p_apply.add_argument("--commit", action="store_true")

    p_gl = sub.add_parser("glossary")
    p_gl.add_argument("--jsonl", required=True)
    p_gl.add_argument(
        "--out", default=str(PROJECT_ROOT / "data" / "acronym_glossary.json")
    )
    p_gl.add_argument("--commit", action="store_true")

    args = ap.parse_args()
    return {"filter": cmd_filter, "apply": cmd_apply, "glossary": cmd_glossary}[
        args.cmd
    ](args)


if __name__ == "__main__":
    sys.exit(cli())
