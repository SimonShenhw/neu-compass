# NEU-Compass

> Breaking the **course-selection black box** for Northeastern graduate students
> via structured retrieval + LLM extraction. Course RAG drives traffic; Co-op
> data is the retention flywheel.

**Status**: Weeks 1-6 engineering complete · **601 tests / 10s on WSL2** · full NEU catalog **6469 courses** ingested + indexed
**Hardware tested on**: RTX 5090 + Ubuntu 24.04 + cu128 + torch 2.10
**中文**: [README.md](README.md)

---

## TL;DR — Empirical baseline

| Metric | Measured |
|---|---:|
| `/search` p50 latency (live FAISS+BM25, 6469 courses) | **40.1 ms** (target <300ms, 8x headroom) |
| `/search` p95 / p99 | 45.4 / 46.3 ms |
| Eval Recall@5 (`hybrid_with_alias` on test_set v0.2) | 0.601 |
| Eval Recall@5 + bge-reranker-v2-m3 | **0.636** (+0.035) |
| Boundary queries hit rate (alias / slang / no-space code) | **6/6 = 1.000** |
| BM25 stopword-filter inversion gap | +0.001 → **+0.016** (16x) |
| WSL home vs H: drive (SQLite write) | **77x faster** (ADR-0014) |
| bge-m3 cold start | ~70 s (absorbed by FastAPI lifespan pre-warm) |
| Test suite | 601 tests / ~10 s |

All numbers reproducible from [docs/PLAN_v2.1.md](docs/PLAN_v2.1.md) §2 +
[docs/rag_smoke_results.md](docs/rag_smoke_results.md) +
[docs/path_decision.md](docs/path_decision.md). Not marketing figures.

---

## Architecture

```
HTTP API (FastAPI)
─────────────────────────────────────────────────────
  POST /search           programs and codes first → vector + BM25 → rerank → gate (below)
  GET  /course/{id}      Course Pydantic dump
  POST /coop             into a private review queue, not published
  GET  /coop             curated seeds, and reviewed posts once two contributors share the same
                         (company, role, term) after review; details unlock as you contribute
  POST /chat             Complete NDJSON answers follow meta → tokens → done.
                         Truncated model answers end at the last token, without error or done.
  POST /auth/callback    Google OAuth code → JWT verify → upsert_login
  GET  /health, /ready

         ↓                                ↑
  (the web front end, web/)    (browser hits via Cloudflare)
  React; api/chatStream.ts reads the NDJSON stream
  login: the API's HttpOnly session cookie

Query path (drawn with the live settings, see docker-compose.yml; where the code's default differs, it is in [ ])
─────────────────────────────────────────────────────
  user query
    │
    ├─→ prepare_scope: does it ask about a program's plan, or limit who offers the course? (no model)
    │     the plan can list them → the plan's courses (matched_via='program')
    │     limits the departments → searches only those, or leaves out the ones it rules out
    │     unclear which          → 409, the student picks
    │
    ├─→ query_normalizer → AliasRepository.resolve (v_course_lookup)
    │     a known code or nickname → that course, if it passes the filters (matched_via='alias')
    │
    └─→ HybridRetriever: 10 candidates [20], or as many as asked for if that is more (ADR-0017)
          ├── vector: bge-m3 → FAISS IndexIDMap
          └── BM25:   rank_bm25, English stopwords out, Chinese cut into character pairs (ADR-0020)
              ↓
            fusion: both scores normalised, 0.7·vector + 0.3·BM25 [RRF, k=60] (ADR-0022)
              ↓
            SQLite rehydrate (status='indexed' only)
              ↓
            bge-reranker-v2-m3 scores the candidates
              ↓
            gate: logistic regression on the reranker, vector and BM25 scores (a fixed term stands in for BM25
              │   when over 30% of the query is Chinese characters), and on whether the query looks like a
              │   course code that doesn't exist (ADR-0018) [best reranker score under 0.05: reject (ADR-0016)]
              ├─→ P ≥ 0.4: sort by 0.4·fusion + 0.6·reranker, as Z-scores (ADR-0015)
              │     → top k (matched_via='hybrid')
              ├─→ 0.05 ≤ P < 0.4 and not a course code: a small model says whether it asks for courses; if so,
              │     add an imagined course description and search again [off: reject] (ADR-0019)
              └─→ otherwise: matched_via='rejected' + reason

  /chat searches the same way; a follow-up can keep the last answer's courses (matched_via='context'). The courses,
  and the plan, requisite rules and class schedule where there are any, go to Gemini 3.8 Flash. A few kinds of
  question get a fixed text and no model call.


Data path (ADR-0013: SQLite is the source of truth)
─────────────────────────────────────────────────────
  scrapers/syllabus.py (PyMuPDF)        ─┐
  scrapers/neu_catalog.py (live)        ─┤  (232 depts, 6446 courses)
  scrapers/rmp.py (live, GraphQL)       ─┤  (NEU school id verified)
  scrapers/reddit.py (PRAW, mock-only)  ─┘
                ↓
        scripts/ingest_neu_catalog.py / enrich_course_via_rmp.py
                ↓
          llm/prompts/: extract_v1_1.py (extraction) / chat_v4.py (answers, prompt 4.13)
                ↓
          Gemini 3.5 Flash-Lite (structured output) / 3.8 Flash (streamed answers)
                ↓
          CourseRepository.upsert() → status='pending'
                ↓
          rag/embedder.py (bge-m3, lazy load) + rag/index.py
                ↓
          mark_pending_indexed.py → status='indexed'
```

