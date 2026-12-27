"""RAG retrieval pipeline.

Layered architecture (PLAN §1.2):
  1. Query normalization (alias-aware) — query_normalizer.py
  2. SQLite hard filter on metadata (term/credits/delivery_mode) — retriever.py
  3. FAISS vector search restricted to candidate ids — index.py + retriever.py
  4. SQLite rehydration of full Course JSON — retriever.py

Embedder is pluggable: BGEM3Embedder for production, FakeEmbedder for tests.
ADR-0013 invariant: retriever only returns courses with status='indexed'.
"""

import os
import sys

if sys.platform == "darwin":
    # On macOS torch, faiss and scikit-learn each load an OpenMP library of their own, and the process dies as soon as
    # two of them have threads. So one thread each, set before the first of them starts, and no abort when the next one
    # finds another there. The work itself is on Apple's GPU, or in Accelerate, which has threads of its own.
    # 中文:macOS 上 torch、faiss、scikit-learn 各带一份 OpenMP,两份都开线程,进程就崩。所以在它们启动以前都限成
    # 一个线程,后来的见到已有一份也不中止。真正费时的活在苹果显卡上,或者在系统自己的 Accelerate 里。
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

from rag.embedder import BGEM3Embedder, EmbedderProtocol, EMBEDDING_DIM
from rag.index import FaissIndex
from rag.query_normalizer import normalize_query_to_course_ids
from rag.retriever import Retriever, SearchHit

__all__ = [
    "EMBEDDING_DIM",
    "BGEM3Embedder",
    "EmbedderProtocol",
    "FaissIndex",
    "Retriever",
    "SearchHit",
    "normalize_query_to_course_ids",
]
