"""Tests for scripts/rebuild_faiss — uses fake embedder, no model download."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

from db.repository import CourseRepository
from rag.embedder import BGEM3Embedder, EMBEDDING_DIM, _l2_normalize
from rag.index import FaissIndex
from schemas.course import Course
from scripts.init_db import init_database
from scripts.rebuild_faiss import rebuild


class _DeterministicEmbedder:
    """Hashes each text to a stable vector. No model load."""

    def encode(self, texts: list[str], *, normalize: bool = True) -> np.ndarray:
        vecs = []
        for t in texts:
            # hash(t) is salted per process; sha256 keeps the vectors stable across runs.
            seed = int.from_bytes(hashlib.sha256(t.encode("utf-8")).digest()[:8], "big")
            rng = np.random.default_rng(seed)
            vecs.append(rng.standard_normal(EMBEDDING_DIM, dtype=np.float32))
        out = np.vstack(vecs).astype(np.float32)
        return _l2_normalize(out) if normalize else out


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    """Create a tmp DB with 3 courses: 2 indexed (with raw_text), 1 pending."""
    db_path = tmp_path / "rebuild_test.db"
    init_database(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    repo = CourseRepository(conn)

    repo.insert(
        Course(course_id="c-1", primary_code="CS 5800", primary_name="Algos"),
        raw_text="syllabus body about algorithms",
    )
    repo.mark_indexed("c-1")

    repo.insert(
        Course(course_id="c-2", primary_code="AAI 6600", primary_name="Applied AI"),
        raw_text="syllabus body about applied AI",
    )
    repo.mark_indexed("c-2")

    # Pending row WITH text — should be excluded from default rebuild
    repo.insert(
        Course(course_id="c-pending", primary_code="DS 5220", primary_name="ML"),
        raw_text="pending row body",
    )
    # status defaults to 'pending'

    conn.commit()
    conn.close()
    return db_path


# === default rebuild (status='indexed') ===

def test_rebuild_indexed_only(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    counts = rebuild(
        db_path=seeded_db, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        status_filter="indexed",
    )
    assert counts == {"embedded": 2, "skipped_no_text": 0}

    loaded = FaissIndex.load(out_dir)
    assert loaded.count == 2
    assert "c-1" in loaded
    assert "c-2" in loaded
    assert "c-pending" not in loaded


def test_rebuild_includes_pending_when_no_filter(
    seeded_db: Path, tmp_path: Path,
) -> None:
    """status_filter=None embeds everything with raw_text."""
    out_dir = tmp_path / "faiss_idx"
    counts = rebuild(
        db_path=seeded_db, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        status_filter=None,
    )
    assert counts["embedded"] == 3

    loaded = FaissIndex.load(out_dir)
    assert "c-pending" in loaded


def test_rebuild_skips_rows_with_null_raw_text(
    tmp_path: Path,
) -> None:
    """Rows with raw_text NULL must not crash the embedder; just skip."""
    db_path = tmp_path / "test.db"
    init_database(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    repo = CourseRepository(conn)

    repo.insert(Course(course_id="c-1", primary_code="CS 5800",
                       primary_name="Algos"))  # no raw_text
    repo.mark_indexed("c-1")
    repo.insert(
        Course(course_id="c-2", primary_code="AAI 6600", primary_name="x"),
        raw_text="actual content",
    )
    repo.mark_indexed("c-2")
    conn.commit()
    conn.close()

    out_dir = tmp_path / "faiss_idx"
    counts = rebuild(
        db_path=db_path, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
    )
    assert counts == {"embedded": 1, "skipped_no_text": 1}


def test_rebuild_empty_db(tmp_path: Path) -> None:
    """Empty courses table -> rebuild produces an empty index, no error."""
    db_path = tmp_path / "empty.db"
    init_database(db_path)

    out_dir = tmp_path / "faiss_idx"
    counts = rebuild(
        db_path=db_path, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
    )
    assert counts == {"embedded": 0, "skipped_no_text": 0}

    loaded = FaissIndex.load(out_dir)
    assert loaded.count == 0


def test_rebuild_overwrites_existing_index(
    seeded_db: Path, tmp_path: Path,
) -> None:
    """Calling rebuild() twice should produce a fresh index, not append."""
    out_dir = tmp_path / "faiss_idx"
    rebuild(
        db_path=seeded_db, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
    )
    counts = rebuild(
        db_path=seeded_db, index_path=out_dir,
        embedder=_DeterministicEmbedder(),
    )
    # Second run produces same count, not 4
    assert counts["embedded"] == 2

    loaded = FaissIndex.load(out_dir)
    assert loaded.count == 2

# === 08B Manifest & Incremental Rebuild Tests ===

def test_rebuild_writes_manifest(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        model_name="custom/test-model",
    )
    manifest_path = out_dir / FaissIndex.MANIFEST_FILE
    assert manifest_path.exists()

    loaded = FaissIndex.load(out_dir, expected_model="custom/test-model", verify_checksums=True)
    assert loaded.count == 2
    assert loaded.manifest is not None
    assert loaded.manifest["embedding_model"] == "custom/test-model"


def test_rebuild_incremental_fallback_when_no_existing_index(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    counts = rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        incremental=True,
    )
    assert counts["embedded"] == 2
    assert counts["fallback_full"] is True

    loaded = FaissIndex.load(out_dir)
    assert loaded.count == 2
    assert "c-1" in loaded and "c-2" in loaded


def test_rebuild_incremental_add_and_remove(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    # 1. Initial build (2 courses: c-1, c-2)
    rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
    )

    # 2. Add course c-3 to SQLite
    conn = sqlite3.connect(str(seeded_db))
    conn.row_factory = sqlite3.Row
    repo = CourseRepository(conn)
    repo.insert(
        Course(course_id="c-3", primary_code="CS 7000", primary_name="Advanced"),
        raw_text="syllabus body for c-3",
    )
    repo.mark_indexed("c-3")
    conn.commit()
    conn.close()

    # Incremental update: should only embed c-3
    counts = rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        incremental=True,
    )
    assert counts["embedded"] == 1
    assert counts["removed"] == 0
    assert counts["retained"] == 2
    assert counts["fallback_full"] is False

    loaded = FaissIndex.load(out_dir, verify_checksums=True)
    assert loaded.count == 3
    assert "c-1" in loaded and "c-2" in loaded and "c-3" in loaded

    # 3. Change c-1 status to pending (should be removed from index)
    conn = sqlite3.connect(str(seeded_db))
    conn.execute("UPDATE courses SET status = 'pending' WHERE course_id = 'c-1'")
    conn.commit()
    conn.close()

    counts = rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        incremental=True,
    )
    assert counts["embedded"] == 0
    assert counts["removed"] == 1
    assert counts["retained"] == 2
    assert counts["fallback_full"] is False

    loaded = FaissIndex.load(out_dir, verify_checksums=True)
    assert loaded.count == 2
    assert "c-1" not in loaded
    assert "c-2" in loaded and "c-3" in loaded


def test_rebuild_incremental_corrupted_index_fallback(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / FaissIndex.INDEX_FILE).write_bytes(b"corrupted binary data")

    counts = rebuild(
        db_path=seeded_db,
        index_path=out_dir,
        embedder=_DeterministicEmbedder(),
        incremental=True,
    )
    assert counts["fallback_full"] is True
    assert counts["fallback_reason"] == "unreadable_or_corrupt_index"
    assert counts["embedded"] == 2

    loaded = FaissIndex.load(out_dir, verify_checksums=True)
    assert loaded.count == 2


# === Review 2026-10-03: staleness + model safety of --incremental ===


def _set_raw_text(db: Path, course_id: str, text: str) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE courses SET raw_text=? WHERE course_id=?", (text, course_id))
    conn.commit()
    conn.close()


def test_incremental_reembeds_courses_whose_raw_text_changed(seeded_db: Path, tmp_path: Path) -> None:
    """A catalog re-scrape keeps ids but rewrites descriptions. The old
    incremental mode kept every such vector (retained=2, embedded=0)."""
    out_dir = tmp_path / "faiss_idx"
    embedder = _DeterministicEmbedder()
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=embedder)
    _set_raw_text(seeded_db, "c-1", "COMPLETELY NEW description")

    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=embedder, incremental=True)
    assert counts["fallback_full"] is False
    assert counts["reembedded_changed"] == 1
    assert counts["embedded"] == 1
    assert counts["retained"] == 1 and counts["removed"] == 0

    loaded = FaissIndex.load(out_dir, verify_checksums=True)
    fresh = embedder.encode(["COMPLETELY NEW description"])[0]
    top_id, top_score = loaded.search(fresh, k=1)[0]
    assert top_id == "c-1" and top_score == pytest.approx(1.0, abs=1e-5)


def test_incremental_adds_every_new_course(seeded_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "index"
    rebuild(db_path=seeded_db, index_path=out, embedder=_DeterministicEmbedder())
    new = [f"n-{number}" for number in range(70)]  # More than two batches of 32.
    with sqlite3.connect(str(seeded_db)) as conn:
        conn.row_factory = sqlite3.Row
        repo = CourseRepository(conn)
        for number, course_id in enumerate(new):
            repo.insert(Course(course_id=course_id, primary_code=f"NEW {1000 + number}", primary_name="New"),
                        raw_text=f"new body {number}")
            repo.mark_indexed(course_id)
    rebuild(db_path=seeded_db, index_path=out, embedder=_DeterministicEmbedder(), incremental=True)
    assert FaissIndex.load(out).course_ids == {"c-1", "c-2", *new}


def test_incremental_unchanged_text_embeds_nothing(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(), incremental=True)
    assert counts["embedded"] == 0 and counts["retained"] == 2 and counts["fallback_full"] is False


def test_incremental_model_change_rebuilds_everything(seeded_db: Path, tmp_path: Path) -> None:
    """Never mix two models' vectors under one manifest label."""
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(), model_name="model-A")
    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(),
                     model_name="model-B", incremental=True)
    assert counts["fallback_full"] is True and counts["fallback_reason"] == "model_changed"
    assert counts["embedded"] == 2
    assert FaissIndex.load(out_dir, expected_model="model-B", verify_checksums=True).count == 2