---

## Quick start

The commands are the same in Ubuntu under WSL2, on Linux and on macOS (Apple silicon, 14 or later), and each block can be pasted whole. On Windows everything after the first step runs in WSL2. The web front end needs Node 24.

### One-time environment setup

**1. System tools**

- **Windows**: run `wsl --install -d Ubuntu-24.04` in an admin PowerShell. When Ubuntu first opens, set a username and a password (local only: do not reuse one from another account). With an NVIDIA GPU, `nvidia-smi` in Ubuntu should list it.
- **macOS**: run `xcode-select --install` for Apple's command line tools. Git comes with them, and a few small packages are compiled with them during the install.

**2. uv** (in your own user folder, no sudo). Open a new terminal afterwards:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**3. Code and dependencies.** About 6 minutes the first time on Linux, mostly PyTorch and its CUDA libraries; a Mac downloads much less. Name Python 3.12: without it, a machine with no suitable Python gets the newest one from uv, and the locked PyTorch has no package for that.

```bash
git clone https://github.com/SimonShenhw/neu-compass.git
cd neu-compass
uv venv --python 3.12
uv sync --extra dev
```

**4. Tests** (more than 7,000, about 5 minutes in CI). Run them before `.env` exists: the offline evaluation tests refuse to run next to one.

```bash
GEMINI_API_KEY=placeholder uv run pytest tests/
```

**5. A first look at the site**, with no GPU, models or keys. Start a local API on made-up data:

```bash
GEMINI_API_KEY=placeholder uv run python -m tests.support.dev_api
```

Then start the site in a second terminal, from the parent folder of `neu-compass`, and open `http://127.0.0.1:5173/`. More in [web/README.md](web/README.md).

```bash
cd neu-compass/web
npm ci
npm run dev
```

When you have seen enough, stop the API with Ctrl+C: the real one uses port 8000 too. The site can stay up. Go on in the first terminal, at the root of the repository.

**6. Configuration.** Do not commit `.env`.

```bash
cp .env.example .env
```

In `.env`, fill in `GEMINI_API_KEY`; for logging in, also `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` and `SESSION_SECRET`; for the site on this machine to reach this API, take the `#` off the last line, `WEB_ORIGINS`. If the code is on a Windows drive (under `/mnt/`), move `SQLITE_PATH` and `FAISS_INDEX_PATH` to your WSL home, where SQLite writes are 77 times faster ([ADR-0014](docs/adr/0014-h-drive-code-wsl-data.md)). Both settings accept full paths and expand `~` or a leading `~/` to the current user’s home directory. See section 3 of [docs/wsl2_setup.md](docs/wsl2_setup.md) for examples. Otherwise the default `./data` is fine.

### End-to-end: full catalog ingest (Week 6+ canonical path)

The models run on an NVIDIA GPU if there is one, on Apple's GPU on a Mac, and otherwise on the CPU, much more slowly. The first use downloads two models, about 7 GB in all.

Create the database and its tables (first, on a new install; safe to run again), scrape the full NEU catalog (about 25 minutes at one request per second; run it again to pick up where it stopped), and ingest it into SQLite with the cross-list aliases linked:

```bash
uv run python scripts/init_db.py
uv run python scripts/scrape_neu_catalog.py
uv run python scripts/ingest_neu_catalog.py
```

