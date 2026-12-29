"""Rebuild the FAISS index from SQLite. ADR-0013 disaster-recovery script.

When to run:
  - FAISS index file lost / corrupted
  - Schema migration changed embedding semantics
  - Switching embedding model (bge-m3 -> something else)
  - Periodic sanity check (FAISS contains every status='indexed' row)
  - Incremental sync of newly indexed or deleted courses

The script:
  1. Reads all courses with status='indexed' from SQLite.
  2. In full mode:
     - Embeds raw_text via Embedder (bge-m3 by default).
     - Builds a fresh FAISS index, writes to disk with atomic replace & manifest.
  3. In incremental mode:
     - Loads the existing index WITH checksum verification.
     - Refuses to reuse vectors from a different or unknown runtime. Use
       --trust-unlabeled-index only if all three runtime fields are absent
       and you have confirmed the same backend, device and precision.
       中文：仅当旧清单三项全缺且已确认后端、设备、精度与本次一致时，
       才能加 --trust-unlabeled-index 复用旧向量。
     - Diffs by id AND by text fingerprint: new ids are embedded, gone ids are
       removed, and ids whose raw_text changed are re-embedded (a vector is
       only "retained" when it was computed from the exact current text).
     - Falls back to a full rebuild — and says why (`fallback_reason`) — when
       it cannot be sure: index missing/corrupt/torn, no manifest (unknown
       model), a different --model-name than the index was built with, or a
       retained course without a recorded fingerprint (legacy build).
     中文：增量模式按 id 和文本指纹双重比对：新增的嵌入、消失的删除、
     raw_text 变过的重新嵌入；无法确定时（索引缺失/损坏/撕裂、无清单、
     模型名不同、旧构建缺指纹）退回全量重建并给出 fallback_reason。

Usage:
    python scripts/rebuild_faiss.py
    python scripts/rebuild_faiss.py --incremental
    python scripts/rebuild_faiss.py --db-path /tmp/x.db --index-path /tmp/idx
    python scripts/rebuild_faiss.py --all --incremental  # add pending courses, keep indexed ones
    (then scripts/mark_pending_indexed.py; --status pending alone is refused once any course is indexed)
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from db.connection import connect  # noqa: E402
from rag.embedder import BGEM3Embedder, EmbedderProtocol  # noqa: E402
from rag.index import FaissIndex, text_fingerprint  # noqa: E402


class StatusFilterDropsIndexedError(ValueError):
    """A status filter other than 'indexed' would leave indexed courses out of the index.
    中文：除 indexed 以外的状态筛选会把已建索引的课排除在外。"""


class EmbeddingMismatchError(ValueError):
    """The encoder disagrees with the manifest. 中文：编码器与清单不一致。"""


# The versions before the runtime labels never passed --model-name on to the encoder, only to the manifest.
# 中文：没有设备标签的老版本，--model-name 只写进清单，没有传给编码器，向量都是这个型号编的。
UNLABELED_MODEL = "BAAI/bge-m3"


def _embedding_runtime(embedder: EmbedderProtocol) -> dict[str, str]:
    # Test encoders may implement encode alone. Never label them as PyTorch by default.
    # 中文：测试编码器可能只有 encode，不能默认当成 PyTorch。
    backend = getattr(embedder, "backend", type(embedder).__name__)
    resolve = getattr(embedder, "resolve_device", None)
    device = resolve() if resolve else getattr(embedder, "device", None) or "unknown"
    precision = getattr(embedder, "precision", None)
    if precision is None and hasattr(embedder, "use_fp16"):
        # FlagEmbedding casts the model to float32 for CPU inference.
        # 中文：FlagEmbedding 在 CPU 推理前会将模型转为 float32。
        precision = "fp16" if device != "cpu" and embedder.use_fp16 else "fp32"
    return {
        "embedding_backend": backend,
        "embedding_device": device,
        "embedding_precision": precision or "unknown",
    }


def _load_for_incremental(
    index_path: Path, model_name: str, runtime: dict[str, str], target_ids: set[str],
    *, trust_unlabeled_index: bool = False, include_all: bool = False,
) -> tuple[FaissIndex | None, str | None]:
    """The existing index if it is safe to extend, else (None, reason).
    中文：现有索引可以安全地在其上增量更新时返回它，否则返回 (None, 原因)。"""
    if not (index_path / FaissIndex.INDEX_FILE).exists():
        return None, "missing_index"
    try:
        existing = FaissIndex.load(index_path, verify_checksums=True)
    except Exception:  # noqa: BLE001 — any unreadable/torn/corrupt set => full rebuild
        return None, "unreadable_or_corrupt_index"
    manifest = existing.manifest
    if manifest is None:
        return None, "no_manifest_unknown_model"
    reason = None
    if manifest.get("embedding_model") != model_name:
        reason = "model_changed"
    elif any(existing.fingerprint(cid) is None for cid in existing.course_ids & target_ids):
        reason = "missing_fingerprints"

    rebuild_hint = (
        "Keep --all and remove --incremental to rebuild.\n中文：保留 --all，去掉 --incremental 全量重建。"
        if include_all
        else "Rebuild without --incremental, keeping the same status filter.\n"
        "中文：去掉 --incremental 重建，保持原来的状态筛选。"
    )
    if not reason and runtime.keys().isdisjoint(manifest):
        if model_name != UNLABELED_MODEL:
            raise EmbeddingMismatchError(
                f"The versions that wrote no runtime labels always encoded with {UNLABELED_MODEL}, whatever "
                f"--model-name said, so this index does not hold vectors of {model_name}.\n"
                f"中文：没记设备的老版本一律用 {UNLABELED_MODEL} 编，不管 --model-name 写的是什么，"
                f"所以这份索引里不是 {model_name} 的向量。\n{rebuild_hint}"
            )
        if trust_unlabeled_index:
            return existing, None
        raise EmbeddingMismatchError(
            "This legacy index has no runtime labels. Retry with --trust-unlabeled-index "
            "only if you have verified that all three settings match this run "
            f"({runtime['embedding_backend']}, {runtime['embedding_device']}, {runtime['embedding_precision']}).\n"
            "中文：这份索引是老版本建的，没记是哪种设备建的。"
            "只有确认后端、设备和精度与本次一致，才能加 --trust-unlabeled-index 重试。\n"
            f"{rebuild_hint}"
        )

    # Never waive a partial record or a conflict when reusing vectors.
    # 中文：复用向量时，部分缺失或已记录的值不符都不能放行。
    for key, value in runtime.items():
        if reason and manifest.get(key) is None:
            continue
        if manifest.get(key) != value:
            raise EmbeddingMismatchError(
                f"{key} mismatch: index={manifest.get(key)!r}, encoder={value!r}. "
                f"{rebuild_hint}"
            )
    if reason:
        return None, reason
    return existing, None


def rebuild(
    *,
    db_path: str | Path,
    index_path: str | Path,
    embedder: EmbedderProtocol | None = None,
    status_filter: str | None = "indexed",
    batch_size: int = 32,
    model_name: str = "BAAI/bge-m3",
    incremental: bool = False,
    trust_unlabeled_index: bool = False,
) -> dict[str, Any]:
    """Rebuild or incrementally update FAISS index from SQLite.

    Full mode returns {embedded, skipped_no_text}. Incremental mode adds
    removed / retained / reembedded_changed / fallback_full / fallback_reason;
    `embedded` counts every vector computed this run (new + changed).
    `embedder` is injectable so tests pass a fake. Default builds BGEM3Embedder
    on demand (lazy ~2.3GB model download on first encode call).
    """
    conn = connect(db_path)
    try:
        sql = "SELECT course_id, raw_text FROM courses"
        params: list = []
        if status_filter:
            sql += " WHERE status = ?"
            params.append(status_filter)
        sql += " ORDER BY course_id"

        rows = conn.execute(sql, params).fetchall()
        # The index holds only the filtered rows, so a non-indexed filter would drop every indexed course.
        # 中文：索引只含筛出的课，筛 indexed 以外的状态会把已建好的课全丢掉。
        if status_filter and status_filter != "indexed":
            dropped = conn.execute(
                "SELECT COUNT(*) FROM courses WHERE status = 'indexed' AND raw_text IS NOT NULL AND raw_text != ''"
            ).fetchone()[0]
            if dropped:
                raise StatusFilterDropsIndexedError(
                    f"--status {status_filter} would drop {dropped} already-indexed course(s) from the index. "
                    "To add new courses run --all --incremental, then scripts/mark_pending_indexed.py.\n"
                    f"中文：--status {status_filter} 会让 {dropped} 门已建好索引的课掉出索引。"
                    "要加新课请用 --all --incremental，再跑 scripts/mark_pending_indexed.py。"
                )
    finally:
        conn.close()

    course_ids: list[str] = []
    target_map: dict[str, str] = {}
    skipped_no_text = 0
    for row in rows:
        cid = row["course_id"]
        raw = row["raw_text"]
        if not raw:
            skipped_no_text += 1
            continue
        course_ids.append(cid)
        target_map[cid] = raw

    if embedder is None:
        embedder = BGEM3Embedder(model_name=model_name, batch_size=batch_size)
    actual_model = getattr(embedder, "model_name", model_name)
    if actual_model != model_name:
        raise EmbeddingMismatchError(
            f"Embedding model mismatch: encoder={actual_model!r}, manifest={model_name!r}."
        )
    runtime = _embedding_runtime(embedder)

    target_index_path = Path(index_path)
    target_fp = {cid: text_fingerprint(raw) for cid, raw in target_map.items()}

    fallback_reason: str | None = None
    if incremental:
        target_ids = set(target_map)
        existing_index, fallback_reason = _load_for_incremental(
            target_index_path, model_name, runtime, target_ids,
            trust_unlabeled_index=trust_unlabeled_index, include_all=status_filter is None,
        )
        if existing_index is not None:
            existing_ids = existing_index.course_ids
            kept = existing_ids & target_ids
            changed = sorted(cid for cid in kept if existing_index.fingerprint(cid) != target_fp[cid])
            to_remove = sorted(existing_ids - target_ids)
            to_add = sorted(target_ids - existing_ids)

            if to_remove or changed:
                existing_index.remove(to_remove + changed)

            reembed = sorted(to_add + changed)
            if reembed:
                vectors = embedder.encode([target_map[cid] for cid in reembed], normalize=True)
                existing_index.add(vectors, reembed, fingerprints=[target_fp[cid] for cid in reembed])

            existing_index.save(target_index_path, model_name=model_name, atomic=True, **runtime)
            return {
                "embedded": len(reembed),
                "reembedded_changed": len(changed),
                "removed": len(to_remove),
                "retained": len(kept) - len(changed),
                "skipped_no_text": skipped_no_text,
                "fallback_full": False,
                "fallback_reason": None,
            }

    # Full rebuild (or fallback from an incremental run that could not be trusted)
    index = FaissIndex()
    if course_ids:
        texts = [target_map[cid] for cid in course_ids]
        vectors = embedder.encode(texts, normalize=True)
        index.add(vectors, course_ids, fingerprints=[target_fp[cid] for cid in course_ids])

    index.save(target_index_path, model_name=model_name, atomic=True, **runtime)

    if incremental:
        return {
            "embedded": len(course_ids),
            "reembedded_changed": 0,
            "removed": 0,
            "retained": 0,
            "skipped_no_text": skipped_no_text,
            "fallback_full": True,
            "fallback_reason": fallback_reason,
        }

    return {
        "embedded": len(course_ids),
        "skipped_no_text": skipped_no_text,
    }


def cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None, help="Override settings.sqlite_path")
    parser.add_argument("--index-path", default=None, help="Override settings.faiss_index_path")
    parser.add_argument(
        "--status", default="indexed",
        help="Embed only rows with this status (default: indexed). Any other status is refused while "
             "indexed courses exist; use --all --incremental to add pending courses",
    )
    parser.add_argument("--all", action="store_true",
                        help="Ignore status filter (embed every row with raw_text)")
    parser.add_argument("--incremental", action="store_true",
                        help="Incremental update against existing index if valid")
    parser.add_argument(
        "--trust-unlabeled-index", action="store_true",
        help="With --incremental, trust a legacy index missing all three runtime fields "
             "only after confirming the same backend, device and precision",
    )
    parser.add_argument(
        "--model-name", default=None,
        help="Model for encoding and the manifest (default: settings.embedding_model)",
    )
    args = parser.parse_args()

    if args.db_path is None or args.index_path is None or args.model_name is None:
        from config import settings  # noqa: PLC0415
        db_path = args.db_path or settings.sqlite_path
        index_path = args.index_path or settings.faiss_index_path
        args.model_name = args.model_name or settings.embedding_model
    else:
        db_path = args.db_path
        index_path = args.index_path

    status = None if args.all else args.status

    mode_str = "INCREMENTAL" if args.incremental else "FULL"
    print(f"=> rebuilding FAISS index (mode={mode_str})")
    print(f"   db:    {db_path}")
    print(f"   index: {index_path}")
    print(f"   filter: status={status if status else 'ANY'}")
    print(f"   model:  {args.model_name}")

    try:
        counts = rebuild(
            db_path=db_path,
            index_path=index_path,
            status_filter=status,
            model_name=args.model_name,
            incremental=args.incremental,
            trust_unlabeled_index=args.trust_unlabeled_index,
        )
    except (StatusFilterDropsIndexedError, EmbeddingMismatchError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"=> embedded     : {counts['embedded']}")
    if args.incremental:
        print(f"   re-embedded (raw_text changed): {counts['reembedded_changed']}")
        print(f"   removed      : {counts['removed']}")
        print(f"   retained     : {counts['retained']}")
        if counts["fallback_full"]:
            print(f"   note         : full rebuild ({counts['fallback_reason']})")
    print(f"   skipped (no raw_text): {counts['skipped_no_text']}")
    return 0


if __name__ == "__main__":
    sys.exit(cli())
