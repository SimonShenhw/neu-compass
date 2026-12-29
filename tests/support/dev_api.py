"""A local API for building and checking the web front end without Google, the models or real data (R2b).

For this machine only: `npm run dev` in web/ talks to it, and the browser acceptance of R2b runs against it. It is
never deployed, production code never imports it, and the API has no test mode; this is the test suite's own
stand-ins put together:

  - a synthetic database in a temporary file: db/init.sql, the three courses of tests/conftest.py, the synthetic
    catalog of tests/support/dev_catalog.py (R3e: programs, their plans, more courses and their requisites) and
    made-up Co-op records (R5d): three curated seeds, one per field tier, and two groups of uploads that went through
    the real review, each with two different contributors (k=2), so the sign-in page's dev-one and dev-two have one
    and two contributions credited the way production credits them (a third contributor, who never signs in here,
    completes the second group). Deleting an account runs the real deletion on this database, so a group left with
    one contributor is withdrawn; a restart brings everything back;
  - Google replaced: /auth/login-url sends the browser to a sign-in page served here (/__dev/google) whose links
    bring it back to the front end with a code, and /auth/callback exchanges that code with a stand-in; some codes are
    refused the way Google or the claim checks refuse them, one link carries a wrong state, one is "cancel";
  - the models replaced by tests/conftest.py's fixture embedder and reranker;
  - /chat answers from a script, never from Gemini, and HyDE's rescue (which would call it) is off. A question with
    one of these words picks another script: `dev:model-error` (the model fails mid-answer), `dev:no-answer` (it
    gives nothing), `dev:daily-limit` (the day's model calls are used up), `dev:no-done` (the stream ends without
    done), `dev:cut` (the connection drops mid-answer), `dev:stall` (it falls silent for longer than the web front
    end waits).

Every setting starts from the code's default, whatever .env or the environment says, and the session secret is new on
every start, so a restart logs everyone out. The access log is filtered as in production, and the sign-in page's line
loses its query too (it carries the state). Both this and the dev server are on 127.0.0.1: one host name keeps them one
site for the browser, so the SameSite=Lax session cookie goes along.

Usage (WSL, from the repository root): python -m tests.support.dev_api [--port 8000] [--web-port 5173]
[--answer-feedback] [--query-log-retention-days N] [--no-class-schedule]
--web-port is the dev server's port when 5173 cannot be used (web/'s VITE_DEV_PORT; Windows can reserve 5173).
--answer-feedback turns answer feedback on and --query-log-retention-days sets the query log's days, as production's
compose does (on, 90); without them both are the code's defaults (off, 0). The days are only what /privacy and the
opt-in's notice say: the app runs without its startup (create_app(run_startup=False)), so the daily deletion never
starts here. The web front end's end-to-end tests run with both (R6). A made-up class schedule for Spring 2027
(dev_catalog.class_schedule) is written beside the database; --no-class-schedule leaves it out.

中文：给新前端开发和验收用的本机 API，不连 Google、不加载模型、不用真实数据（R2b）。只在本机用，不部署，生产代码不
import 它，API 里也没有任何测试模式；这里只是把测试套件自己的替身拼在一起：临时文件里的合成数据库，里面有
tests/support/dev_catalog.py 的合成目录（R3e：项目、方案、更多课程和先修），还有编出来的 Co-op 记录（R5d）：
三条策展种子，每个字段层级一条；两组照真的审核流程公开的投稿，每组两个不同的投稿人（k=2），所以登录页上
dev-one、dev-two 的贡献和生产一样记功，一次和两次（第二组的另一个投稿人不在登录页上）；删号在这个库上照真的走，只剩一个
投稿人的组会撤回，重启就都回来了；假的 Google 登录页
（/__dev/google），点链接带着 code 回到前端，回调用替身换 code，有几个 code 会像 Google 或身份检查那样被拒，还有一个
state 不对的链接和一个「取消」；模型换成 tests/conftest.py 的替身；/chat 按脚本回答，从不调用 Gemini，会调用它的 HyDE
补救也关掉。问题里带上面那几个词，就换成对应的脚本：模型中途出错、没有回答、今天的次数用完、流没有 done 就结束、连接中途
断开、停得比前端等的还久。每个设置都从代码里的默认值开始，不管 .env 或环境变量怎么写；每次启动换一个会话密钥，所以重启
就都登出了。访问日志和生产一样过滤，假登录页那条也去掉查询串（里面有 state）。它和开发服务器都在 127.0.0.1，同一个主机名，
浏览器才把它们算作同一个站点，SameSite=Lax 的会话 cookie 才会跟着请求走。--web-port 是 5173 用不了时开发服务器的
端口（web/ 的 VITE_DEV_PORT；Windows 可能把 5173 保留掉）。--answer-feedback 打开回答反馈，--query-log-retention-days
设查询日志留几天，和生产的 compose 一样（开、90）；不给就都是代码的默认值（关、0）。天数只改 /privacy 和勾选说明里的字：
这里的 app 不跑启动的那些事（create_app(run_startup=False)），每天的到期清理不会启动。新前端的端到端测试两个都给（R6）。
数据库旁边会写一份编出来的 2027 春季课表（dev_catalog.class_schedule），--no-class-schedule 就不写。
"""

