-- =============================================================================
-- NEU-Compass · SQLite schema v1.0 (Week 1 Day 2)
--
-- 设计要点:
--   - courses 是真相源 (ADR-0013), FAISS 仅是派生索引
--   - status 字段控制 embed pipeline 状态机 (pending -> indexed -> failed)
--   - 硬过滤字段走 JSON1 + indexed json_extract (PLAN §1.3)
--   - 软字段全在 generated_json, 不展开成列 (允许 schema 演进无需 ALTER TABLE)
--   - course_aliases 多对一指向 primary_course_id (PLAN §1.4)
--   - v_course_lookup 视图统一查询入口 (primary_code + 所有 approved 别名)
--
-- 重要: FK enforcement 是连接级开关, 应用代码每次连接必须执行:
--          PRAGMA foreign_keys = ON;
-- =============================================================================

PRAGMA journal_mode = WAL;  -- 持久化设置, 写入并发更友好

-- =============================================================================
-- 1. courses (主课程表)
-- =============================================================================

CREATE TABLE IF NOT EXISTS courses (
    course_id        TEXT PRIMARY KEY,                    -- 内部 UUID, 跨改名稳定
    primary_code     TEXT NOT NULL COLLATE NOCASE,        -- 'CS 5800' 等规范代码
    primary_name     TEXT NOT NULL,
    metadata         JSON NOT NULL,                       -- {term, credits, professor, prereqs, delivery_mode}
    raw_text         TEXT,                                -- 拼接源文本 (catalog + syllabus + reviews)
    search_expansion TEXT,                                -- ADR-0020: doc2query 查询变体 + 中文关键词 (仅入 BM25, 不参与 embedding)
    generated_json   JSON NOT NULL,                       -- 完整 Course Pydantic dump
    schema_version   TEXT NOT NULL DEFAULT '1.0',
    status           TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending', 'indexed', 'failed')),
    indexed_at       TIMESTAMP,                           -- FAISS 写入成功的时间戳
    created_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_courses_term
    ON courses(json_extract(metadata, '$.term'));
CREATE INDEX IF NOT EXISTS idx_courses_credits
    ON courses(json_extract(metadata, '$.credits'));
CREATE INDEX IF NOT EXISTS idx_courses_primary_code
    ON courses(primary_code);
CREATE INDEX IF NOT EXISTS idx_courses_status
    ON courses(status);  -- 监控 pending 老化 (>24h 报警)

-- 自动维护 updated_at: 仅在用户没有显式改动 updated_at 时触发
-- (SQLite 默认 PRAGMA recursive_triggers=OFF, 不会无限递归)
DROP TRIGGER IF EXISTS trg_courses_updated_at;
CREATE TRIGGER trg_courses_updated_at
AFTER UPDATE ON courses
FOR EACH ROW
WHEN NEW.updated_at = OLD.updated_at
BEGIN
    UPDATE courses SET updated_at = CURRENT_TIMESTAMP
        WHERE course_id = NEW.course_id;
END;

-- =============================================================================
-- 2. course_aliases (别名映射表, PLAN §1.4)
--    类型:
--      cross_listed              CS 5800 ≈ DS 5000
--      version                   AAI 5000 -> AAI 6600
--      rename                    "Knowledge Engineering" -> "Knowledge Representation"
--      slang                     "5800" / "Algo" / "算法课" -> CS 5800
--      professor_attribution     "Prof. Zhang's ML" -> CS 6140
-- =============================================================================

CREATE TABLE IF NOT EXISTS course_aliases (
    alias_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    alias_text         TEXT NOT NULL COLLATE NOCASE,
    alias_type         TEXT NOT NULL
                         CHECK (alias_type IN ('cross_listed', 'version', 'rename',
                                               'slang', 'professor_attribution')),
    primary_course_id  TEXT NOT NULL,
    confidence         REAL NOT NULL DEFAULT 1.0
                         CHECK (confidence >= 0.0 AND confidence <= 1.0),
    valid_from         DATE,
    valid_until        DATE,
    source             TEXT NOT NULL
                         CHECK (source IN ('official', 'manual', 'llm_inferred')),
    review_status      TEXT NOT NULL DEFAULT 'approved'
                         CHECK (review_status IN ('approved', 'pending', 'rejected')),
    evidence           TEXT,                              -- LLM 推断时存原文 (前 500 字)
    created_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (primary_course_id) REFERENCES courses(course_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_alias_text
    ON course_aliases(alias_text);
CREATE INDEX IF NOT EXISTS idx_alias_primary_id
    ON course_aliases(primary_course_id);
CREATE INDEX IF NOT EXISTS idx_alias_review_status
    ON course_aliases(review_status);

-- 同一别名同类型同 primary 不应重复
CREATE UNIQUE INDEX IF NOT EXISTS uq_alias_combo
    ON course_aliases(alias_text, alias_type, primary_course_id);

-- =============================================================================
-- 3. users (Google OAuth, PLAN §7.7)
-- =============================================================================

CREATE TABLE IF NOT EXISTS users (
    user_id              TEXT PRIMARY KEY,                -- Google sub claim
    email                TEXT UNIQUE NOT NULL,
    domain               TEXT NOT NULL,                   -- husky.neu.edu / northeastern.edu
    display_name         TEXT,
    contribution_count   INTEGER NOT NULL DEFAULT 0
                           CHECK (contribution_count >= 0),
    created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login_at        TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_users_domain ON users(domain);

-- =============================================================================
-- 4. user_unlocks (give-to-get 解锁记录, PLAN §7.7)
-- =============================================================================

CREATE TABLE IF NOT EXISTS user_unlocks (
    unlock_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    coop_id       TEXT NOT NULL,
    unlocked_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, coop_id)                            -- 防重复解锁
);

CREATE INDEX IF NOT EXISTS idx_user_unlocks_user
    ON user_unlocks(user_id);
CREATE INDEX IF NOT EXISTS idx_user_unlocks_coop
    ON user_unlocks(coop_id);

-- =============================================================================
-- 5. coop_experiences (Co-op UGC 数据, PLAN §1.4 / §6)
--    visibility_level:
--      0 = 钓鱼层公开预览 (公司+岗位+时间)
--      1 = 贡献 1 条解锁详细面试流程 / 技术面真题
--      2 = 贡献 2 条 + 邀请 1 人解锁 NEU 校友去向数据
-- =============================================================================

CREATE TABLE IF NOT EXISTS coop_experiences (
    coop_id              TEXT PRIMARY KEY,
    company              TEXT NOT NULL,
    role                 TEXT NOT NULL,
    industry             TEXT,                            -- enum: quant_fintech / big_tech / biotech_health / startup / consulting / other
    coop_term            TEXT,                            -- "Summer 2025" / "Spring 2026"
    duration_months      INTEGER CHECK (duration_months IS NULL OR (duration_months >= 1 AND duration_months <= 8)),
    related_courses      JSON,                            -- ["AAI 6600", "DS 5220"]
    interview_summary    TEXT,                            -- 已脱敏 (PLAN §6.3 标准)
    technical_questions  TEXT,                            -- 已脱敏的技术面真题
    salary_range_usd     TEXT,                            -- 桶值: "$25-30/hr" 不存精确数字
    contributor_user_id  TEXT,                            -- NULL = seed data
    is_seed_data         INTEGER NOT NULL DEFAULT 0
                           CHECK (is_seed_data IN (0, 1)),  -- SQLite 没原生 BOOL
    visibility_level     INTEGER NOT NULL DEFAULT 0
                           CHECK (visibility_level IN (0, 1, 2)),
    redaction_audit      TEXT,                            -- 审核记录: 谁审过 / 删了什么
    created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (contributor_user_id) REFERENCES users(user_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_coop_company
    ON coop_experiences(company);
CREATE INDEX IF NOT EXISTS idx_coop_visibility
    ON coop_experiences(visibility_level);
CREATE INDEX IF NOT EXISTS idx_coop_is_seed
    ON coop_experiences(is_seed_data);
CREATE INDEX IF NOT EXISTS idx_coop_industry
    ON coop_experiences(industry);
CREATE INDEX IF NOT EXISTS idx_coop_term
    ON coop_experiences(coop_term);

-- =============================================================================
-- 5b. user_courses (PLAN v2.2 §3.6 — DDL only, no API surface yet)
--     Lays the data layer for the "find course buddies" v3.0 social feature.
--     Endpoints (/course/{id}/classmates, "add to my plan" UI) are
--     deliberately deferred until real users exist AND k-anonymity rules for
--     classmate visibility are designed (likely k=3, looser than k=2 Co-op).
--
--     status:     planning | enrolled | completed
--     visibility: private  | classmates | public
-- =============================================================================

CREATE TABLE IF NOT EXISTS user_courses (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    course_id    TEXT NOT NULL,
    term         TEXT NOT NULL,                      -- e.g. 'fall_2026' / 'Spring 2026'
    status       TEXT NOT NULL DEFAULT 'planning'
                   CHECK (status IN ('planning', 'enrolled', 'completed')),
    visibility   TEXT NOT NULL DEFAULT 'private'
                   CHECK (visibility IN ('private', 'classmates', 'public')),
    created_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
    UNIQUE (user_id, course_id, term)
);

CREATE INDEX IF NOT EXISTS idx_user_courses_course
    ON user_courses(course_id, term);
CREATE INDEX IF NOT EXISTS idx_user_courses_user
    ON user_courses(user_id);

-- Mirrors trg_courses_updated_at — keeps updated_at fresh on UPDATE without
-- recursing (PRAGMA recursive_triggers default OFF).
DROP TRIGGER IF EXISTS trg_user_courses_updated_at;
CREATE TRIGGER trg_user_courses_updated_at
AFTER UPDATE ON user_courses
FOR EACH ROW
WHEN NEW.updated_at = OLD.updated_at
BEGIN
    UPDATE user_courses SET updated_at = CURRENT_TIMESTAMP
        WHERE id = NEW.id;
END;

-- =============================================================================
-- 6. v_course_lookup (统一查询入口, PLAN §1.4)
--    用法: SELECT course_id FROM v_course_lookup WHERE searchable_term = ?
--    把 primary_code + 所有 approved 别名 union 成单一查询面
-- =============================================================================

DROP VIEW IF EXISTS v_course_lookup;
CREATE VIEW v_course_lookup AS
SELECT
    a.alias_text   AS searchable_term,
    a.alias_type,
    c.course_id,
    c.primary_code,
    c.primary_name
FROM course_aliases a
JOIN courses c ON a.primary_course_id = c.course_id
WHERE a.review_status = 'approved'
UNION ALL
SELECT
    primary_code   AS searchable_term,
    'primary'      AS alias_type,
    course_id,
    primary_code,
    primary_name
FROM courses;

-- =============================================================================
-- 7. schema_versions (DDL 版本审计)
-- =============================================================================

CREATE TABLE IF NOT EXISTS schema_versions (
    version      TEXT PRIMARY KEY,
    applied_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    notes        TEXT
);

INSERT OR IGNORE INTO schema_versions (version, notes)
VALUES ('1.0', 'Initial schema (Week 1 Day 2): courses + aliases + users + unlocks + coop');
INSERT OR IGNORE INTO schema_versions (version, notes)
VALUES ('1.1', 'PLAN v2.2 §3.6: user_courses table (DDL only, endpoints deferred to v3.0)');
INSERT OR IGNORE INTO schema_versions (version, notes)
VALUES ('1.2', 'PLAN v3.0 Layer 3: programs + program_required_courses + course_prerequisites');

-- =============================================================================
-- 8. programs (PLAN v3.0 Layer 3)
--    Master''s / Bachelor''s programs at NEU. The point of this table is to
--    teach the chat route what "AAI 专业" / "DS major" / "EECE program" means
--    in terms of a concrete course set — so the answer to "first-semester
--    recommendation" can be computed deterministically from a small ontology
--    instead of relying on hybrid retrieval to surface the right courses.
--
--    Scope (v3.0): seed only AAI (proof-of-concept). DS / CS / EECE etc.
--    follow once the Layer 2+3 path is validated against real query logs.
-- =============================================================================

CREATE TABLE IF NOT EXISTS programs (
    program_id   TEXT PRIMARY KEY,                          -- 'aai-ms', 'cs-align-ms', ...
    full_name    TEXT NOT NULL,                             -- 'Master of Professional Studies in Applied AI'
    prefix       TEXT NOT NULL COLLATE NOCASE,              -- 'AAI' — links to courses.primary_code prefix
    department   TEXT,                                      -- 'Applied AI'
    college      TEXT,                                      -- 'College of Professional Studies'
    notes        TEXT,                                      -- "data sourced from <url> on YYYY-MM-DD" etc.
    created_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_programs_prefix ON programs(prefix);

-- =============================================================================
-- 9. program_required_courses (program -> course recommended sequence)
--    requirement_type:
--      core              must take to graduate
--      foundation        first-semester / pre-requisite tier (typically 5xxx)
--      elective_pool     pick from this set
--      capstone          final-semester project
--    semester_recommended: 1 = first semester, 2 = second, ... NULL = anytime
-- =============================================================================

CREATE TABLE IF NOT EXISTS program_required_courses (
    program_id           TEXT NOT NULL,
    course_id            TEXT NOT NULL,
    requirement_type     TEXT NOT NULL
                           CHECK (requirement_type IN ('core', 'foundation',
                                                       'elective_pool', 'capstone')),
    semester_recommended INTEGER
                           CHECK (semester_recommended IS NULL OR
                                  (semester_recommended >= 1 AND semester_recommended <= 8)),
    notes                TEXT,
    created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (program_id, course_id),
    FOREIGN KEY (program_id) REFERENCES programs(program_id) ON DELETE CASCADE,
    FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_program_courses_program
    ON program_required_courses(program_id);
CREATE INDEX IF NOT EXISTS idx_program_courses_semester
    ON program_required_courses(program_id, semester_recommended);

-- =============================================================================
-- 10. course_prerequisites (course -> course "must take first")
--     Layer 3 in-memory graph hydrates from this table at startup; query path
--     for "what should I take before AAI 6640" walks the prereq edges.
-- =============================================================================

CREATE TABLE IF NOT EXISTS course_prerequisites (
    course_id        TEXT NOT NULL,                         -- the course being taken
    prereq_course_id TEXT NOT NULL,                         -- the course required first
    requirement      TEXT NOT NULL DEFAULT 'required'
                       CHECK (requirement IN ('required', 'recommended', 'concurrent')),
    notes            TEXT,
    created_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (course_id, prereq_course_id),
    FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
    FOREIGN KEY (prereq_course_id) REFERENCES courses(course_id) ON DELETE CASCADE,
    CHECK (course_id <> prereq_course_id)
);

CREATE INDEX IF NOT EXISTS idx_prereq_course ON course_prerequisites(course_id);
CREATE INDEX IF NOT EXISTS idx_prereq_prereq ON course_prerequisites(prereq_course_id);

-- =============================================================================
-- 12. query_log (ADR-0020 配套 / signal-driven 阶段的信号源)
--     每条 /search /chat 请求一行。后续 eval set 挖掘、门控重校准、
--     "等真实 query 触发"的全部事项都以这张表为数据源。
--     PII 注意: query 是用户原文,保留期由运维负责 (docs/pii_redaction.md 红线)。
-- =============================================================================

CREATE TABLE IF NOT EXISTS query_log (
    log_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    route             TEXT NOT NULL CHECK (route IN ('search', 'chat')),
    query             TEXT NOT NULL,
    matched_via       TEXT,
    k                 INTEGER,
    latency_ms        REAL,
    result_course_ids TEXT,            -- JSON array of course_id strings
    rejection_reason  TEXT,
    user_id           TEXT
);

CREATE INDEX IF NOT EXISTS idx_query_log_created ON query_log(created_at);

-- BEGIN COOP_MODERATION_V1_3
-- Private submissions are NOT public experiences. Only reviewed groups with
-- >=2 distinct authenticated contributors may be published and credited.
-- 中文：待审内容私有存储；不同贡献者的已审核同组记录齐备后才公开、记功。
CREATE TABLE IF NOT EXISTS coop_submissions (
    coop_id              TEXT PRIMARY KEY,
    contributor_user_id  TEXT NOT NULL,
    submission_key       TEXT NOT NULL,
    group_key            TEXT NOT NULL,
    payload              JSON NOT NULL CHECK (json_valid(payload)),
    review_status        TEXT NOT NULL DEFAULT 'pending'
                           CHECK (review_status IN ('pending', 'approved', 'rejected', 'published')),
    reviewer             TEXT,
    redaction_audit      TEXT,
    created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at          TIMESTAMP,
    FOREIGN KEY (contributor_user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (contributor_user_id, submission_key)
);
CREATE INDEX IF NOT EXISTS idx_coop_submissions_group
    ON coop_submissions(group_key, review_status);

-- A logical experience earns credit once even if multiple originals are
-- generalized into the same reviewed group. Caller owns the whole transaction.
CREATE TABLE IF NOT EXISTS coop_contribution_credits (
    user_id      TEXT NOT NULL,
    group_key    TEXT NOT NULL,
    coop_id      TEXT NOT NULL,
    credited_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, group_key),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (coop_id) REFERENCES coop_submissions(coop_id) ON DELETE CASCADE
);
INSERT OR IGNORE INTO schema_versions (version, notes)
VALUES ('1.3', 'Private Co-op moderation queue + distinct-contributor publication + credit ledger');
-- END COOP_MODERATION_V1_3

-- BEGIN CATALOG_SOURCES_V1_4
-- Provenance is separate from mutable Course JSON and mixed retrieval raw_text.
CREATE TABLE IF NOT EXISTS course_catalog_sources (
    course_id TEXT PRIMARY KEY,
    snapshot JSON NOT NULL CHECK (json_valid(snapshot)),
    FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE
);
INSERT OR IGNORE INTO schema_versions(version, notes)
VALUES ('1.4', 'Source-aware catalog snapshots for answer grounding; Course JSON schema unchanged');
-- END CATALOG_SOURCES_V1_4

-- BEGIN PROGRAM_PLANS_V1_5
-- Independent version/path scopes; legacy guessed edges are never migrated as verified.
CREATE TABLE IF NOT EXISTS program_plans (
    plan_id TEXT PRIMARY KEY,
    program_id TEXT NOT NULL,
    campus TEXT NOT NULL,
    catalog_year TEXT NOT NULL,
    pathway TEXT NOT NULL CHECK (pathway IN ('standard', 'align', 'bridge', 'connect')),
    concentration TEXT NOT NULL DEFAULT '',
    document JSON NOT NULL CHECK (json_valid(document)),
    content_hash TEXT NOT NULL,
    FOREIGN KEY (program_id) REFERENCES programs(program_id) ON DELETE CASCADE,
    UNIQUE (program_id, campus, catalog_year, pathway, concentration)
);
INSERT OR IGNORE INTO schema_versions(version, notes)
VALUES ('1.5', 'Version-scoped program rule documents; legacy seed edges unchanged');
-- END PROGRAM_PLANS_V1_5

-- BEGIN COURSE_REQUISITES_V1_6
-- Explicit course/year clause documents; legacy Course JSON/edges unchanged.
CREATE TABLE IF NOT EXISTS course_requisite_documents (
    course_id TEXT NOT NULL,
    catalog_year TEXT NOT NULL,
    document JSON NOT NULL CHECK (json_valid(document)),
    content_hash TEXT NOT NULL,
    PRIMARY KEY (course_id, catalog_year),
    FOREIGN KEY (course_id) REFERENCES courses(course_id) ON DELETE CASCADE
);
INSERT OR IGNORE INTO schema_versions(version, notes)
VALUES ('1.6', 'Year-scoped course prerequisite/corequisite clause documents; not eligibility evaluation');
-- END COURSE_REQUISITES_V1_6

-- BEGIN ANSWER_FEEDBACK_V1_7
-- Only completed answers are votable; capability tokens are stored as hashes.
-- Original query_log.user_id retains the eval marker. Feedback never logs queries.
CREATE TABLE IF NOT EXISTS chat_answers (
    answer_id TEXT NOT NULL PRIMARY KEY CHECK (length(answer_id)=32),
    query_log_id INTEGER NOT NULL UNIQUE,
    answer_text TEXT NOT NULL CHECK (length(answer_text) BETWEEN 1 AND 64000),
    answer_sha256 TEXT NOT NULL CHECK (length(answer_sha256)=64),
    feedback_token_hash TEXT NOT NULL CHECK (length(feedback_token_hash)=64),
    prompt_version TEXT NOT NULL CHECK (length(prompt_version) BETWEEN 1 AND 64),
    request_context JSON NOT NULL CHECK (json_valid(request_context)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at INTEGER NOT NULL,
    FOREIGN KEY (query_log_id) REFERENCES query_log(log_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS answer_feedback (
    answer_id TEXT NOT NULL PRIMARY KEY,
    rating TEXT NOT NULL CHECK (rating IN ('up','down')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (answer_id) REFERENCES chat_answers(answer_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_chat_answers_expires ON chat_answers(expires_at);
INSERT OR IGNORE INTO schema_versions(version, notes)
VALUES ('1.7', 'Private completed chat answers and receipt-bound latest feedback; original telemetry unchanged');
-- END ANSWER_FEEDBACK_V1_7