def test_incremental_legacy_index_without_fingerprints_rebuilds(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    legacy = FaissIndex()
    emb = _DeterministicEmbedder()
    legacy.add(emb.encode(["syllabus body about algorithms", "syllabus body about applied AI"]), ["c-1", "c-2"])
    legacy.save(out_dir)  # manifest yes, fingerprints no (pre-fingerprint build)
    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=emb, incremental=True)
    assert counts["fallback_full"] is True and counts["fallback_reason"] == "missing_fingerprints"
    loaded = FaissIndex.load(out_dir)
    assert loaded.fingerprint("c-1") is not None and loaded.fingerprint("c-2") is not None


def test_incremental_without_manifest_rebuilds(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    (out_dir / FaissIndex.MANIFEST_FILE).unlink()
    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(), incremental=True)
    assert counts["fallback_full"] is True and counts["fallback_reason"] == "no_manifest_unknown_model"


def test_incremental_torn_index_set_rebuilds(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    other = FaissIndex()
    other.add(_DeterministicEmbedder().encode(["x", "y"]), ["c-2", "c-1"])
    other.save(tmp_path / "other")
    (out_dir / FaissIndex.INDEX_FILE).write_bytes((tmp_path / "other" / FaissIndex.INDEX_FILE).read_bytes())
    counts = rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(), incremental=True)
    assert counts["fallback_full"] is True and counts["fallback_reason"] == "unreadable_or_corrupt_index"
    assert FaissIndex.load(out_dir, verify_checksums=True).count == 2