from __future__ import annotations

import argparse
import html
import logging
import os
import secrets
import signal
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from types import FrameType
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
# The ports of the dev server (unless --web-port names another) and `npm run preview`, as in web/src/api/apiBase.ts.
# 中文：开发服务器（除非 --web-port 另给）和 `npm run preview` 的端口，和 web/src/api/apiBase.ts 一样。
DEV_PORT, PREVIEW_PORT = 5173, 4173


def front_ends(web_port: int = DEV_PORT) -> tuple[str, str]:
    """The dev server on its port, and the preview. 中文：开发服务器（它的端口）和 preview。"""
    return (f"http://{HOST}:{web_port}", f"http://{HOST}:{PREVIEW_PORT}")


FRONT_ENDS = front_ends()
# code -> (what the sign-in page says, the identity Google would vouch for). 中文：code -> （登录页上的字，身份）。
ACCOUNTS = {
    "dev-student": ("Synthetic Student · husky.neu.edu",
                    {"user_id": "dev-sub-student", "email": "synthetic.student@husky.neu.edu",
                     "name": "Synthetic Student"}),
    "dev-second": ("Second Student · northeastern.edu",
                   {"user_id": "dev-sub-second", "email": "synthetic.second@northeastern.edu",
                    "name": "Second Student"}),
    "dev-no-name": ("No display name · husky.neu.edu",
                    {"user_id": "dev-sub-noname", "email": "synthetic.noname@husky.neu.edu", "name": ""}),
    "dev-one": ("Synthetic One · husky.neu.edu · 1 credited contribution",
                {"user_id": "dev-sub-one", "email": "synthetic.one@husky.neu.edu", "name": "Synthetic One"}),
    "dev-two": ("Synthetic Two · northeastern.edu · 2 credited contributions",
                {"user_id": "dev-sub-two", "email": "synthetic.two@northeastern.edu", "name": "Synthetic Two"}),
}
# code -> (what the sign-in page says, the OAuthError reason). 中文：code -> （登录页上的字，拒绝的原因）。
REFUSALS = {
    "dev-outsider": ("An outside account · example.com (refused: domain)", "domain_not_allowed"),
    "dev-unverified": ("Unverified email (refused)", "email_unverified"),
    "dev-refused": ("Google refuses the code (refused)", "token_exchange_rejected"),
}
WRONG_STATE = "dev-wrong-state-0123456789abcdef"
SIGN_IN_PATH = "/__dev/google"
# The second group's other contributor, never on the sign-in page. 中文：第二组的另一个投稿人，不在登录页上。
PEER = {"user_id": "dev-sub-peer", "email": "synthetic.peer@husky.neu.edu", "name": "Synthetic Peer"}
ONE, TWO = ACCOUNTS["dev-one"][1]["user_id"], ACCOUNTS["dev-two"][1]["user_id"]
ANALYST = {"company": "Example Analytics Co.", "role": "Data Analyst Co-op", "coop_term": "Fall 2025"}
BACKEND = {"company": "Demo Systems Inc.", "role": "Backend Engineer Co-op", "coop_term": "Spring 2026"}
# Co-op records, newest first: (who uploaded it, the experience). None is a curated seed; the rest are two groups (the
# same company, role and term) of two contributors each. Companies, roles and text are made up.
# 中文：Co-op 记录，最新的在前：（谁投的，经历）。None 是策展种子；其余是两组（公司、职位、学期相同），每组两个投稿人。
# 公司、职位和文字都是编的。
COOP = (
    (None, dict(coop_id="coop-dev-seed-quant", company="Example Quant LLC", role="Quant Developer Co-op",
                industry="quant_fintech", coop_term="Spring 2026", duration_months=6,
                related_courses=["CS 5800", "DS 5220"],
                interview_summary="两轮：先是电话面，问简历和一道概率题；第二轮写一段数据清洗的代码。",
                technical_questions="期望和方差的推导；一道二分查找。", salary_range_usd="$40-45/hr")),
    (TWO, dict(coop_id="coop-dev-analyst-two", **ANALYST, industry="consulting", duration_months=4,
               related_courses=["DS 5220"], technical_questions="写一个按月汇总的 SQL；解释 A/B 测试要多少样本。",
               salary_range_usd="$30-35/hr")),
    (ONE, dict(coop_id="coop-dev-analyst-one", **ANALYST, industry="consulting", duration_months=4,
               related_courses=["AAI 6600"], interview_summary="一轮电话面，问 SQL 和一个分析案例。")),
    (None, dict(coop_id="coop-dev-seed-health", company="Sample Health Inc.", role="Data Science Co-op",
                industry="biotech_health", coop_term="Fall 2025", duration_months=4, related_courses=["DS 5220"],
                interview_summary="一轮行为面加一轮技术面，技术面聊做过的机器学习项目。")),
    (PEER["user_id"], dict(coop_id="coop-dev-backend-peer", **BACKEND, industry="big_tech", duration_months=6,
                           technical_questions="设计一个限流器；一道图上的最短路。")),
    (TWO, dict(coop_id="coop-dev-backend-two", **BACKEND, industry="big_tech", duration_months=6,
               related_courses=["CS 5800"])),
    (None, dict(coop_id="coop-dev-seed-robotics", company="Demo Robotics", role="Software Engineer Co-op",
                industry="startup", coop_term="Summer 2026", duration_months=6)),
)
# The scripted answer, in pieces. 中文：脚本里的回答，分成几块。
ANSWER = ("按合成目录，", "CS 5800 ", "是算法课，", "CS 6140 ", "是机器学习。", "（这是开发用的假回答，", "没有调用模型。）")
PIECE_SECONDS = 0.05  # Between pieces, so the page shows the answer arriving. 中文：块与块之间停一下，页面上看得出在流。
STALL_SECONDS = 35  # Longer than the web front end's 30 s wait. 中文：比前端的 30 秒等得久。
CUT_AFTER_LINES = 3  # dev:cut and dev:no-done stop after meta and two pieces. 中文：meta 和两块以后就停。


