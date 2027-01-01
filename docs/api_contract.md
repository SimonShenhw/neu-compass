# NEU-Compass API contract (v0.1)

> **Audience**: frontend developers (Andy Dong's `compass-frontend`) and
> integration smoke testers. Backend-as-a-Service contract per PLAN v2.2 §3.3.
>
> **Source of truth**: this doc + `GET /openapi.json` on the live server. If
> they disagree, OpenAPI wins (it's generated from code).
>
> **Base URL** (Week 7 deploy — Cloudflare Tunnel split-subdomain):
> - Local dev: `http://localhost:8000`
> - **Public API** (canonical, what frontend hits): `https://api.neu-compass.me`
> - **The web front end** (React, `web/`; since the R7 switch on 2026-11-02, and the Streamlit page it replaced went
>   in R8): `https://compass.neu-compass.me`
>
> Both subdomains are CNAMEs to the same `neu-compass` tunnel (UUID
> `ce52553f-7fc3-…`). FastAPI lives at root path on `api.*`, no `/api`
> prefix needed; the path-prefix design from earlier drafts was dropped
> because cloudflared can't strip prefixes natively. See
> `docs/cloudflare_tunnel.md` §11 for the full deploy walkthrough.
>
> **Tech**: FastAPI + Pydantic v2 (`extra='forbid'` on every input model — typo'd
> fields fail loud with HTTP 422, never silently). Auth in Week 6 is the
> `Authorization: Bearer <session_token>` (ADR-0021) — token issued by `POST /auth/callback`.

---

## Endpoint summary

| Method | Path                  | Purpose                                |
|--------|-----------------------|----------------------------------------|
| GET    | `/health`             | Process liveness                       |
| GET    | `/ready`              | Lifespan readiness (models warmed)     |
| POST   | `/search`             | Course search (alias→hybrid→rerank)    |
| GET    | `/course/{course_id}` | Full Course detail                     |
| GET    | `/course/{course_id}/requisites` | Year-scoped requisite clauses |
| GET    | `/resolve/course`     | Deep-link course reference → IDs       |
| GET    | `/programs`           | Seeded programs                        |
| GET    | `/programs/{program_id}` | Curriculum by recommended semester  |
| GET    | `/programs/{program_id}/plans` | Requirement documents by version |
| GET    | `/programs/{program_id}/plans/{plan_id}/policies` | Policy evidence for one plan |
| POST   | `/programs/{program_id}/plans/{plan_id}/draft` | Check a session course draft (R4b) |
| POST   | `/coop`               | Submit Co-op to the private review queue |
| GET    | `/coop`               | List Co-op visible to user             |
| POST   | `/chat`               | Streamed grounded chat (NDJSON)        |
| POST   | `/feedback`           | One vote on a saved answer (opt-in)    |
| POST   | `/auth/callback`      | OAuth code exchange                    |
| GET    | `/auth/me`            | Identity behind the token or cookie    |
| POST   | `/auth/delete-account`| Delete own account + Co-op (batch T)   |
| POST   | `/auth/logout`        | Expire the session cookie (R2a)        |
| GET    | `/auth/login-url`     | Google login address for a state (R2a) |
| GET    | `/privacy`            | The privacy page's words (R2a)         |
| GET    | `/config`             | Public settings for the front end (R2a)|

The routes without a section below are described in their OpenAPI docstrings (`/docs`).

Auth model: anonymous for `/health`, `/ready`, `/search`, `/course/{id}` (and its requisites), `/resolve/course`,
`/programs…` (the draft check included), `/chat`, `/feedback` (a vote carries its own receipt), `/privacy`, `/config`,
`/auth/login-url`, and
`GET /coop` (degraded view). `GET /auth/me`, `POST /coop` and `POST /auth/delete-account` need
`Authorization: Bearer <session_token>`, or, without a non-empty `Authorization` header, the API's session cookie
(R2a; see "Session cookie, CSRF and CORS" under Conventions); without either they answer 401.
`POST /auth/callback` issues identity: its token mode takes no header, while its cookie mode, like
`POST /auth/logout`, needs one `Origin` in `WEB_ORIGINS` and `X-NEU-Compass: 1`.

---

## GET /health

Process liveness; no state inspection.

```bash
curl -s https://api.<zone>/health
```

```json
{ "status": "ok" }
```

Always 200 if the process is up. Use for docker / systemd / Cloudflare basic
healthcheck. Use `/ready` to gate user traffic.

---

## GET /ready

Returns once the lifespan startup hook finished: FAISS loaded, BM25 corpus
built, **and both models warmed** (bge-m3 ~70s, bge-reranker-v2-m3 ~30s).

```bash
curl -s https://api.<zone>/ready
```

```json
{
  "status": "ready",
  "courses_indexed": 6469,
  "bm25_corpus": 6469
}
```

While warming (typical 70-100s after process start), HTTP **503**:

```json
{
  "status": "warming",
  "courses_indexed": 0,
  "bm25_corpus": 0
}
```

Orchestrators / Cloudflare LB should wait for `status='ready'` before sending
real traffic. The first user request after a cold start otherwise hangs ~70s.

---

## Request admission for search and chat

Both public POST routes use the same quotas. With identity tiers enabled, a verified session selects the account.
A non-empty Authorization header takes precedence over the cookie. Missing, invalid or expired credentials and
verification failures use the shared guest allowance without a 401. No user lookup is needed. Forwarding, user ID
and evaluation headers have no effect on admission. The existing body size and CSRF checks still run first.

The guard checks the guest or account tier before the site tier. A refusal spends no tokens or slots.
Within a tier the in-flight limit takes precedence. The JSON body carries `detail`, `error_type` and `status_code`.

| HTTP | Guest tier | Account or site tier | Retry-After |
|---|---|---|---|
| 429 | `guest_rate_limited` | `rate_limited` | Seconds until refill, rounded up |
| 503 | `guest_busy` | `service_busy` | 1 second |

Guests must leave at least the site capacity minus the guest capacity (minimum zero) in the site bucket.
Insufficient reserve gives 429 `guest_rate_limited`. The guest wait is the longer of the time to one guest token
and the time to one site token above the reserve. Without a guest policy there is no reserve.
A failed guard clock gives 503 `service_unavailable`.

The guard deadline starts at admission. Before response start it gives **504** `request_timeout`.
After response start it stops output without a final event. A chat stream ending without `done` or `error`
is incomplete even when HTTP ends cleanly. Timed-out work may still be running.
See [request admission](request-admission.md) for settings and limits.

## POST /search

The server resolves the question's scope before looking up courses. Ordinary course searches
try aliases, then hybrid retrieval and reranking. Both endpoints use the same confirmation contract.

### Request

```bash
curl -s -X POST https://api.<zone>/search \
  -H "Content-Type: application/json" \
  -d '{
    "query": "graph algorithms BFS shortest paths",
    "k": 5,
    "term": "Spring 2026",
    "credits": 4,
    "delivery_mode": "in_person",
    "professor": null
  }'
```

| Field          | Type             | Required | Notes                                      |
|----------------|------------------|----------|--------------------------------------------|
| `query`        | string           | yes      | 1–500 chars                                |
| `k`            | int              | no       | 1–50, default 10                           |
| `term`         | string \| null   | no       | ≤64 chars, e.g. `"Spring 2026"`             |
| `credits`      | int \| null      | no       | 0–12                                       |
| `delivery_mode`| string \| null   | no       | ≤32 chars, one of `in_person` / `online` / `hybrid` / `async` |
| `professor`    | string \| null   | no       | ≤128 chars, substring filter              |
| `program_id` | string or null | no | Current page selection, 1–64 characters |
| `plan` | PlanSelection or null | no | Requires the matching `program_id` |
| `scope_choices` | ScopeChoice[] | no | Ordered clicks for this question, default `[]`, at most 64 |

`delivery_mode` validation: any other string returns 422 (e.g. `"telepathy"`).
Filters combine with AND; nulls are dropped.

### Question scope shared by search and chat

Explicit departments restrict courses. Multiple providers form a union, exclusions remove providers,
and metadata filters still apply before top-k. A course code, background or uncertain restriction alone
does not narrow the pool. Asking for DS courses while CS is selected leaves the page set to CS.
Asking about DS requirements can instead require a choice between projects.

Both endpoints use the same `ScopeConflict` response for **409** before evidence retrieval or
streaming. Version comparison can resolve course identifiers first. A confirmation has
`result="needs_confirmation"`, `lang` (`zh` or `en`) and two or three ordered buttons.
A client can still display `detail` if it cannot render buttons.

```json
{
  "status_code": 409,
  "error_type": "conflict",
  "reason": "program_ambiguous",
  "detail": "请确认本问的范围。",
  "result": "needs_confirmation",
  "lang": "zh",
  "candidates": [
    {"id": "program:AAI", "type": "program", "label": "应用人工智能（AAI）"},
    {"id": "other_program", "type": "other", "label": "其他项目"}
  ]
}
```

- `program_conflict` means the question requires a different program identity. `program_ambiguous`
  covers an unresolved program, provider, pathway or rule document. Each button has an opaque
  `id`, a plain-text `label`, and `type` equal to `program`, `department`, `plan` or `other`.
  Only an exact version button includes `plan`. Its ID binds the document ID and revision.
  Its label names the direction in the language of `lang`, while `plan.concentration` keeps the
  stored code. A code without a registered name is shown as it is.
  Other buttons omit the field even though the generated schema also accepts null.
- Retry the original body, appending only `{"id":"other_program"}`, for example, to `scope_choices`.
  An “other” click requests the next page. Append the next choice on each retry. A page never has
  more than three buttons. The exception is `other_search` (“Not a plan question, search courses”),
  which may close any page and is offered at most once per question: it answers as a plain course
  search, exactly as if no plan had been asked about, with the page's own program and plan.
  For an exact version, copy **both** `id` and `plan` unchanged. Omit `label` and `type`.
  Keep the original query, page selection, filters, history and context. Start a fresh list for a new
  question. A click applies to this question only and never changes the page selection.
- `PlanSelection` contains `program_id`, `plan_id`, `campus`, `catalog_year`, `pathway`,
  nullable `concentration` and `plan_content_sha256`. A matching page plan takes precedence.
  Otherwise the server checks each document's identity, scope, revision and review. A single
  verified version suffices. Different applicable rules trigger a choice. Equivalent answers use
  one checked document for evidence. For a single course, the server compares coverage and
  course positions, falling back to the full rule tree when any positions were truncated.
  A single course in a credit follow-up can come from the previous results. Approved aliases
  resolve to primary codes. For broader questions, including requests for remaining requirements
  that mention a completed course, the server compares coverage and the full tree. A schedule cannot be inferred
  from a rule tree, so multiple versions without verified schedules require no edition choice.
- An updated revision on the current candidate page triggers a fresh confirmation. When the
  same plan ID returns with a new digest, replace the stale final click with the new selection
  and keep the earlier clicks. A matching change to both the ID suffix and the digest can look
  like an old revision and trigger the same **409**. Neither case accepts the changed document.
  Unoffered, out-of-order or mismatched choices return **422**. Restart without clicks.
  An unknown page program returns **404**. An inconsistent program/plan pair returns **422**.
- An invalid **page** plan still returns only `status_code`, `error_type`, `detail` and `reason`
  on **409**. The five reasons are `plan_missing`, `plan_stale`, `plan_draft`, `plan_unusable`
  and `plan_unavailable`. No buttons are included. A confirmation creates no query row,
  generation charge or feedback receipt.

Both routes document **404** and **422** as `ErrorResponse`. The body contains three fields.
An unknown `program_id` supplied by the page returns `{"status_code":404,"error_type":"not_found","detail":"Selected program_id not found"}`.
A rejected click can return `{"status_code":422,"error_type":"invalid_input","detail":"Invalid or expired scope choice. Retry the original question."}`.
Other validation failures use the same **422** shape with a descriptive string in `detail`.

### Scope fields on successful responses

Search JSON and chat `meta` omit unused extensions. In particular, the schema permits null
for `scope`, `plan_context`, `scope.program_id` and `scope.missing_plan_for`, but the server
omits these fields when unused. Empty scope lists and empty notices are omitted too. Search
always sends `rejection_reason` even though the schema allows omission. Its value is null
unless results were rejected. Chat sends that field only on rejection. `model_daily_limit` and
`rescue_failed` there mean that the question did not get its second look, because no model call was
left today or because the look failed: no verdict on the question, and an evaluation run stops on them.
Both the search response and each hit use `matched_via="program"` for plan or legacy
curriculum hits and `"department"` for a nonempty reference list. Chat uses the same tags in meta.

| Optional field | Meaning |
|---|---|
| `scope` | An `action` of `filter`, `plan` or `no_plan`. Optional `include` and `exclude` are department lists. `program_id` identifies the effective program. `course_focus` restricts providers inside a plan. `missing_plan_for` names the unsupported subject. `omitted` counts eligible rows beyond k. `legacy_seed: true` marks unverified suggestions. |
| `plan_context` | One verified document's scope, revision, coverage, review, source and course positions. `placements` and `placements_omitted` are keyed by returned course ID, up to 20 in chat or 50 in search. A position does not establish individual eligibility. On a course search whose sentence names another pathway of a site program (INFO Bridge, CS Align, AAI Connect), it may be that pathway's only verified plan rather than the request's `plan`. |
| `notices` | Nonempty list of stable codes described below. |

Rule lookups take indexed courses explicitly named in the tree, in rule order, respecting each
group's exclusions and the request's filters. A DS plan can return CS courses. Optional branches
and selection pools retain their meaning in the positions. The server never enumerates an open pool.
A specific credit question keeps the requested course even when its subject differs from the program.
When the student asks how many credits a course carries, no plan comparison is needed.
Explicit provider restrictions, including exclusions, also apply to plan and context hits before
truncation. A missing course yields no substitute. `program_schedule_unverified` accompanies topic retrieval
when version records exist without a verified schedule, including damaged or draft records.

`program_not_recorded` in search results or chat meta means a plan question names an unlisted
program. It can accompany `program_schedule_unverified` or appear without a `scope` field.
The original scope, course selection and ranking still apply. Confirmations and fixed
missing-plan answers take precedence.

中文：方案问题提到未收录项目时，搜索结果与聊天 meta 的 `notices` 增加 `program_not_recorded`。
可与学期提示并存，也可出现在没有 `scope` 的普通搜索中。范围、选课、排序照旧，409 和已有固定回答优先。

`no_plan_only` carries no courses. Chat explains the gap and invites the student to ask for
suggestions with the department included, e.g. “EECE 必修课，给点参考”. With consent, `no_plan_reference` lists only matching indexed courses of that
department, or an explicit empty result. Graduate courses (numbered 5000 and above) come before the
rest, each group in code order, and `k` cuts the list after that. Chat sends the absence sentence first,
then the reference list or empty message. `program_unavailable` indicates a program or verified rule
document could not be obtained. These fixed answers use the normal meta/token/done order and
feedback consent rules, without generation, expansion or model budget use.

### Response shapes

**Alias hit** (`matched_via='alias'`):

```json
{
  "query": "CS 5800",
  "k": 5,
  "matched_via": "alias",
  "results": [
    {
      "course_id": "neu-cs-5800",
      "primary_code": "CS 5800",
      "primary_name": "Algorithms",
      "score": 1.0,
      "matched_via": "alias"
    }
  ],
  "latency_ms": 3.21,
  "rejection_reason": null
}
```

**Hybrid hit** (`matched_via='hybrid'`):

```json
{
  "query": "graph algorithms BFS shortest paths",
  "k": 5,
  "matched_via": "hybrid",
  "results": [
    {
      "course_id": "neu-cs-5800",
      "primary_code": "CS 5800",
      "primary_name": "Algorithms",
      "score": 1.42,
      "matched_via": "hybrid"
    }
  ],
  "latency_ms": 47.8,
  "rejection_reason": null
}
```

> Note: `score` here is the **blended Z-score** (typically -2 to +2, centered
> on 0). It's a relative ranking signal, NOT a [0,1] confidence. The alias
> path returns 1.0 as a sentinel.

**Rejected** (`matched_via='rejected'`):

```json
{
  "query": "ancient roman empire",
  "k": 5,
  "matched_via": "rejected",
  "results": [],
  "latency_ms": 49.6,
  "rejection_reason": "max_reranker_sigmoid 0.012 < threshold 0.05"
}
```

With `REJECTION_MODE=threshold` (the code default) it is triggered when
`max(raw bge-reranker sigmoid) < 0.05`; production (`docker-compose.yml`) runs the calibrated gate
(ADR-0018, `rag/rejection.py`), whose reason starts with `calibrated_gate p_answerable=`. Frontend should render
a "no good match — try rewording" affordance, not the empty-list state.

**Empty** (`matched_via='empty'`):

```json
{
  "query": "neural network",
  "k": 5,
  "matched_via": "empty",
  "results": [],
  "latency_ms": 2.4,
  "rejection_reason": null
}
```

No eligible result remained. The response can also carry an explanatory notice.

### Error responses

- **422** on validation failure (empty query, k out of range, unknown
  `delivery_mode`, extra fields like `kk` instead of `k`).
- **404**, **409** and **422** follow the shared question scope rules above.

---

## GET /course/{course_id}

Course detail includes soft fields with their `evidence_snippets` when present.
`instructor_contact` is either `null` or an object containing only `name`.

```bash
curl -s https://api.<zone>/course/neu-cs-5800
```

See `CourseDetailOut` in `api/models.py` for the response schema.

```json
{
  "course_id": "neu-cs-5800",
  "primary_code": "CS 5800",
  "primary_name": "Algorithms",
  "term": "Spring 2026",
  "credits": 4,
  "delivery_mode": "in_person",
  "professor": ["..."],
  "workload_hours_per_week": 12,
  "difficulty_score": null,
  "skill_tags": [],
  "career_relevance": [],
  "controversial_signals": [],
  "evidence_snippets": [
    {
      "field": "workload_hours_per_week",
      "value": 12,
      "source_id": "rmp_review_98765",
      "quote": "Expect 12-15 hours weekly...",
      "confidence": 0.8
    }
  ],
  "schema_version": "1.1"
}
```

Soft fields are empty `[]` / `null` for synthetic seed courses. Co-op data is
NOT mixed in here — call `GET /coop` separately (it takes no `course_id` parameter) and filter on
`related_courses`: course codes as contributors typed them (`CS 5800`), or course IDs in curated
records, so match both.

### Error responses

- **404** when `course_id` isn't in the `courses` table.

---

## POST /coop

Store a Co-op experience in a private review queue. Nothing is published here: a
curator reviews and redacts it, and it becomes public once at least two different
contributors share the same (company, role, coop_term) after that review. See
[coop-moderation.md](coop-moderation.md).

### Request

```bash
curl -s -X POST https://api.<zone>/coop \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <session_token>" \
  -d '{
    "company": "Two Sigma",
    "role": "Quant Research Intern",
    "coop_term": "Summer 2025",
    "industry": "quant_fintech",
    "duration_months": 4,
    "related_courses": ["neu-cs-5800", "neu-aai-6600"],
    "interview_summary": "3 rounds: phone screen, ...",
    "technical_questions": "LeetCode medium DP, ...",
    "salary_range_usd": "$8k-12k/month"
  }'
```

| Field                | Type     | Required | Notes                              |
|----------------------|----------|----------|------------------------------------|
| `company`            | string   | yes      | 1–200 chars, trimmed               |
| `role`               | string   | yes      | 1–200 chars, trimmed               |
| `coop_term`          | string   | no       | ≤40 chars, trimmed ("Spring 2025") |
| `industry`           | enum     | no       | `quant_fintech` / `big_tech` / etc |
| `duration_months`    | int      | no       | 1–8                                |
| `related_courses`    | list[str]| no       | ≤20 course codes or IDs (≤32 chars, trimmed); the web form asks for codes |
| `interview_summary`  | string   | no       | ≤10000 chars                       |
| `technical_questions`| string   | no       | ≤10000 chars                       |
| `salary_range_usd`   | string   | no       | free-form ("$8k/mo")               |

`Authorization: Bearer <session_token>` is required (ADR-0021; minted by `POST /auth/callback`), or,
without that header, the API's session cookie (R2a).

### Server-side derivations (NOT client-controllable)

- `visibility_level`:
  - `2` if `salary_range_usd` present
  - `1` if `interview_summary` or `technical_questions` present
  - `0` otherwise
- `coop_id`: server-generated UUID (`coop-<12 hex>`)
- `contributor_user_id`: resolved server-side from the verified session token
- `is_seed_data`: always `false` for client uploads (true only for the
  curated Co-op Seed Data, see PLAN §6.5)

### Success (HTTP 201)

```json
{
  "coop_id": "coop-a1b2c3d4e5f6",
  "accepted": true,
  "visibility_level": 2,
  "status": "pending",
  "duplicate": false,
  "contribution_credited": false,
  "contribution_count": 0
}
```

- `accepted` means stored, not public. `status` is `pending`, `approved`, `rejected` or `published`.
- One submission per user for the same (company, role, coop_term) as sent; capitals and extra spaces
  make no difference ("Two  SIGMA" is "Two Sigma", "TwoSigma" is not). Sending it again returns the
  stored one with `duplicate: true` and leaves it as it is.
- A contribution is credited when the submission is published, not when it is sent, and once per
  user for each (company, role, coop_term) as reviewed.

### Error responses

- **401** before JSON parsing or field validation if the session is missing, invalid or expired. This also applies
  to malformed JSON. A bad explicit credential retains its own 401 detail. A valid session reaches normal 422
  validation. The upload also returns 401 if the account no longer exists. Size and CSRF checks still precede it.
- **403** when a request that relies on the session cookie lacks an allowed origin or `X-NEU-Compass: 1` (see
  *Session cookie, CSRF and CORS*).
- **422** when validation fails (extra fields, invalid `industry`, `duration_months` out of range, etc.).
  A (company, role, coop_term) that nobody else has reported is no error.
- **429** when this user already has 10 submissions waiting for review. Nothing is stored; sending one of the ten again
  still returns it with `duplicate: true`.
- **503** when the database has no review tables yet (`scripts/migrate_coop_submissions.py`).

---

## GET /coop

List public Co-op records: the curated seeds, and published submissions as long as at
least two different users are behind them. The same rows for everyone; the detail fields
unlock with the caller's contributions (give-to-get, PLAN §6.4).

```bash
# Anonymous: the detail fields are null
curl -s https://api.<zone>/coop

# Signed in: fields unlock with contribution_count
curl -s https://api.<zone>/coop \
  -H "Authorization: Bearer <session_token>"
```

Response is a list of `CoopOut`:

```json
[
  {
    "coop_id": "coop-a1b2c3d4e5f6",
    "company": "Two Sigma",
    "role": "Quant Research Intern",
    "industry": "quant_fintech",
    "coop_term": "Summer 2025",
    "duration_months": 4,
    "related_courses": ["neu-cs-5800", "neu-aai-6600"],
    "interview_summary": "...",
    "technical_questions": "...",
    "salary_range_usd": "$8k-12k/month",
    "visibility_level": 2
  }
]
```

`interview_summary` and `technical_questions` are null below one contribution,
`salary_range_usd` below two. `contributor_user_id` and `redaction_audit` are
server-internal and never returned.

---

## POST /chat

Streamed grounded course advisor. Returns `application/x-ndjson`.

### Request

```bash
curl -N -X POST https://api.<zone>/chat \
  -H "Content-Type: application/json" \
  -d '{
    "query": "what is a good first ML class for someone with Python but no calculus",
    "k": 5,
    "term": "Spring 2026"
  }'
```

Chat uses the [shared scope fields and retry rules](#question-scope-shared-by-search-and-chat)
including `program_id`, `plan` and `scope_choices`. Chat defaults to k=5, with a maximum of 20.
The same filter limits apply as for search. Chat also accepts `history` (up to 12 turns of 1–4000 characters each),
`context_course_ids` (up to 10 IDs of at most 200 characters each) and `allow_feedback_capture`.
Overlong strings and unpaired surrogates return 422 (`invalid_input`) on both routes.
The v4 prompt omits C0 controls other than tabs and line feeds from the query and history.

### Wire format

One JSON object per line. Order of object types:

1. **First line — meta**:
   ```json
   {"type": "meta", "matched_via": "hybrid", "retrieval_ms": 47.8, "prompt_version":"4.13", "results": [{"course_id":"neu-ds-5220","primary_code":"DS 5220","primary_name":"Supervised ML","score":0.62,"answer_evidence":{"catalog":null,"field_evidence":[],"source_review_ids":[],"missing_fields":["professor"],"warnings":["catalog_source_unavailable"],"requisites":{"storage":"available","editions":[],"editions_omitted":0,"unusable_records":0}}}]}
   ```
   Render evidence bubbles before tokens land. The server sends `prompt_version` even on
   fixed responses and includes `answer_evidence` on every returned course.

2. **Zero or more — token**:
   ```json
   {"type": "token", "text": "DS 5220 "}
   {"type": "token", "text": "Supervised "}
   ```
   Concatenate `text` fields in order to reconstruct the assistant's reply.
   With `program_not_recorded`, the first token is a server paragraph ending in `\n\n`.
   It names the program used for this answer or warns that search results cannot establish
   the requested requirements. Keep it in history and saved answers. A daily limit keeps
   the meta notice but emits no tokens.

   中文：新码对应的第一段由服务端发出，末尾空一行，计入保存的正文和后续历史。额度用完只保留提示码。

3. **Optional — error** (stream failure):
   ```json
   {"type": "error", "error_type": "upstream_error", "detail": "模型服务暂时出错，这条回答没有完成。请稍后再问一次。"}
   ```
   `error_type` is one of:
   - `upstream_error`: the Gemini call or stream failed;
   - `no_answer`: Gemini returned no text or only blanks (a safety block or an empty
     completion), so asking the same way again rarely helps;
   - `internal_error`: anything else;
   - `daily_limit` follows meta instead of answer tokens. Courses already found are still listed; a question whose
     rescue was skipped may have none. A HyDE rescue on
     either route and the chat answer use the same caller's UTC-day allowance, even with request admission off.
     Without a place the rescue keeps the initial rejection. No answer model call is made when refused.
     The site limit takes precedence. The three `detail` values are
     - Site — 今天的回答次数已经用完，这次没有生成回答；检索到的课程照常列出。次数在 UTC 零点恢复，也就是波士顿时间晚上 8 点（冬令时晚上 7 点）。
     - Guest — 今天免登录的回答次数用完了，检索到的课程照常列出。登录的人每人另有名额；要是页面上还显示着你的名字，先刷新网页再登录。
     - Account — 你今天的名额用完了（每人每天 30 次，有的问题要用两次），检索到的课程照常列出。波士顿时间晚上 7 点恢复（夏令时晚上 8 点）。
       The number comes from `MODEL_DAILY_USER_LIMIT`.

   `detail` is server-defined text that the UI appends to the partial
   answer; it never carries the exception message, which can hold upstream URLs
   or request/response bodies. The server log line (`chat.stream_failed` /
   `chat.stream_unhandled`) carries the same `request_id` as the response's
   `x-request-id` header. Failure details are limited to the following fields.
   - Exception types, Gemini error kind and finish reason when available
   - Upstream HTTP status and status name (e.g. `RESOURCE_EXHAUSTED`)
   - Number of model tokens sent (the server paragraph also leaves first-token timing unchanged)
   - Location of an unexpected error (file:line function)

4. **Last when present — done**:
   ```json
   {"type": "done"}
   ```
   The server sends `done` after a complete answer or after an `error` event. Only a complete,
   non-empty answer can carry a `feedback` receipt for `POST /feedback` in `done`. The receipt
   contains `answer_id`, `answer_sha256` and `feedback_token` and requires feedback to be enabled,
   permission to save (`allow_feedback_capture`) and successful storage. It never appears in `meta`.

   If the model produces text but leaves the answer incomplete (for example, `MAX_TOKENS`),
   the stream ends after the last `token` **without `error` or `done`**. The server skips answer
   storage and issues no receipt. On EOF without either event, keep the partial text and warn
   the reader. The web client labels this `incomplete_stream` locally. The same value appears
   in `chat.timing.error_type` for model truncation and is never sent as a wire error.

Hybrid chat and search share reranking, rejection and retry filters. Chat meta can also
include [scope, notices and plan context](#scope-fields-on-successful-responses).

### Error responses

Plain JSON, NOT NDJSON — the stream never starts:

- **413** when the request body exceeds 1 MiB, before the request guard takes a place or spends a token.
- **422** on invalid request body.
- **404** for an unknown `program_id`.
- **409** follows the [shared confirmation and page plan contracts](#question-scope-shared-by-search-and-chat).
- **503** during warmup. The [request guard](#request-admission-for-search-and-chat) can return **429**, **503**
  or **504** before response start.

---

## POST /auth/callback

Exchanges an OAuth `code` (returned by Google's redirect) for a verified
identity and persists the user row. The code must contain 1–2,048 characters. Up to four Google exchanges run
at once. Waiting for a place is asynchronous and lasts at most five seconds.

### Request

```bash
curl -s -X POST https://api.<zone>/auth/callback \
  -H "Content-Type: application/json" \
  -d '{
    "code": "4/0AfJohXm...",
    "redirect_uri": "https://compass.<zone>/"
  }'
```

`redirect_uri` is optional; defaults to the value configured in
`config/settings.py` `google_oauth_redirect_uri`. It is the address Google sent
the browser back to, which Google checks again in the exchange. In the cookie
mode (R2b) it may only be the front end's own address: the request's `Origin`
(one in `WEB_ORIGINS`) followed by `/`, so a code Google sent to one front end
is redeemed only by that one. Anything else gets **422**
`redirect_uri must be the web front end's own address.` before the code is
exchanged. The token mode does not check it.

`session` (R2a) is optional: `"token"` (the default) returns the signed token
in the body as `session_token`, as before; `"cookie"` sets it instead as the
cookie `__Host-nc_api_session` (HttpOnly, Secure, Path=/, SameSite=Lax, no
Domain, Max-Age = `SESSION_MAX_AGE_SECONDS`) and returns `session_token: null`.
The web front end uses the cookie mode; scripts keep the token (as the Streamlit page did until R8).
Without `SESSION_SECRET` there is no token in either mode. The cookie mode must
come from an allowed web origin with `X-NEU-Compass: 1` (one `Origin` in
`WEB_ORIGINS`), with or without an existing cookie; otherwise it gets the fixed
CSRF **403** below before the code is exchanged, so a page elsewhere cannot log
the browser into an account of its choosing.

### Success (HTTP 200)

```json
{
  "user_id": "u-google-1234567890",
  "email": "alice@husky.neu.edu",
  "display_name": "Alice Husky",
  "contribution_count": 0,
  "session_token": "<signed token, or null in the cookie mode>"
}
```

### Error responses

- **401** when:
  - code exchange fails at Google
  - the returned JWT signature/claims fail validation
  - the email domain isn't whitelisted (PLAN §3.5: split-on-`@` exact match
    for `husky.neu.edu` / `northeastern.edu`; `attacker@husky.neu.edu.evil.com`
    is rejected)

  The body (R2b) is `{"detail": "<fixed text>", "error_type": "unauthorized",
  "status_code": 401, "reason": "<reason>"}`, where `reason` is one of the eight
  stable reasons under *Safe error exits* below, so the web front end can say a
  wrong domain (`domain_not_allowed`) and an unverified email
  (`email_unverified`) apart without reading `detail`. An `OAuthError` raised
  anywhere else gets the same body from the global handler.
- **403**: the cookie mode, not from an allowed web origin with
  `X-NEU-Compass: 1` (the fixed CSRF body under *Session cookie, CSRF and CORS*).
- **503** `service_busy` with `Retry-After: 1` if no exchange slot becomes available in five seconds.
  No call to Google was made.
- **422**: a malformed body, an out-of-range code length, or the cookie mode's `redirect_uri` is not the
  request's own `Origin` followed by `/`.

---

## POST /auth/delete-account

Batch T (10-21, policy P4): a logged-in student deletes their own account and Co-op contributions from the
数据与隐私 page. Needs `Authorization: Bearer <session_token>` (or the API's session cookie, R2a) and exactly
`{"confirm": "delete"}`.

In one transaction (`db/account_deletion.py`), in this order:
1. the Co-op experiences this account published, and every unlock of them;
2. a group (company, role, term) this account helped publish that is left with only one contributor is withdrawn:
   the others' items go back to `approved` and leave the public list (with their unlocks) until another approval in
   the group publishes them again. Credits already given are kept, and none is given twice. The user chose this
   on 10-21 so that the last item cannot point at its author (k=2);
3. the `users` row, which cascades to its unlocks, planned courses, Co-op submissions (any review state) and
   contribution credits.

`query_log` and saved answers never record an account (a real user's `user_id` is NULL) and are not touched.
After deletion the same token gets 401 from `GET /auth/me` and from this route. With normal daily rotation,
backups keep a copy for up to 14 days. The optional second disk mirrors the same 14 snapshots.

### Success (HTTP 200)

```json
{"deleted": true, "published_experiences": 1, "unlocks_of_those": 0, "own_unlocks": 2,
 "submissions": 3, "credits": 1, "planned_courses": 0, "withdrawn_from_groups": 1}
```

Counts only; the log line `account.deleted` carries the same counts and no identity.

### Error responses

- **401**: missing, invalid or expired token, or the account no longer exists.
- **422**: the body is not exactly `{"confirm": "delete"}`.

With the session cookie (R2a), a successful deletion also expires the cookie, and so does the 401 for a cookie that no
longer works (bad, expired, or its account already gone).

---

## POST /auth/logout

R2a. Expires the session cookie and answers **204** with no body, also when there is none. Bearer tokens are not
revoked: they expire on their own, and a client logs out by dropping its copy. It must come from an allowed web
origin with `X-NEU-Compass: 1`, with or without the cookie; otherwise it gets the fixed CSRF **403** and expires
nothing. A form posted from another site arrives without the SameSite=Lax cookie, so the CSRF middleware alone would
let it by, and the expiring header in a 204 would still log the browser out.

---

## GET /auth/login-url

R2a. `?state=<16–128 of A–Z, a–z, 0–9, _ or ->` → `{"url": "<Google's OAuth address>"}`, built by
`api.google_oauth.authorize_url`. The front end makes `state`, keeps it, and
checks it when Google sends the browser back to `GOOGLE_OAUTH_REDIRECT_URI` (production: the site root) with
`?code=&state=`; then it posts the code to `/auth/callback` with `"session": "cookie"`. The API stores nothing, and
uvicorn's access log records this path without its query, so the state is not logged either.

R2b: an optional `&redirect_uri=` (at most 2048 characters) says where Google sends the browser back instead, and the
front end posts the same value to `/auth/callback`. It must be a web front end's own address, an origin in
`WEB_ORIGINS` followed by `/` (the browser's `location.origin + "/"`), and Google's OAuth client must list it as an
authorized redirect URI. The web front end always sends its own; a client that sends none gets
`GOOGLE_OAUTH_REDIRECT_URI` (the Streamlit page did, until R8).

- **422**: a missing or malformed `state` (not echoed), or a `redirect_uri` that is not a web front end's own address
  (`redirect_uri must be the web front end's own address.`).
- **503** `{"detail": "Login is not configured.", "error_type": "service_unavailable", "status_code": 503}`: no
  Google client ID or client secret, or no `SESSION_SECRET` here (the same condition as `/config`'s
  `login_available`). It comes before the check of `redirect_uri`.

---

## GET /privacy

R2a. The 数据与隐私 page, built from this API's own settings (`QUERY_LOG_RETENTION_DAYS`, `ANSWER_FEEDBACK_ENABLED`,
`PRIVACY_CONTACT_EMAIL`) by `api/privacy_text.py`:

```json
{"intro": "...", "sections": [{"heading": "记了什么", "sentences": ["..."]}, ...],
 "delete_what": "...", "query_log_notice": "...", "capture_notice": "... or null"}
```

All plain text. `capture_notice` (next to the opt-in) is null while answer feedback is off. `query_log_notice` has no
pointer to the page; each front end adds its own.

---

## GET /config

R2a. `{"answer_feedback_enabled": bool, "login_available": bool}`. `login_available` means Google's client ID and
client secret and a `SESSION_SECRET` are all configured, so `/auth/login-url` and the cookie login work.

---

## POST /programs/{program_id}/plans/{plan_id}/draft

R4b. The program page's session-only course draft, checked against one exact source-checked plan. It computes only:
no database row, no `query_log`, nothing shared with chat, and no course code, course ID or typed text in the logs
(the route logs counts). Guests may use it; a request with the session cookie passes the R2a cross-site check.

```json
{"plan_content_sha256": "<64 hex>", "course_ids": ["neu-cs-5800"], "input": "CS 5010, CS 5800"}
```

- `plan_content_sha256`: the version the page shows, from the top-level `plan_revisions` of `GET /programs/{id}` or
  `GET /programs/{id}/plans` (`{plan_id: plan_content_sha256}`, added for R4b next to `plans`).
- `course_ids`: the draft now, at most 20, distinct. `input`: codes to add, at most 4000 characters, optional. Both
  strict; anything else in the body is a 422.

Answer (200, `Cache-Control: no-store`):

```json
{"plan_content_sha256": "...", "courses": [{"course_id": "...", "code": "CS 5010", "name": "...", "credits": 4}],
 "added": ["CS 5010"], "notices": [{"kind": "...", "level": "warning", "text": "...", "candidates": [],
 "candidates_omitted": 0}], "result": {"root": {...}, "unplaced": [], "summary_counts": {...}}}
```

- `courses` is the whole draft after this request, re-read from the course records on every request, so names and
  credits are the current ones. A sent course whose record is gone, cannot be read, or no longer fits a draft leaves
  with a notice, and of two that now share a code the first stays. `added` lists the codes newly added.
- `notices` come in processing order, each a plain-text sentence with a stable `kind`: `course_gone`,
  `duplicate_code`, `too_many_codes`, `invalid_format`, `invalid_format_more`, `all_present`, `over_limit`,
  `not_found`, `ambiguous` (with up to 10 `candidates`, the rest in `candidates_omitted`), `cross_listed_twin`,
  `also_matches`, `primary_code`, `invalid_record`, `nothing_new`. For typed codes the sentence is the one the
  Streamlit page had; re-reading the sent draft has its own (`course_gone`, `duplicate_code`, and `invalid_record` for a course
  that cannot be read or no longer fits). Typed text quoted in a sentence is plain text, never markup.
- A matched course whose ID the request would refuse (outside `course_ids`' pattern) is not added (`invalid_record`),
  so the page can always send back the draft it gets.
- `result` is `evaluate_draft` on those courses: the rule tree with statuses, `unplaced` codes and `summary_counts`.
  Recorded rules only, not eligibility. Every field of the answer is always present (the schema marks them required).
- `class_schedule`: where the draft's courses have classes, or null; see "Class schedule" below.

Errors: **404** program not found (`program_id not found`); **409** when the exact plan cannot be confirmed, with the
SAFE-02 fields plus `reason`, one of `stale` (another content version or scope), `missing` (no such plan in this
program), `draft` (not source-checked), `unusable` (cannot be verified) or `unavailable` (the plans cannot be read
now), and a fixed English detail; **422** body or path IDs out of bounds (not echoed); **503**
`The course records cannot be read right now.` when a program or course read fails, any sqlite3 error included (the
log has `draft.storage_failed` with the error's type and location only). The 409 and the 503 carry
`Cache-Control: no-store`.

---

## Class schedule

Three answers carry `class_schedule`: `GET /course/{course_id}`, `GET /programs/{program_id}` and the draft check. It is
`null` when the server has no usable class-schedule file, and nothing else in the answer changes. What the file holds and
how it is refreshed: [class-schedule.md](class-schedule.md); the models are in `schemas/class_schedule.py`.

`GET /resolve/course` has `scheduled`: null, unless nothing matched and the ref is the code of a course that is on the
schedule and not in this site's catalog. Then it is `{code, name, class_schedule}`, with the course page's
`class_schedule`; `name` is null when each class has its own title.

Common to all three: `term` (`season`, `year`, the registrar's `code`, `starts_on`, `ends_on`), `ended` (the term is over
and no newer file came; on a course page, not before the last of the course's own classes is), `checked_on` (the day the public schedule was read), `source_url` (the official schedule) and
`past_since` (the earliest term covered, or null).

- **Course**: `sections`, the classes alike in campus, `mode` (`in_person`, `hybrid`, `online`, `live_cast`, `other`),
  `title`, `meetings`, `starts_on`/`ends_on`, with `count`. `title` is null when it only repeats the course name; the dates
  are null when they are the term's. A meeting's `days` are `MTWRFSU` letters (R is Thursday, U is Sunday); its `dates`, how many, is set
  when the schedule lists single days or blocks shorter than a week. `arranged` counts work without a set time that is set up one student at a time (thesis, project,
  co-op). `past` lists the earlier terms with classes, newest first, each with `places` (`boston`, `online`, `elsewhere`,
  `arranged`). `coop`: the code is a co-op registration, which the public schedule often leaves out, so no class says nothing.
- **Program and draft**: `courses`, a map from course code to `{title, boston, online, elsewhere, arranged, last, coop}`: the
  number of classes in each place, and the last earlier term it ran (null when none). `title` is null for special topics, whose classes each
  have their own. For a program the map has every course its plans name (not the ones they only rule out), plus the graduate courses with
  classes that a plan lets in by subject or number range. A code with four zeros is not on this term's schedule, which does not mean it is cancelled.

---

## Conventions

- **All inputs**: `extra='forbid'` Pydantic config. Typo'd fields → 422 with
  a detail message naming only fields matching `[A-Za-z_][A-Za-z0-9_.]{0,63}`;
  other locations become `<field>`. Unknown keys are still rejected. Don't try to "be helpful" by accepting
  unknown keys.
- **Latency**: `latency_ms` is wall-clock from request entry to response
  encode. Doesn't include Cloudflare edge overhead.
- **Logging**: completed requests emit a `structlog` JSON line on stderr with
  `request.handled` + duration. Uncaught errors before response headers are sent emit
  one `request.unhandled` event and return the fixed 500 below, not a second traceback.
  Console mode also consumes exception information before rendering: no Rich locals.
  Route events never carry the question text: they log `query_hash` (a keyed HMAC) and `query_len` (the two
  `prefilter_applied` events log `sanitized_query_hash` and `sanitized_query_len` for the retrieval copy).
  Scope events log only bounded actions, reasons and counts. Existing chat plan refusals keep the bounded plan ID, and `query_log.written` logs the `query_log` row id. See [PII 脱敏指南 §11](pii_redaction.md).
- **Versioning**: this is v0.1. Breaking changes go in v0.2 with a
  parallel `/v2/*` prefix; never silent breaks.

### Session cookie, CSRF and CORS (R2a)

For the new web front end, which calls `api.<zone>` from `compass.<zone>` (the same site, two origins):

- **Identity:** a non-empty `Authorization` header first, exactly as before (a bad one, or one of another
  kind such as `Basic …`, is a 401 except on the public search/chat quota path, and the cookie is not looked at).
  An empty header counts as none. Without it, the cookie
  `__Host-nc_api_session` from the cookie mode of `/auth/callback`. A cookie that no longer works (bad, expired,
  account gone) counts as anonymous on public routes (the question quotas look at the session alone, not at
  whether the account still exists); `GET /auth/me` answers 401 and expires it. The 401 `detail`
  texts for a missing or failed session predate the cookie and are kept for existing clients: `Unknown user.`,
  `Missing bearer token.` and `Invalid or expired session token. Log in again.`; `POST /coop` has its own two,
  `Unknown user. Log in again.` and
  `Authentication required: log in and send Authorization: Bearer <session_token> (ADR-0021)`. Cookie callers get
  them too, so the web front end goes by the status and must not show them.
- **JSON only as JSON:** a JSON body is read only with a JSON `Content-Type` (FastAPI's `strict_content_type`,
  written out in `create_app`). Without one, or as `text/plain` or a form, validation returns 422 if reached.
  Co-op checks the session first.
  A page on another origin can send a JSON `Content-Type` only after a CORS preflight, which only `WEB_ORIGINS`
  pass. This is the first barrier against cross-site writes that ride on the cookie; the origin checks below are
  the second.
- **CSRF** (`api/csrf.py`): a write (any method but GET, HEAD, OPTIONS) that carries the cookie and no non-empty
  `Authorization` header (both read exactly as for identity) must have one `Origin`, in `WEB_ORIGINS`, and one header
  `X-NEU-Compass: 1`. Otherwise a fixed
  **403** `{"detail": "Cross-site request refused.", "error_type": "csrf_rejected", "status_code": 403}` with
  `Cache-Control: no-store`, before the request guard, so it takes no place. The cookie mode of `/auth/callback`
  and `POST /auth/logout` make the same check themselves, cookie or not.
- **CORS:** only when `WEB_ORIGINS` is set: a JSON list of lowercase origins written as a browser sends `Origin`
  (no `:443` for https or `:80` for http, no path or trailing slash). Unset or `[]` by default, which means no CORS
  at all and every cookie write refused; `WEB_ORIGINS=` with nothing after it stops the API at startup. Allowed
  origins get credentials, methods GET/POST/OPTIONS, request headers `Content-Type` and `X-NEU-Compass`, exposed
  `x-request-id` and `Retry-After`, preflight cache 600 s.
- **Caching:** every route that reads identity (`GET /coop`, `GET /auth/me`, `POST /coop`,
  `POST /auth/delete-account`, and `POST /search` and `POST /chat` with identity quotas) sends
  `Cache-Control: private, no-store`, the guest's answer and the 401s too
  (`api/private_cache.py`): RFC 9111 keeps shared caches off answers to `Authorization`, but not to `Cookie`.
  Other answers keep the headers they had before (most have no `Cache-Control`). Starlette adds `Vary: Origin` only
  to answers for an allowed origin, so `api.<zone>` must not get a cache rule.
- **Layers**, from the outside in: CORS, request log, body limit, CSRF, private cache, request guard, routes.
  With CORS outermost, the front end can read the body limit's 413, the CSRF 403, the guard's 429/503/504 and the
  request log's 500.

### Safe error exits (SAFE-02)

The `{detail, error_type, status_code}` shape and existing HTTP status codes remain; an OAuth refusal's 401 also
has `reason` (R2b, below), and so does the draft check's 409 (R4b, above).
Uncaught 500 uses `internal_error`; other HTTP 5xx use `server_error` unless explicitly
mapped (502 `upstream_error`, 503 `service_unavailable`). The default 429 is `rate_limited`.
The request guard and Google exchange queue use the specific errors listed above.
On every route (a CORS preflight is answered before it), a body over the route's limit gets **413**
`{"detail": "Request body is too large.", "error_type": "payload_too_large", "status_code": 413}` with
`Cache-Control: no-store` as soon as the declared length or the bytes received exceed the limit.
The limit depends on the path after removing trailing slashes, regardless of method.
It is 1 MiB for `/search` and `/chat`, 512 KiB for `/coop` and 128 KiB for all other paths.
Validation **422** `detail` lists up to ten errors and the count of any others.
Each message body is limited to 200 characters, excluding the field prefix.
No request ID is added to the body. An inbound `x-request-id` is retained only if it
matches `[A-Za-z0-9._-]{1,64}`, otherwise a UUID4 replaces it in the response header
and request log context.

- Uncaught 500 detail: `Internal server error. Check API logs by x-request-id.`
- A missing course or program in a path gives `Course not found` or `program_id not found`.
  An unknown `program_id` in a chat or search request gives `Selected program_id not found`.
  The supplied ID is omitted. Delivery modes that pass string validation but fail the enum check give
  `Invalid delivery_mode` without the value.
- OAuth refusal remains 401, including Google network errors. Fixed text is selected
  from eight reasons: `token_exchange_rejected`, `token_endpoint_unreachable`,
  `missing_id_token`, `id_token_invalid`, `claims_invalid`, `email_unverified`,
  `domain_not_allowed`, `email_linked_to_other_account`. Google descriptions, tokens and email addresses are not returned.
  Status changes: malformed Google responses that used to raise an uncaught 500 are now
  this 401 — a 200 body that is not JSON or not a JSON object, a 4xx JSON body that is not
  an object, and a non-string email claim.
- Chat and search confirmations offer database-backed program IDs and selection guidance without
  appended exception text. The existing Gemini 502 and chat stream error contracts remain.

Safe error diagnostics allow request_id, method, path, status, duration_ms; error_type,
exc_type, cause_type, error_kind, upstream_status, upstream_reason; frames, tokens_sent,
oauth_reason, google_error, email_domain; and existing database coop_id/program_id/course_id.
Frames are at most six `file.py:LINE function` entries (basenames, no source or locals).
Cause type falls back to implicit exception context, except Starlette's re-raise
artefacts: the `anyio.EndOfStream` that `BaseHTTPMiddleware` leaves on a cause-less
error, and the exception group around the error after headers are sent. Google error codes match
`[a-z_]{1,64}`; refused domains are lowercase and match `[a-z0-9.-]{1,253}`.
No exception str/repr, traceback text, error_description, email, OAuth code, session/
feedback token, headers or body content is logged in these diagnostics. Foreign stdlib
messages routed through the configured root handler are replaced by fixed `stdlib.log` /
`stdlib.error` events with safe diagnostics; level, the code-defined logger name, a
timestamp and request context remain. Successful project events retain their existing fields.

The web front end's client (`web/src/api/client.ts`) shows fixed text for 5xx, 429 and
timeouts, never the server's own words, and treats a 2xx it cannot read as a failure. (The
Streamlit client did the same until R8.)

Boundaries: this does not remove successful query text logs or query_log contents, or
potential sensitive data in request paths/access query strings (course reads and, since R2a,
`/auth/login-url` are logged without theirs). (The Google sub that
`auth.callback.success` used to carry was dropped in batch T: the line keeps only the
domain and the contribution count.) Exceptions after response headers are sent cannot be converted to this
500 body: they are logged once as a safe `unhandled_exception`, but uvicorn's own
`Exception in ASGI application` traceback (its handler bypasses the root filter) still
prints the message. `/chat` builds its first (meta) line before the response starts and
handles model failures inside the stream, so no production path is known to reach this.
It emits an `error` for upstream exceptions and ends the stream without a final event for
a truncated model answer. Python `warnings` also print full text. No general PII-free logging
claim is made.

## Frontend touch-points (for Andy)

When the contract above is unambiguous, here are the recommended bindings:

| UI affordance              | Endpoint                | Notes                                |
|----------------------------|-------------------------|--------------------------------------|
| Search box                 | `POST /search`          | k=10 default                         |
| "Show more like this"      | `POST /search` again    | mutate query, no in-page filter      |
| Course detail panel        | `GET /course/{id}`      | navigation from any hit              |
| Evidence bubble click      | (read from `/course`)   | source quote + field is in `evidence_snippets` |
| Co-op tab on course page   | `GET /coop`             | filter on `related_courses`; tier-aware; degraded for anonymous   |
| Submit Co-op modal         | `POST /coop`            | requires the Bearer token (ADR-0021) or the session cookie (R2a) |
| "Ask the advisor" chat     | `POST /chat`            | NDJSON; render meta first, then stream tokens |
| Login button               | redirect → Google OAuth | callback → `POST /auth/callback`     |
| Rejected search affordance | `matched_via='rejected'`| show `rejection_reason` + reword CTA |

If the contract is missing something you need (e.g. a faceted filter list, a
"saved searches" endpoint), file an issue against `compass-frontend` and
we'll evaluate post-Week-7. Don't extend the contract by stuffing fields into
the URL — additive endpoints only.