# === --status pending must not drop already-indexed courses ===


class _CountingEmbedder(_DeterministicEmbedder):
    def __init__(self) -> None:
        self.calls = 0

    def encode(self, texts: list[str], *, normalize: bool = True) -> np.ndarray:
        self.calls += 1
        return super().encode(texts, normalize=normalize)


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}


def _vector_bytes(directory: Path) -> dict[str, bytes]:
    import faiss

    index = FaissIndex.load(directory, verify_checksums=True)
    flat = faiss.downcast_index(index._index.index)
    ids = faiss.vector_to_array(index._index.id_map)
    return {index._id_to_course[int(cid)]: flat.reconstruct(i).tobytes() for i, cid in enumerate(ids)}


@pytest.fixture
def legacy_index(seeded_db, tmp_path, monkeypatch):
    out = tmp_path / "index"
    rebuild(db_path=seeded_db, index_path=out, embedder=_DeterministicEmbedder())
    path = out / FaissIndex.MANIFEST_FILE
    manifest = FaissIndex.get_manifest(out)
    for field in ("embedding_backend", "embedding_device", "embedding_precision"):
        del manifest[field]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    encoded = []

    def encode(self, texts, *, normalize=True):
        encoded.extend(texts)
        return _DeterministicEmbedder().encode(texts, normalize=normalize)

    monkeypatch.setattr("rag.embedder.pick_device", lambda: "cuda")
    monkeypatch.setattr(BGEM3Embedder, "encode", encode)
    monkeypatch.setattr(sys, "argv", [
        "rebuild", "--db-path", str(seeded_db), "--index-path", str(out),
        "--model-name", "BAAI/bge-m3", "--incremental",
    ])
    return out, encoded