class _SignInAccessFilter(logging.Filter):
    """The sign-in page's access line loses its query, as the login address's does in production: it carries the
    state (A26). 中文：假登录页那条访问日志也去掉查询串，和生产里登录地址那条一样：里面有 state（A26）。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5 and isinstance(record.args[2], str):
            path = record.args[2].partition("?")[0]
            if path.rstrip("/") == SIGN_IN_PATH:
                record.args = (*record.args[:2], path, *record.args[3:])
        return True


_SIGN_IN_ACCESS_FILTER = _SignInAccessFilter()


def pinned(settings) -> list[str]:
    """The settings configure() sets: every one that has a default, so a test can put them back.
    中文：configure() 设的设置：凡是有默认值的都设，测试好还原。"""
    return [name for name, field in type(settings).model_fields.items() if not field.is_required()]


def configure(settings, db_path: Path, *, web_port: int = DEV_PORT, answer_feedback: bool = False,
              retention_days: int = 0) -> None:
    """Point the process's settings at the synthetic world. Every setting first goes back to the code's default,
    whatever .env or the environment says (a request limit or a data path there would change what this API does),
    then the few this API needs are set. Only the Gemini key has no default and stays as it is; nothing here calls
    Gemini. `web_port` is the dev server's (--web-port); `answer_feedback` and `retention_days` are
    --answer-feedback and --query-log-retention-days.
    中文：把这个进程的设置指向合成的那一套。每个设置先恢复成代码里的默认值，不管 .env 或环境变量怎么写（那里的限流或
    数据路径会改变这个 API 的行为），再设它需要的几项。只有 Gemini key 没有默认值，保持原样；这里不会调用 Gemini。
    `web_port` 是开发服务器的端口（--web-port）；`answer_feedback`、`retention_days` 是 --answer-feedback 和
    --query-log-retention-days。"""
    fields = type(settings).model_fields
    for name in pinned(settings):
        setattr(settings, name, fields[name].get_default(call_default_factory=True))
    origins = front_ends(web_port)
    settings.sqlite_path = str(db_path)
    settings.web_origins = list(origins)
    settings.session_secret = secrets.token_urlsafe(32)
    settings.google_oauth_client_id = "dev-client-id"
    settings.google_oauth_client_secret = "dev-client-secret"
    settings.google_oauth_redirect_uri = f"{origins[0]}/"
    settings.answer_feedback_enabled = answer_feedback
    settings.query_log_retention_days = retention_days
    # Beside the temporary database; without the file no page has a class schedule (--no-class-schedule).
    # 中文：在临时库旁边；没有这个文件，页面上就没有课表（--no-class-schedule）。
    settings.class_schedule_path = db_path.with_name("class_schedule.json")


def seed_coop(conn) -> None:
    """The Co-op records and their contributors, through production's own code: the accounts are created as a login
    creates them, and the uploads are submitted and approved as the API and a reviewer do, so the review publishes
    each group and credits each contributor once. No count is ever set by hand.
    中文：Co-op 记录和投稿人，都走生产自己的代码：账号照登录那样建，投稿照 API 和审核员那样提交、通过，于是每组由审核公开、
    每个投稿人记功一次。贡献数从不手写。"""
    from db.coop_repository import CoopRepository  # noqa: PLC0415
    from db.coop_submission_repository import CoopSubmissionRepository  # noqa: PLC0415
    from db.user_repository import UserRepository  # noqa: PLC0415
    from schemas.coop import CoopExperience, derive_visibility  # noqa: PLC0415

    users = UserRepository(conn)
    for identity in (ACCOUNTS["dev-one"][1], ACCOUNTS["dev-two"][1], PEER):
        users.upsert_login(user_id=identity["user_id"], email=identity["email"],
                           domain=identity["email"].partition("@")[2].lower(), display_name=identity["name"] or None)
    submissions = CoopSubmissionRepository(conn)
    for contributor, fields in COOP:
        level = derive_visibility(interview_summary=fields.get("interview_summary"),
                                  technical_questions=fields.get("technical_questions"),
                                  salary_range_usd=fields.get("salary_range_usd"))
        if contributor is None:
            CoopRepository(conn).add(CoopExperience(**fields, is_seed_data=True, visibility_level=level))
        else:
            submissions.submit(CoopExperience(**fields, contributor_user_id=contributor, visibility_level=level))
    for contributor, fields in COOP:
        if contributor is not None:
            submissions.review(fields["coop_id"], approve=True, reviewer="dev-api",
                               audit="Synthetic; nothing to redact.", redacted=CoopExperience(**fields))
    # Fixed times a day apart, so the list (newest first) is in the order above on every start.
    # 中文：时间固定、相隔一天，列表（最新的在前）每次启动都是上面的顺序。
    for days, (_, fields) in enumerate(COOP):
        conn.execute("UPDATE coop_experiences SET created_at = datetime('2026-10-20 12:00:00', ?) WHERE coop_id = ?",
                     (f"-{days} days", fields["coop_id"]))


def make_database(db_path: Path) -> None:
    from db.connection import connect  # noqa: PLC0415
    from tests.conftest import seed_minimal_corpus  # noqa: PLC0415
    from tests.support.dev_catalog import seed_catalog  # noqa: PLC0415

    conn = connect(db_path)
    try:
        conn.executescript((ROOT / "db" / "init.sql").read_text(encoding="utf-8"))
        seed_minimal_corpus(conn)
        seed_catalog(conn)
        seed_coop(conn)
        conn.commit()
    finally:
        conn.close()


def exchange(code: str, *, redirect_uri: str | None = None) -> dict:
    """The stand-in for Google's code exchange. 中文：Google 换 code 的替身。"""
    from api.google_oauth import OAuthError  # noqa: PLC0415

    if code in ACCOUNTS:
        return dict(ACCOUNTS[code][1])
    raise OAuthError(reason=REFUSALS[code][1] if code in REFUSALS else "token_exchange_rejected")