Rebuild FAISS (the whole catalog, loading the model included: about 85 seconds on an RTX 5090, 25 of them inference; 28 on an M5 Ultra's GPU, and over 4 minutes on its CPU alone; an ordinary desktop CPU takes an estimated 20 minutes), flip the status to 'indexed', and load the slang dictionary (39 entries across 7 courses):

```bash
uv run python scripts/rebuild_faiss.py --all
uv run python scripts/mark_pending_indexed.py
uv run python scripts/load_slang_dict.py
```

Check that real queries work, then measure latency (p50 about 40 ms):

```bash
uv run python eval/run_eval.py --mode hybrid_with_alias
uv run python eval/run_eval.py --mode hybrid_with_alias --rerank
uv run python scripts/probe_latency.py
```

### Run the API

At startup it warms up bge-m3 for about 70 seconds, then accepts traffic:

```bash
uv run uvicorn api.main:app --host 0.0.0.0 --port 8000
```

The front end is the React app in `web/`, see [web/README.md](web/README.md) (the Streamlit UI went in R8).

For a public URL (optional), start a Cloudflare Tunnel in a second terminal, see [docs/cloudflare_tunnel.md](docs/cloudflare_tunnel.md):

```bash
cloudflared tunnel run neu-compass
```

---

## Project layout

```
neu-compass/
├── schemas/        Pydantic models (course v1.1, alias, coop, user)
├── db/             SQLite repositories (course, alias, coop, user) + connection helper
├── scrapers/       syllabus + neu_catalog (live) + rmp (live) + reddit (PRAW, mock-tested)
├── llm/            Gemini client (+ stream) + formatter + prompts/{extract_v1, extract_v1_1, chat_v2, chat_v3, chat_v4 (in use)} + alias_detector + review_enrichment
├── rag/            embedder (bge-m3) + FAISS + retriever + hybrid (BM25+RRF + stopwords) + hyde + reranker (bge-reranker-v2-m3)
├── eval/           test_set v0.2 (42 q) + run_eval (4 modes) + Ragas + compare_prompts
├── api/            FastAPI: main + dependencies + models + logging + routes/{health,search,course,coop,chat,auth}
├── web/            the React front end (Vite + TypeScript), on compass since 2026-11-02; see web/README.md
├── scripts/        init_db / seed / load_slang / scrape / ingest / rebuild_faiss / mark_indexed / probe_rmp / probe_latency / enrich_course_via_rmp / validate_test_set
├── data/           slang_dict.json + ground_truth/ (gitignored)
├── docs/           PLAN_v1.3 / v2.0 / v2.1 + ADRs + annotation_guide + pii_redaction + cloudflare_tunnel
└── tests/          601 tests / fixtures/ (real NEU + RMP HTML/JSON snapshots)
```

---

## Key decisions (ADRs)

- **[ADR-0001](docs/adr/0001-sqlite-faiss-vs-milvus.md)** SQLite + FAISS over Milvus
- **[ADR-0013](docs/adr/0013-sqlite-as-source-of-truth.md)** SQLite is the truth source; FAISS is rebuildable
- **[ADR-0014](docs/adr/0014-h-drive-code-wsl-data.md)** Code on H: + runtime data on WSL home (77x measured)

Full list: [docs/adr/](docs/adr/)

---

## Documentation

| Doc | Purpose |
|---|---|
| [docs/PLAN_v2.1.md](docs/PLAN_v2.1.md) | **Current checkpoint** (post-Week-6 + Week 7-8 forward plan) |
| [docs/PLAN_v2.0.md](docs/PLAN_v2.0.md) | Week 5 checkpoint (historical) |
| [docs/PLAN_v1.3.md](docs/PLAN_v1.3.md) | Original 8-week plan |
| [docs/cloudflare_tunnel.md](docs/cloudflare_tunnel.md) | Cloudflare Tunnel deployment runbook |
| [docs/wsl2_setup.md](docs/wsl2_setup.md) | WSL2 + uv + GPU setup, actual paths walked |
| [docs/annotation_guide.md](docs/annotation_guide.md) | Double-blind annotation SOP |
| [docs/pii_redaction.md](docs/pii_redaction.md) | 380-line operational PII redaction guide |
| [docs/rag_smoke_results.md](docs/rag_smoke_results.md) | Three rounds of measured RAG results (Week 4-5) |
| [docs/path_decision.md](docs/path_decision.md) | ADR-0014 evidence (77x) |

---

## Compliance + Security red lines

- **Non-commercial**: no commercialization, no payment, no investor money (PLAN §9)
- **Personal API keys are personal**: never share via chat / Slack / email / screenshot
- **pre-commit detect-secrets in strict mode**: any detected secret fails the commit
- **PII k-anonymity enforced**: `POST /coop` only stores a private submission (201); a person reviews and redacts it, and it is published once at least two different contributors share the same (company, role, coop_term) after that review. Enforced server-side, see [docs/coop-moderation.md](docs/coop-moderation.md)
- **OAuth domain whitelist**: `is_email_allowed` uses split-on-`@` exact match — substring attacks like `attacker@husky.neu.edu.evil.com` are rejected

Details: [docs/pii_redaction.md](docs/pii_redaction.md) + [PLAN v2.1 §3](docs/PLAN_v2.1.md)

---

## License

Not licensed: no license is granted during the MVP, and all rights are
reserved. External PR contributions are paused.