def test_cli_trust_unlabeled_adds_only_new_course(legacy_index):
    from scripts import rebuild_faiss as script

    out, encoded = legacy_index
    before = _vector_bytes(out)
    assert set(before) == {"c-1", "c-2"}
    sys.argv.extend(["--all", "--trust-unlabeled-index"])
    assert script.cli() == 0
    assert encoded == ["pending row body"]
    after = _vector_bytes(out)
    assert set(after) == {*before, "c-pending"}
    assert {cid: after[cid] for cid in before} == before
    manifest = FaissIndex.get_manifest(out)
    assert manifest["embedding_backend"] == "pytorch"
    assert manifest["embedding_device"] == "cuda"
    assert manifest["embedding_precision"] == "fp16"


def test_cli_unlabeled_requires_opt_in(legacy_index, capsys):
    from scripts import rebuild_faiss as script

    out, encoded = legacy_index
    before = _snapshot(out)
    assert script.cli() == 2
    assert not encoded and _snapshot(out) == before
    error = capsys.readouterr().err
    assert "老版本" in error and "--trust-unlabeled-index" in error
    assert "--incremental" in error and "--all" not in error


def test_cli_trust_needs_the_model_old_versions_really_used(legacy_index, capsys):
    # They encoded with the default whatever --model-name said, and wrote down the name they were given.
    # 中文：老版本不管 --model-name 写什么，都用默认型号编，记下来的却是给它的那个名字。
    from scripts import rebuild_faiss as script

    out, encoded = legacy_index
    manifest = {**FaissIndex.get_manifest(out), "embedding_model": "other/encoder"}
    (out / FaissIndex.MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    before = _snapshot(out)
    sys.argv[sys.argv.index("BAAI/bge-m3")] = "other/encoder"
    sys.argv.extend(["--all", "--trust-unlabeled-index"])
    assert script.cli() == 2
    assert not encoded and _snapshot(out) == before
    error = capsys.readouterr().err
    assert "BAAI/bge-m3" in error and "--incremental" in error


@pytest.mark.parametrize("labels", [
    {"embedding_backend": "pytorch", "embedding_device": "cpu", "embedding_precision": "fp16"},
    {"embedding_backend": "other", "embedding_device": "cuda", "embedding_precision": "fp16"},
    {"embedding_backend": "pytorch", "embedding_device": "cuda", "embedding_precision": "fp32"},
    {"embedding_device": "cuda"},
    {"embedding_backend": "pytorch", "embedding_precision": "fp16"},
])
def test_cli_trust_does_not_override_partial_or_conflicting_labels(legacy_index, capsys, labels):
    from scripts import rebuild_faiss as script

    out, encoded = legacy_index
    manifest = FaissIndex.get_manifest(out)
    (out / FaissIndex.MANIFEST_FILE).write_text(json.dumps({**manifest, **labels}), encoding="utf-8")
    before = _snapshot(out)
    sys.argv.extend(["--all", "--trust-unlabeled-index"])
    assert script.cli() == 2
    assert not encoded and _snapshot(out) == before
    assert "embedding_" in capsys.readouterr().err


@pytest.mark.parametrize(("model", "batch"), [("custom/encoder", 7), ("BAAI/bge-m3", 32)])
def test_rebuild_encoder_matches_manifest(seeded_db, tmp_path, monkeypatch, model, batch):
    from types import SimpleNamespace

    seen = []

    def make_model(name, **options):
        def encode(texts, **kwargs):
            seen.append((name, kwargs["batch_size"], options["devices"]))
            return {"dense_vecs": _DeterministicEmbedder().encode(texts)}

        return SimpleNamespace(encode=encode)

    monkeypatch.setitem(sys.modules, "FlagEmbedding", SimpleNamespace(BGEM3FlagModel=make_model))
    monkeypatch.setattr("rag.embedder.pick_device", lambda: "cpu")
    out = tmp_path / "index"
    kwargs = {} if batch == 32 else dict(model_name=model, batch_size=batch)
    rebuild(db_path=seeded_db, index_path=out, **kwargs)
    manifest = FaissIndex.load(out, expected_model=model, verify_checksums=True).manifest
    assert seen == [(manifest["embedding_model"], batch, ["cpu"])]


@pytest.mark.parametrize("incremental", [False, True])
def test_rebuild_rejects_mislabeled_encoder(seeded_db, tmp_path, incremental):
    out = tmp_path / "index"
    encoder = _CountingEmbedder()
    encoder.model_name = "actual/encoder"
    with pytest.raises(ValueError, match="model") as exc:
        rebuild(db_path=seeded_db, index_path=out, embedder=encoder,
                model_name="wrong/label", incremental=incremental)
    assert "actual/encoder" in str(exc.value) and "wrong/label" in str(exc.value)
    assert encoder.calls == 0 and not out.exists()


@pytest.mark.parametrize("change_model", [False, True])
def test_cli_refuses_device_change_before_writing(
    seeded_db, tmp_path, monkeypatch, capsys, change_model,
):
    from scripts import rebuild_faiss as script

    device = "cpu"
    out = tmp_path / "index"
    fake = _CountingEmbedder()
    monkeypatch.setattr("rag.embedder.pick_device", lambda: device)
    monkeypatch.setattr(BGEM3Embedder, "encode", fake.encode)
    args = ["rebuild", "--db-path", str(seeded_db), "--index-path", str(out),
            "--model-name", "custom/encoder", "--all"]
    monkeypatch.setattr(sys, "argv", args)
    assert script.cli() == 0
    before = _snapshot(out)
    device = "cuda"
    if change_model:
        args[args.index("--model-name") + 1] = "another/encoder"
    args.append("--incremental")
    assert script.cli() == 2
    error = capsys.readouterr().err
    assert "cpu" in error and "cuda" in error and "--all" in error
    assert _snapshot(out) == before and fake.calls == 1
    args.pop()
    assert script.cli() == 0
    assert FaissIndex.get_manifest(out)["embedding_device"] == "cuda"


@pytest.mark.parametrize(("device", "half", "precision"), [
    ("cpu", True, "fp32"), ("cuda", True, "fp16"), ("mps", False, "fp32"),
])
def test_build_device_recorded_and_retained(
    seeded_db, tmp_path, monkeypatch, device, half, precision,
):
    encoder = BGEM3Embedder(use_fp16=half)
    monkeypatch.setattr("rag.embedder.pick_device", lambda: device)
    monkeypatch.setattr(encoder, "encode", _DeterministicEmbedder().encode)
    out = tmp_path / "index"
    for incremental in (False, True):
        counts = rebuild(db_path=seeded_db, index_path=out, embedder=encoder,
                         incremental=incremental)
        assert counts["embedded"] == (0 if incremental else 2)
        manifest = FaissIndex.load(out, verify_checksums=True).manifest
        assert manifest.get("embedding_backend") == "pytorch"
        assert manifest.get("embedding_device") == device
        assert manifest.get("embedding_precision") == precision


@pytest.mark.parametrize("field", ["backend", "device", "precision", "legacy"])
def test_incremental_refuses_unknown_or_changed_build(
    seeded_db, tmp_path, monkeypatch, field,
):
    out = tmp_path / "index"
    encoder = BGEM3Embedder(device="cpu")
    fake = _CountingEmbedder()
    monkeypatch.setattr(encoder, "encode", fake.encode)
    rebuild(db_path=seeded_db, index_path=out, embedder=encoder)
    path = out / FaissIndex.MANIFEST_FILE
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if field == "legacy":
        for key in ("embedding_backend", "embedding_device", "embedding_precision"):
            manifest.pop(key, None)
    else:
        manifest["embedding_" + field] = "different"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert FaissIndex.load(out, expected_model="BAAI/bge-m3", verify_checksums=True).count == 2
    before = _snapshot(out)
    _set_raw_text(seeded_db, "c-1", "changed")
    with pytest.raises(ValueError, match="--incremental") as exc:
        rebuild(db_path=seeded_db, index_path=out, embedder=encoder, incremental=True)
    assert "--all" not in str(exc.value)
    assert field == "legacy" or field in str(exc.value)
    assert fake.calls == 1 and _snapshot(out) == before
    assert rebuild(db_path=seeded_db, index_path=out, embedder=encoder)["embedded"] == 2


@pytest.mark.parametrize("incremental", [False, True])
def test_status_pending_refused_when_indexed_courses_exist(
    seeded_db: Path, tmp_path: Path, incremental: bool,
) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    before = _snapshot(out_dir)
    embedder = _CountingEmbedder()
    with pytest.raises(ValueError, match="--all --incremental") as exc:
        rebuild(db_path=seeded_db, index_path=out_dir, embedder=embedder,
                status_filter="pending", incremental=incremental)
    assert "2" in str(exc.value) and "mark_pending_indexed" in str(exc.value)
    assert embedder.calls == 0
    assert _snapshot(out_dir) == before


def test_cli_status_pending_exits_2_with_hint(
    seeded_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    import scripts.rebuild_faiss as mod

    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    before = _snapshot(out_dir)
    embedder = _CountingEmbedder()
    monkeypatch.setattr(mod, "BGEM3Embedder", lambda: embedder)
    monkeypatch.setattr(sys, "argv", [
        "rebuild_faiss.py", "--db-path", str(seeded_db), "--index-path", str(out_dir),
        "--model-name", "BAAI/bge-m3", "--status", "pending", "--incremental",
    ])
    assert mod.cli() == 2
    err = capsys.readouterr().err
    assert "--all --incremental" in err and "mark_pending_indexed" in err
    assert "Traceback" not in err
    assert embedder.calls == 0 and _snapshot(out_dir) == before


@pytest.mark.parametrize(("status_filter", "incremental", "expected_ids"), [
    ("indexed", False, {"c-1", "c-2"}),
    ("indexed", True, {"c-1", "c-2"}),
    (None, False, {"c-1", "c-2", "c-pending"}),
    (None, True, {"c-1", "c-2", "c-pending"}),
])
def test_allowed_filters_still_run(
    seeded_db: Path, tmp_path: Path, status_filter: str | None, incremental: bool, expected_ids: set[str],
) -> None:
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())
    rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder(),
            status_filter=status_filter, incremental=incremental)
    assert set(FaissIndex.load(out_dir, verify_checksums=True).course_ids) == expected_ids


def test_default_status_still_runs(seeded_db: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "faiss_idx"
    assert rebuild(db_path=seeded_db, index_path=out_dir, embedder=_DeterministicEmbedder())["embedded"] == 2


@pytest.mark.parametrize("incremental", [False, True])
def test_status_pending_allowed_right_after_fresh_ingest(tmp_path: Path, incremental: bool) -> None:
    """Nothing indexed yet (or only indexed rows without text): pending-only index loses nothing."""
    db_path = tmp_path / "fresh.db"
    init_database(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    repo = CourseRepository(conn)
    repo.insert(Course(course_id="p-1", primary_code="CS 5010", primary_name="PDP"), raw_text="pending body")
    repo.insert(Course(course_id="i-empty", primary_code="CS 5200", primary_name="DB"))  # indexed, no text
    repo.mark_indexed("i-empty")
    conn.commit()
    conn.close()
    out_dir = tmp_path / "faiss_idx"
    rebuild(db_path=db_path, index_path=out_dir, embedder=_DeterministicEmbedder(),
            status_filter="pending", incremental=incremental)
    assert set(FaissIndex.load(out_dir).course_ids) == {"p-1"}