def sign_in_page(state: str, redirect_uri: str) -> HTMLResponse:
    """The stand-in for Google's sign-in page: one link per account, plus a wrong state and a cancel. Only the front
    ends' own addresses, the same check as /auth/login-url, so this page sends nobody anywhere else.
    中文：Google 登录页的替身：每个账号一个链接，外加 state 不对和取消。只认前端自己的地址，和 /auth/login-url 一样。"""
    from api.routes.auth import web_redirect_uris  # noqa: PLC0415

    if redirect_uri not in web_redirect_uris():
        return HTMLResponse("Not a web front end address.", status_code=400)

    def link(label: str, **params: str) -> str:
        href = html.escape(f"{redirect_uri}?{urlencode(params)}", quote=True)
        return f'<li><a href="{href}">{html.escape(label)}</a></li>'

    items = [link(label, code=code, state=state) for code, (label, _) in {**ACCOUNTS, **REFUSALS}.items()]
    items.append(link("Synthetic Student, but the state is wrong", code="dev-student", state=WRONG_STATE))
    items.append(link("Cancel (Google sends error=access_denied)", error="access_denied", state=state))
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"referrer\" content=\"no-referrer\">"
            "<title>Fake Google sign-in</title></head><body><h1>Fake Google sign-in (local development)</h1>"
            "<p>Synthetic accounts only. Nothing here reaches Google.</p><ul>" + "".join(items) + "</ul></body></html>")
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def chat_stream(prompt: str) -> Iterator[str]:
    """The stand-in for Gemini's answer stream: the scripted answer, or the failure the question names.
    中文：Gemini 回答流的替身：脚本里的回答，或者问题点名的那种失败。"""
    from llm.gemini_client import GeminiError  # noqa: PLC0415

    if "dev:no-answer" in prompt:
        raise GeminiError("dev: no answer", kind="empty_stream")
    for number, piece in enumerate(ANSWER):
        if number == 2 and "dev:model-error" in prompt:
            raise GeminiError("dev: the model failed", kind="stream_failed")
        time.sleep(STALL_SECONDS if number == 2 and "dev:stall" in prompt else PIECE_SECONDS)
        yield piece


