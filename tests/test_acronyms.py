"""Tests for rag.acronyms (ADR-0020 §3) + HybridRetriever query_expander
wiring + the search_expansion BM25 column."""

from __future__ import annotations

import sqlite3

from db.repository import CourseRepository
from rag.acronyms import expand_query, load_glossary
from rag.hybrid import BM25Corpus, HybridRetriever
from schemas.course import Course

_GLOSSARY = {
    "CRM": ("crisis resource management", "customer relationship management"),
    "NLP": ("natural language processing",),
    "ML": ("machine learning",),
}


# === expand_query ===


def test_expand_appends_all_in_corpus_senses() -> None:
    out = expand_query("CRM 认知偏差 团队决策", glossary=_GLOSSARY)
    assert "crisis resource management" in out
    assert "customer relationship management" in out
    assert out.startswith("CRM 认知偏差 团队决策")  # original query preserved


def test_expand_case_insensitive_for_3plus_letters() -> None:
    out = expand_query("intro to nlp course", glossary=_GLOSSARY)
    assert "natural language processing" in out


def test_expand_two_letter_requires_uppercase() -> None:
    # "ml" prose stays untouched; "ML" expands — mirrors the Layer-2
    # AMBIGUOUS_PREFIXES conservatism for short tokens.
    assert expand_query("how many ml in a liter", glossary=_GLOSSARY) == \
        "how many ml in a liter"
    assert "machine learning" in expand_query("ML electives", glossary=_GLOSSARY)


def test_expand_skips_sense_already_in_query() -> None:
    q = "crisis resource management CRM training"
    out = expand_query(q, glossary=_GLOSSARY)
    assert out.count("crisis resource management") == 1


def test_expand_repeated_acronym_appends_its_meaning_once() -> None:
    """Keep both mentions and append the full name once. 中文：保留两处缩写，全称只补一次。"""
    out = expand_query("NLP vs applied NLP", glossary=_GLOSSARY)
    assert out == "NLP vs applied NLP natural language processing"


def test_expand_acronym_touching_chinese_text() -> None:
    """Students write no spaces around it. 中文：学生打字时，缩写两边一般不加空格。"""
    out = expand_query("有没有NLP的课", glossary=_GLOSSARY)
    assert out == "有没有NLP的课 natural language processing"


def test_expand_leaves_ordinary_words_alone() -> None:
    """The catalog's glossary has a DATA entry; "data" in a question is just the word.
    中文：目录的词表里真有 DATA 这一条，可问句里的 data 只是个普通词。"""
    glossary = {"DATA": ("digital, analytics, technology, and automation",)}
    assert expand_query("intro data mining course", glossary=glossary) == "intro data mining course"


def test_expand_no_glossary_is_identity() -> None:
    assert expand_query("CRM teams", glossary={}) == "CRM teams"


def test_load_glossary_missing_file_returns_empty(tmp_path) -> None:
    load_glossary.cache_clear()
    assert load_glossary(str(tmp_path / "nope.json")) == {}
    load_glossary.cache_clear()


def test_load_glossary_caps_senses(tmp_path) -> None:
    p = tmp_path / "g.json"
    p.write_text('{"abc": ["s1", "s2", "s3", "s4", "s5"]}', encoding="utf-8")
    load_glossary.cache_clear()
    g = load_glossary(str(p))
    assert g["ABC"] == ("s1", "s2", "s3")  # upper-keyed, capped at 3
    load_glossary.cache_clear()


# === HybridRetriever query_expander wiring ===


class _SpyRetriever:
    def __init__(self) -> None:
        self.last_query: str | None = None

    def search(self, query, *, hard_filters=None, k=10):
        self.last_query = query
        return []


def test_hybrid_applies_expander_to_legs() -> None:
    spy = _SpyRetriever()
    hybrid = HybridRetriever(
        vector_retriever=spy,
        bm25_corpus=BM25Corpus({}),
        course_repo=None,  # never reached: both legs come back empty
        query_expander=lambda q: q + " EXPANDED",
    )
    hybrid.search("CRM teams", k=3)
    assert spy.last_query == "CRM teams EXPANDED"


def test_hybrid_without_expander_passes_query_through() -> None:
    spy = _SpyRetriever()
    hybrid = HybridRetriever(
        vector_retriever=spy, bm25_corpus=BM25Corpus({}), course_repo=None,
    )
    hybrid.search("CRM teams", k=3)
    assert spy.last_query == "CRM teams"


# === search_expansion column in BM25Corpus.from_db ===


def test_bm25_from_db_includes_expansion_column(empty_db: sqlite3.Connection) -> None:
    repo = CourseRepository(empty_db)
    repo.insert(
        Course(course_id="c-1", primary_code="CS 5800", primary_name="Algorithms"),
        raw_text="graph algorithms shortest paths",
    )
    repo.mark_indexed("c-1")
    empty_db.execute(
        "UPDATE courses SET search_expansion = ? WHERE course_id = ?",
        ("dynamic programming interview prep 动态规划", "c-1"),
    )
    corpus = BM25Corpus.from_db(empty_db)
    # English expansion term reachable...
    assert [c for c, _ in corpus.search("interview prep", k=3)] == ["c-1"]
    # ...and the zh keywords are reachable via CJK bigrams.
    assert [c for c, _ in corpus.search("动态规划", k=3)] == ["c-1"]
    # The last word of the text and the first of the expansion stay two words.
    # 中文：正文最后一个词和扩展的第一个词不能粘成一个。
    for word in ("paths", "dynamic"):
        assert [c for c, _ in corpus.search(word, k=3)] == ["c-1"]


def test_bm25_from_db_tolerates_missing_expansion_column() -> None:
    """Pre-migration DBs (no search_expansion column) must still build."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE courses (course_id TEXT PRIMARY KEY, raw_text TEXT, "
        "status TEXT)"
    )
    conn.execute(
        "INSERT INTO courses VALUES ('c-1', 'graph algorithms', 'indexed')"
    )
    corpus = BM25Corpus.from_db(conn)
    assert corpus.count == 1
    assert [c for c, _ in corpus.search("graph", k=3)] == ["c-1"]


# === 2026-06 review sweep: glossary value-type validation ===


def test_load_glossary_drops_non_string_senses(tmp_path) -> None:
    """A structurally-valid JSON with non-string senses must be filtered
    out at load — previously it passed load and crashed expand_query's
    sense.lower() on every non-alias request."""
    import json as _json

    from rag.acronyms import load_glossary

    p = tmp_path / "glossary.json"
    p.write_text(_json.dumps({
        "GOOD": ["customer relationship management"],
        "BAD_NESTED": [["a", "b"]],
        "BAD_NUM": [42],
        "MIXED": ["ok sense", 7],
    }), encoding="utf-8")
    load_glossary.cache_clear()
    g = load_glossary(str(p))
    load_glossary.cache_clear()
    assert "GOOD" in g
    assert "BAD_NESTED" not in g
    assert "BAD_NUM" not in g
    assert "MIXED" not in g
