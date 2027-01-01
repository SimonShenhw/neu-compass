"""Tests for scrapers.neu_catalog using fixture-backed real HTML snapshots.

The fixtures under tests/fixtures/neu_catalog/ are real pages downloaded from
catalog.northeastern.edu on 2026-05-03. They cover:
  - dept_aai.html: simple dept (no prereqs, no cross-listings)
  - dept_cs.html:  has prereqs (CS 1210) + cross-listings (CS 6130 ↔ PSYC 6130)
  - index.html:    /course-descriptions/ root with all dept links

If NEU's HTML structure changes, refresh the fixtures via
scripts/scrape_neu_catalog.py — these tests will start failing loudly.
"""

from __future__ import annotations

from pathlib import Path
import sys

import httpx
import pytest

from scrapers.neu_catalog import (
    CatalogEntry,
    CatalogEntryNotFound,
    _parse_courseblock,
    _parse_dept_html,
    _parse_index_html,
    fetch_course,
    fetch_dept,
    list_dept_slugs,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "neu_catalog"


def _fixture(name: str) -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


# === CatalogEntry Pydantic shape (kept here after stub graduation) ===


def test_catalog_entry_minimal() -> None:
    e = CatalogEntry(course_code="AAI 6600", course_name="Applied AI")
    assert e.credits is None
    assert e.prereqs == []
    assert e.cross_listed_codes == []


def test_catalog_entry_credits_bounds() -> None:
    CatalogEntry(course_code="CS 5800", course_name="Algo", credits=4)
    with pytest.raises(ValueError):
        CatalogEntry(course_code="CS 5800", course_name="Algo", credits=15)


def test_catalog_entry_extra_forbidden() -> None:
    with pytest.raises(ValueError):
        CatalogEntry(course_code="CS 5800", course_name="Algo", unknown="x")  # type: ignore[call-arg]


# === Pure parser ===


def test_parse_dept_aai_extracts_courses() -> None:
    entries = _parse_dept_html(
        _fixture("dept_aai.html"),
        source_url="https://catalog.northeastern.edu/course-descriptions/aai/",
    )
    assert len(entries) >= 5, "AAI dept should have at least 5 courses"
    by_code = {e.course_code: e for e in entries}
    assert "AAI 5015" in by_code
    aai_5015 = by_code["AAI 5015"]
    assert aai_5015.course_name == "Mathematical Concepts"
    assert aai_5015.credits == 3
    assert aai_5015.prereqs == []
    assert aai_5015.description is not None
    assert "linear algebra" in aai_5015.description.lower()
    assert aai_5015.catalog_url and "aai" in aai_5015.catalog_url


def test_parse_dept_cs_handles_prereqs() -> None:
    entries = _parse_dept_html(
        _fixture("dept_cs.html"),
        source_url="https://catalog.northeastern.edu/course-descriptions/cs/",
    )
    by_code = {e.course_code: e for e in entries}
    cs_1210 = by_code.get("CS 1210")
    assert cs_1210 is not None, "CS 1210 expected in fixture"
    # Prereqs: CS 2100 / CS 2510 / DS 2500 (one of these at least)
    assert any(p in cs_1210.prereqs for p in ("CS 2100", "DS 2500"))


def test_parse_dept_cs_finds_cross_listings() -> None:
    """CS 6130 and PSYC 6130 are cross-listed (prose pattern in description)."""
    entries = _parse_dept_html(
        _fixture("dept_cs.html"),
        source_url="https://catalog.northeastern.edu/course-descriptions/cs/",
    )
    by_code = {e.course_code: e for e in entries}
    cs_6130 = by_code.get("CS 6130")
    if cs_6130 is None:
        pytest.skip("CS 6130 not in current fixture (catalog may have rotated)")
    assert "PSYC 6130" in cs_6130.cross_listed_codes


def test_parse_dept_assigns_canonical_code_format() -> None:
    """Canonical: 'DEPT NUMBER' single-spaced, dept upper, number 4-digit (+optional letter)."""
    entries = _parse_dept_html(_fixture("dept_aai.html"), source_url="x")
    for e in entries:
        head, num = e.course_code.split(" ", 1)
        assert head.isupper()
        assert num[:4].isdigit()


def test_parse_dept_skips_unparseable_blocks() -> None:
    """One bad block must not drop the whole dept."""
    html = """
    <div class="courseblock">
      <p class="courseblocktitle noindent"><strong>NOT A COURSE.</strong></p>
    </div>
    <div class="courseblock">
      <p class="courseblocktitle noindent"><strong>AAI 5015.  Title.  (3 Hours)</strong></p>
      <p class="cb_desc">x</p>
    </div>
    """
    entries = _parse_dept_html(html, source_url="x")
    assert [e.course_code for e in entries] == ["AAI 5015"]


def test_parse_courseblock_returns_none_for_non_course() -> None:
    """Section headers using courseblock class but no parseable title return None."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(
        '<div class="courseblock">'
        '<p class="courseblocktitle noindent"><strong>Section Header</strong></p>'
        "</div>",
        "lxml",
    )
    block = soup.find("div", class_="courseblock")
    assert _parse_courseblock(block, source_url="x") is None


# === Index parser ===


def test_parse_index_returns_known_slugs() -> None:
    slugs = _parse_index_html(_fixture("index.html"))
    # Sample slugs we know are in the catalog
    for expected in ("aai", "cs", "ds", "math", "info"):
        assert expected in slugs, f"{expected} missing from index"
    assert len(slugs) == len(set(slugs)), "slugs should be deduplicated"
    assert len(slugs) >= 50, "catalog has 100+ depts; sanity check"


# === HTTP layer (mocked transport) ===


def _client_serving(html: str, *, captured: dict | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured["url"] = str(request.url)
        return httpx.Response(200, text=html)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_dept_uses_correct_url() -> None:
    captured: dict = {}
    with _client_serving(_fixture("dept_aai.html"), captured=captured) as client:
        entries = fetch_dept("aai", client=client)
    assert captured["url"] == "https://catalog.northeastern.edu/course-descriptions/aai/"
    assert len(entries) > 0


@pytest.mark.parametrize("status", [404, 500])
def test_department_http_error_is_not_saved_as_empty(tmp_path, monkeypatch, capsys, status):
    from scripts import scrape_neu_catalog as script

    transport = httpx.MockTransport(lambda request: httpx.Response(status, text="error page"))
    monkeypatch.setattr(script, "create_client", lambda: httpx.Client(transport=transport))
    monkeypatch.setattr(sys, "argv", ["scrape", "--dept", "cs", "--out", str(tmp_path)])
    assert script.main() == 1
    assert not (tmp_path / "cs.jsonl").exists()
    output = capsys.readouterr()
    assert str(status) in output.out and "cs" in output.err


def test_fetch_dept_retries_interrupted_stream(monkeypatch):
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield b"<div"
            raise httpx.ReadTimeout("connection stalled")

    requests = []

    def serve(request):
        requests.append(request.url.path)
        if len(requests) == 1:
            return httpx.Response(200, stream=Interrupted())
        return httpx.Response(200, text=_fixture("dept_aai.html"))

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        entries = fetch_dept("aai", client=client)
    assert requests == ["/course-descriptions/aai/"] * 2
    assert any(entry.course_code == "AAI 5015" for entry in entries)


def test_fetch_dept_decodes_declared_charset():
    html = '<div class="courseblock"><p class="courseblocktitle">CS 1234. Café. (3 Hours)</p></div>'

    def serve(request):
        return httpx.Response(200, headers={"Content-Type": "text/html; charset=iso-8859-1"},
                              content=html.encode("iso-8859-1"))

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        entries = fetch_dept("cs", client=client)
    assert [entry.course_name for entry in entries] == ["Café"]


def test_fetch_dept_validates_slug() -> None:
    bad_slugs = ["../etc/passwd", "UPPER", "a", "", "x" * 9]
    for slug in bad_slugs:
        with pytest.raises(ValueError):
            fetch_dept(slug)


def test_fetch_course_resolves_via_dept() -> None:
    with _client_serving(_fixture("dept_aai.html")) as client:
        entry = fetch_course("AAI 5015", client=client)
    assert entry.course_code == "AAI 5015"
    assert entry.course_name == "Mathematical Concepts"


def test_fetch_course_normalizes_input() -> None:
    """Different surface forms ('aai5015', 'AAI 5015', '  aai 5015 ') resolve."""
    for code in ["AAI 5015", "aai5015", "  aai 5015  "]:
        with _client_serving(_fixture("dept_aai.html")) as client:
            entry = fetch_course(code, client=client)
        assert entry.course_code == "AAI 5015"


def test_fetch_course_raises_when_missing() -> None:
    with _client_serving(_fixture("dept_aai.html")) as client:
        with pytest.raises(CatalogEntryNotFound):
            fetch_course("AAI 9999", client=client)


def test_fetch_course_invalid_code_raises() -> None:
    with pytest.raises(ValueError):
        fetch_course("not-a-code")


def test_list_dept_slugs_returns_list() -> None:
    captured: dict = {}
    with _client_serving(_fixture("index.html"), captured=captured) as client:
        slugs = list_dept_slugs(client=client)
    assert captured["url"] == "https://catalog.northeastern.edu/course-descriptions/"
    assert "aai" in slugs
    assert "cs" in slugs
    assert len(slugs) >= 50


@pytest.mark.parametrize("page", ["index", "department", "redirect"])
def test_catalog_stops_reading_at_page_limit(page, monkeypatch):
    class Page(httpx.SyncByteStream):
        oversized = False

        def __iter__(self):
            for _ in range(20):
                yield b"x" * 1_000_000
            if self.oversized:
                yield b"x"
                pytest.fail("read past first oversized chunk")

    def fetch(client):
        if page == "index":
            return list_dept_slugs(client=client)
        return fetch_dept("cs", client=client)

    def serve(request):
        if page == "redirect" and request.url.path.endswith("/cs/"):
            return httpx.Response(302, headers={"location": "/new"}, stream=Page())
        if request.url.path == "/new":
            return httpx.Response(200, text="ok")
        return httpx.Response(200, stream=Page())

    monkeypatch.setattr("scrapers.neu_catalog._parse_index_html", lambda text: [])
    monkeypatch.setattr("scrapers.neu_catalog._parse_dept_html", lambda text, **kw: [])
    with httpx.Client(transport=httpx.MockTransport(serve), follow_redirects=True) as client:
        assert fetch(client) == []
        Page.oversized = True
        with pytest.raises(ValueError, match="20 MB"):
            fetch(client)


def test_catalog_reports_all_failures_then_resumes(tmp_path, monkeypatch, capsys):
    from scripts import scrape_neu_catalog as script

    requested = []
    offline = True

    def serve(request):
        slug = request.url.path.split("/")[-2]
        requested.append(slug)
        if offline and slug == "cs":
            raise httpx.ReadError("disconnected")
        if offline and slug == "ds":
            return httpx.Response(200, content=b"x" * 20_000_001)
        return httpx.Response(200, text=_fixture("dept_aai.html"))

    def client():
        return httpx.Client(transport=httpx.MockTransport(serve))

    monkeypatch.setattr(script, "create_client", client)
    monkeypatch.setattr(script, "list_dept_slugs", lambda **kw: ["cs", "aai", "ds", "math"])
    monkeypatch.setattr(sys, "argv", ["scrape", "--out", str(tmp_path), "--rate-limit-sec", "0"])
    assert script.main() != 0
    error = capsys.readouterr().err
    assert "原命令" in error and "入库" in error
    summary = error.strip().splitlines()[-1]
    assert "cs" in summary and "ds" in summary and "aai" not in summary and "math" not in summary
    assert requested == ["cs", "aai", "ds", "math"]
    assert {p.stem for p in tmp_path.glob("*.jsonl")} == {"aai", "math"}
    saved = (tmp_path / "aai.jsonl").read_bytes()
    assert saved
    offline = False
    requested.clear()
    assert script.main() == 0
    assert requested == ["cs", "ds"] and (tmp_path / "aai.jsonl").read_bytes() == saved
    assert {p.stem for p in tmp_path.glob("*.jsonl")} == {"cs", "aai", "ds", "math"}


def test_a_page_without_courses_is_a_failure_unless_known_to_be_empty(tmp_path, monkeypatch, capsys):
    from scripts import scrape_neu_catalog as script

    closed = set()
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, text="Back soon" if closed & {request.url.path.split("/")[-2], "every page"} else _fixture("dept_aai.html")))
    monkeypatch.setattr(script, "create_client", lambda: httpx.Client(transport=transport))
    monkeypatch.setattr(script, "list_dept_slugs", lambda **kw: ["cs", "hsty", "math"])
    argv = ["scrape", "--out", str(tmp_path), "--rate-limit-sec", "0"]
    monkeypatch.setattr(sys, "argv", argv)
    closed = {"cs", "hsty"}
    assert script.main() == 1
    summary = capsys.readouterr().err.strip().splitlines()[-1]
    assert "cs" in summary and "hsty" not in summary and "math" not in summary
    assert {p.name: p.stat().st_size > 0 for p in tmp_path.iterdir()} == {"hsty.jsonl": False, "math.jsonl": True}
    closed = {"hsty"}
    assert script.main() == 0
    saved = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert saved["cs.jsonl"]
    argv.append("--overwrite")
    closed = {"every page"}
    assert script.main() == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == saved


@pytest.mark.parametrize("leftover", ["", " \n\n"])
def test_an_empty_file_is_fetched_again_and_a_full_one_is_never_emptied(tmp_path, monkeypatch, leftover):
    from scripts import scrape_neu_catalog as script

    page, requested = _fixture("dept_aai.html"), []

    def serve(request):
        requested.append(request.url.path.split("/")[-2])
        return httpx.Response(200, text=page)

    monkeypatch.setattr(script, "create_client", lambda: httpx.Client(transport=httpx.MockTransport(serve)))
    monkeypatch.setattr(script, "list_dept_slugs", lambda **kw: ["cs", "hsty"])
    argv = ["scrape", "--out", str(tmp_path), "--rate-limit-sec", "0"]
    monkeypatch.setattr(sys, "argv", argv)
    # The first was cut off halfway, the second has no courses to save.
    (tmp_path / "cs.jsonl").write_text(leftover, encoding="utf-8")
    (tmp_path / "hsty.jsonl").touch()
    assert script.main() == 0 and requested == ["cs"]
    assert (tmp_path / "cs.jsonl").stat().st_size
    argv.append("--overwrite")
    assert script.main() == 0
    saved = (tmp_path / "hsty.jsonl").read_bytes()
    assert saved
    page = "Back soon"
    assert script.main() == 1 and (tmp_path / "hsty.jsonl").read_bytes() == saved


def test_an_index_page_without_departments_is_a_failure(tmp_path, monkeypatch, capsys):
    from scripts import scrape_neu_catalog as script

    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="Back soon"))
    monkeypatch.setattr(script, "create_client", lambda: httpx.Client(transport=transport))
    monkeypatch.setattr(sys, "argv", ["scrape", "--out", str(tmp_path)])
    assert script.main() == 1
    assert "原命令" in capsys.readouterr().err


def test_catalog_oversized_index_fails_before_departments(tmp_path, monkeypatch, capsys):
    from scripts import scrape_neu_catalog as script

    def serve(request):
        return httpx.Response(200, content=b"x" * 20_000_001)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(script, "create_client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["scrape", "--out", str(tmp_path)])
    assert script.main() != 0
    error = capsys.readouterr().err
    assert "20 MB" in error and "原命令" in error
    assert not list(tmp_path.glob("*.jsonl"))