class UsedUp:
    """Today's model calls are used up (batch T). 中文：今天的模型次数已经用完。"""

    def acquire(self, user_id: str | None = None) -> bool:
        return False


async def model_budget(request: Request) -> UsedUp | None:
    """No daily limit, unless the question asks for one (FastAPI has read the body already; this reads its copy).
    中文：没有每日上限，除非问题点名要（FastAPI 已经读过请求体，这里读它留下的那份）。"""
    try:
        query = (await request.json()).get("query")
    except (ValueError, AttributeError):
        return None
    return UsedUp() if isinstance(query, str) and "dev:daily-limit" in query else None


class CutChat:
    """`dev:cut` and `dev:no-done`: a /chat answer that stops after meta and two pieces. dev:no-done ends the response
    there, so the stream has no done; dev:cut sends nothing more and never ends it, so uvicorn closes the connection
    the way an API that died mid-answer would.
    中文：dev:cut 和 dev:no-done：/chat 的回答在 meta 和两块以后就停。dev:no-done 在那儿正常结束响应，流里就没有 done；
    dev:cut 什么都不再发、也不结束响应，uvicorn 就像 API 中途死掉那样断开连接。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["path"] != "/chat":
            await self.app(scope, receive, send)
            return
        messages, body = [], b""
        while True:
            message = await receive()
            messages.append(message)
            body += message.get("body", b"")
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        how = "cut" if b"dev:cut" in body else "no-done" if b"dev:no-done" in body else None

        async def replay():
            return messages.pop(0) if messages else await receive()

        lines = 0

        async def stop_early(message) -> None:
            nonlocal lines
            if lines >= CUT_AFTER_LINES:
                return
            if message["type"] == "http.response.body":
                lines += message.get("body", b"").count(b"\n")
                if lines >= CUT_AFTER_LINES and how == "no-done":
                    message = {**message, "more_body": False}
            await send(message)

        await self.app(scope, replay, stop_early if how else send)


def build_dev_app(db_path: Path, *, base: str, web_port: int = DEV_PORT, answer_feedback: bool = False,
                  retention_days: int = 0, class_schedule: bool = True) -> FastAPI:
    """The real app (create_app) over the synthetic world; `base` is where this API answers, for the sign-in page, and
    `web_port` the dev server's port; `answer_feedback` and `retention_days` as configure() takes them;
    `class_schedule` False writes no class schedule.
    中文：真正的应用（create_app），跑在合成的那一套上；`base` 是这个 API 的地址，给登录页用；`web_port` 是开发服务器
    的端口；`answer_feedback`、`retention_days` 和 configure() 的一样；`class_schedule` 为 False 就不写课表。"""
    from config import settings  # noqa: PLC0415

    # Before anything imports the routes: api/routes/common.py copies rerank_pool_size when it is first imported, and
    # in this API's own process that happens just below (B26). 中文：要在任何东西 import 路由之前：api/routes/common.py
    # 第一次被 import 时就把 rerank_pool_size 拷走了，在这个 API 自己的进程里那就发生在下面几行（B26）。
    configure(settings, db_path, web_port=web_port, answer_feedback=answer_feedback, retention_days=retention_days)

    import api.google_oauth  # noqa: PLC0415
    from api.dependencies import (  # noqa: PLC0415
        get_chat_stream_fn,
        get_hyde_rescue_fn,
        get_model_budget,
        get_oauth_exchange_fn,
    )
    from api.logging import configure_logging  # noqa: PLC0415
    from api.main import create_app  # noqa: PLC0415
    from db.connection import connect  # noqa: PLC0415
    from db.repository import CourseRepository  # noqa: PLC0415
    from rag.hybrid import BM25Corpus  # noqa: PLC0415
    from rag.index import FaissIndex  # noqa: PLC0415
    from tests.conftest import FixtureEmbedder, FixtureReranker  # noqa: PLC0415
    from tests.support import dev_catalog  # noqa: PLC0415

    # The API's own logging, which production sets up at startup (skipped here): uvicorn's access log loses the login
    # address's query and names course reads by their template (R2a). The sign-in page's line, which production never
    # has, loses its query here (A26). 中文：生产在启动时装上的 API 日志（这里不跑启动）：uvicorn 的访问日志去掉登录地址的
    # 查询串，课程读取只记路径模板（R2a）；生产里没有的假登录页那条，在这里去掉查询串（A26）。
    configure_logging()
    logging.getLogger("uvicorn.access").addFilter(_SIGN_IN_ACCESS_FILTER)
    make_database(db_path)
    if class_schedule:
        settings.class_schedule_path.write_text(dev_catalog.class_schedule().model_dump_json(exclude_none=True),
                                                encoding="utf-8")

    def authorize_url(*, state_token: str = "", redirect_uri: str | None = None) -> str:
        query = urlencode({"state": state_token, "redirect_uri": redirect_uri or settings.google_oauth_redirect_uri})
        return f"{base}{SIGN_IN_PATH}?{query}"

    # /auth/login-url looks the function up on every call. 中文：/auth/login-url 每次调用时才取这个函数。
    api.google_oauth.authorize_url = authorize_url
    app = create_app(run_startup=False)
    app.dependency_overrides[get_oauth_exchange_fn] = lambda: exchange
    app.add_api_route(SIGN_IN_PATH, sign_in_page, methods=["GET"], include_in_schema=False)
    # No question reaches a model: the answer is scripted, and HyDE's rescue (Gemini rewriting the question) is off.
    # 中文：没有问题会到模型那里：回答按脚本来，HyDE 的补救（让 Gemini 改写问题）关掉。
    app.dependency_overrides[get_chat_stream_fn] = lambda: chat_stream
    app.dependency_overrides[get_hyde_rescue_fn] = lambda: None
    app.dependency_overrides[get_model_budget] = model_budget
    app.add_middleware(CutChat)

    conn = connect(db_path)
    try:
        embedder = FixtureEmbedder()
        index = FaissIndex()
        indexed = CourseRepository(conn).list_by_status("indexed")
        index.add(embedder.encode([f"raw_{c.course_id}" for c in indexed]), [c.course_id for c in indexed])
        app.state.bm25_corpus = BM25Corpus.from_db(conn)
    finally:
        conn.close()
    app.state.embedder = embedder
    app.state.faiss_index = index
    app.state.reranker = FixtureReranker()
    app.state.ready = True
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local API for the web front end (synthetic data, fake Google).")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--web-port", type=int, default=DEV_PORT,
                        help="the dev server's port, as web/'s VITE_DEV_PORT (default 5173)")
    parser.add_argument("--answer-feedback", action="store_true",
                        help="answer feedback on, as production has it (default off)")
    parser.add_argument("--query-log-retention-days", type=int, default=0, metavar="N",
                        help="the query log's days, as QUERY_LOG_RETENTION_DAYS (production 90; default 0, off)")
    parser.add_argument("--no-class-schedule", action="store_true",
                        help="no class schedule, as a site without the file (default: a made-up one)")
    args = parser.parse_args(argv)
    # The range web/'s devPort takes; never the preview's port or this API's own. 中文：和 web/ 的 devPort 同一个范围；
    # 不能是 preview 的端口，也不能是这个 API 自己的。
    if not 1024 <= args.web_port <= 65535 or args.web_port in (PREVIEW_PORT, args.port):
        parser.error(f"--web-port must be a port from 1024 to 65535, other than {PREVIEW_PORT} and --port.")
    # The range the setting takes (config/settings.py), checked here as assigning it is not. 中文：设置本身的范围
    # （config/settings.py）；直接赋值不会检查，所以在这里查。
    if not 0 <= args.query_log_retention_days <= 3650:
        parser.error("--query-log-retention-days must be from 0 to 3650.")
    import uvicorn  # noqa: PLC0415

    def terminate(signum: int, _frame: FrameType | None) -> None:
        raise SystemExit(128 + signum)

    with ExitStack() as stack:
        # Uvicorn replays SIGTERM after shutdown. Let Python unwind and remove the temporary database.
        # 中文：Uvicorn 关停后会重发 SIGTERM，让 Python 正常退出上下文，清理临时数据库。
        if os.name == "posix":
            previous = signal.signal(signal.SIGTERM, terminate)
            stack.callback(signal.signal, signal.SIGTERM, previous)
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="nc-dev-api-"))
        base = f"http://{HOST}:{args.port}"
        app = build_dev_app(Path(directory) / "dev.sqlite3", base=base, web_port=args.web_port,
                            answer_feedback=args.answer_feedback, retention_days=args.query_log_retention_days,
                            class_schedule=not args.no_class_schedule)
        print(f"Dev API on {base} for {', '.join(front_ends(args.web_port))}. Synthetic data; fake Google at "
              f"{base}{SIGN_IN_PATH}. Answer feedback {'on' if args.answer_feedback else 'off'}, query log "
              f"{args.query_log_retention_days} days. Class schedule {'off' if args.no_class_schedule else 'on'}.")
        uvicorn.run(app, host=HOST, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
