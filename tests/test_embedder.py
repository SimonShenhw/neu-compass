"""Tests for rag.embedder. BGEM3Embedder is NOT instantiated (would download
2.3GB model); we test the lazy-load contract + the L2 normalization helper.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

from rag.embedder import EMBEDDING_DIM, BGEM3Embedder, _l2_normalize


def test_embedding_dim_is_1024() -> None:
    assert EMBEDDING_DIM == 1024


def test_bgem3_embedder_init_does_not_load_model() -> None:
    """Construction must NOT trigger the 2.3GB download."""
    e = BGEM3Embedder()
    assert e._model is None
    assert e.model_name == "BAAI/bge-m3"


def test_bgem3_embedder_init_overrides() -> None:
    e = BGEM3Embedder(model_name="custom/model", device="cpu",
                      use_fp16=False, batch_size=8, max_length=512)
    assert e.device == "cpu"
    assert e.use_fp16 is False
    assert e.batch_size == 8
    assert e.max_length == 512


def test_encode_empty_returns_empty_array() -> None:
    """Edge case: empty input must not trigger model load."""
    e = BGEM3Embedder()
    out = e.encode([])
    assert out.shape == (0, EMBEDDING_DIM)
    assert out.dtype == np.float32
    assert e._model is None  # still not loaded


# === L2 normalization ===

def test_l2_normalize_unit_vectors() -> None:
    v = np.array([[3.0, 4.0, 0.0]])
    out = _l2_normalize(v)
    assert np.allclose(np.linalg.norm(out, axis=1), 1.0)


def test_l2_normalize_preserves_direction() -> None:
    v = np.array([[1.0, 2.0, 3.0]])
    out = _l2_normalize(v)
    expected = v / np.linalg.norm(v)
    assert np.allclose(out, expected)


def test_l2_normalize_zero_vector_stays_zero() -> None:
    """Zero rows should not divide-by-zero. Stay zero."""
    v = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
    out = _l2_normalize(v)
    assert np.allclose(out[0], 0.0)
    assert np.allclose(np.linalg.norm(out[1]), 1.0)


def test_l2_normalize_returns_float32() -> None:
    v = np.array([[1.0, 1.0]], dtype=np.float64)
    out = _l2_normalize(v)
    assert out.dtype == np.float32


def test_l2_normalize_batch() -> None:
    v = np.random.randn(10, EMBEDDING_DIM).astype(np.float32)
    out = _l2_normalize(v)
    norms = np.linalg.norm(out, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


# === compile_mode kwarg (Week 9 Day 2) ===


def test_bgem3_embedder_default_compile_mode_is_none() -> None:
    """Default behavior preserved — no torch.compile unless caller opts in."""
    e = BGEM3Embedder()
    assert e.compile_mode is None


def test_bgem3_embedder_accepts_compile_mode() -> None:
    """compile_mode propagates through __init__ for lifespan to read."""
    e = BGEM3Embedder(compile_mode="default")
    assert e.compile_mode == "default"

    e2 = BGEM3Embedder(compile_mode="reduce-overhead")
    assert e2.compile_mode == "reduce-overhead"


def test_try_compile_inner_backbone_silent_when_structure_unexpected(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """If FlagEmbedding internal structure changes (no `.model.model`),
    the wrap should warn + skip, not crash. Defends against version drift."""
    from rag.embedder import _try_compile_inner_backbone

    class _FakeFlagModel:
        model = None  # missing the inner backbone

    _try_compile_inner_backbone(_FakeFlagModel(), mode="default")
    captured = capsys.readouterr()
    assert "skipping compile" in captured.out


# === Which device (2026-12-27) ===


@pytest.mark.parametrize(("cuda", "mps", "picked"), [(True, True, "cuda"), (True, False, "cuda"), (False, True, "mps"), (False, False, "cpu")])
def test_a_device_is_picked_only_when_none_is_named(monkeypatch, cuda, mps, picked) -> None:
    import torch

    built = []
    flag_embedding = ModuleType("FlagEmbedding")
    flag_embedding.BGEM3FlagModel = lambda _name, **options: built.append(options["devices"]) or object()
    monkeypatch.setitem(sys.modules, "FlagEmbedding", flag_embedding)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: mps)
    BGEM3Embedder()._load()   # as scripts/rebuild_faiss.py builds it
    for named in (None, "", "cpu"):
        BGEM3Embedder(device=named)._load()
    assert built == [[picked], [picked], [picked], ["cpu"]]


BOTH_LIBRARIES = """
import sys, rag, faiss, numpy as np, torch
def with_torch():
    layer = torch.nn.TransformerEncoderLayer(512, 8, batch_first=True).eval()
    with torch.no_grad():
        layer(torch.randn(64, 256, 512))
def with_faiss():
    vectors = np.random.default_rng(0).standard_normal((20000, 1024), dtype="float32")
    index = faiss.IndexFlatIP(1024)
    index.add(vectors)
    index.search(vectors[:200], 5)
steps = [with_torch, with_faiss]
for step in (steps if sys.argv[1] == "torch" else steps[::-1]) * 2:
    step()
print(torch.get_num_threads(), faiss.omp_get_max_threads())
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="only macOS has an OpenMP library in each package")
@pytest.mark.parametrize("first", ["torch", "faiss"])
def test_torch_and_faiss_work_in_one_process_on_macos(first) -> None:
    """Without the two settings in rag/__init__.py this dies, whichever starts first; hence a process of its own, and
    one that does not inherit them from this one.

    中文:没有 rag/__init__.py 里那两行,谁先启动都会崩,所以放在单独的进程里跑,也不让它从这边继承到那两行。
    """
    env = {name: value for name, value in os.environ.items() if name not in ("OMP_NUM_THREADS", "KMP_DUPLICATE_LIB_OK")}
    done = subprocess.run([sys.executable, "-c", BOTH_LIBRARIES, first], cwd=Path(__file__).parent.parent, env=env,
                          capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout.split()) == (0, ["1", "1"]), done.stderr[-500:]
