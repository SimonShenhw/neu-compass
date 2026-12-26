"""R2b: the local dev API (tests/support/dev_api.py) logs a browser in and out through its fake Google, and production
code never imports it. Synthetic data only.

中文：R2b：本机开发用的 API 能通过假的 Google 登录、登出，生产代码从不 import 它。只用合成数据。"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import tomllib
from html import unescape
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anyio
import pytest
from fastapi.testclient import TestClient

import api.dependencies
import api.google_oauth
from api.privacy_text import capture_notice
from api.session_cookie import COOKIE_NAME
from config import settings
from tests.support import dev_api, dev_catalog

ROOT = Path(__file__).resolve().parent.parent
FRONT_END = dev_api.FRONT_ENDS[0]
WRITE = {"Origin": FRONT_END, "X-NEU-Compass": "1"}
STATE = "dev-test-state-0123456789abcdef0123"


@pytest.fixture()
def settings_back(monkeypatch):
    # Everything the dev API changes in this process goes back after the test. 中文：测试完把改动都还原。
    for name in dev_api.pinned(settings):
        monkeypatch.setattr(settings, name, getattr(settings, name))
    monkeypatch.setattr(api.google_oauth, "authorize_url", api.google_oauth.authorize_url)


@pytest.fixture()
def client(tmp_path, settings_back):
    app = dev_api.build_dev_app(tmp_path / "dev.sqlite3", base="https://dev-api.test")
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def sign_in_links(client, front_end=FRONT_END):
    url = client.get("/auth/login-url", params={"state": STATE, "redirect_uri": f"{front_end}/"}).json()["url"]
    page = urlparse(url)
    assert f"{page.scheme}://{page.netloc}{page.path}" == "https://dev-api.test/__dev/google"
    response = client.get(f"{page.path}?{page.query}")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return [unescape(href) for href in re.findall(r'href="([^"]+)"', response.text)]


def code_and_state(link):
    query = parse_qs(urlparse(link).query)
    return query.get("code", [None])[0], query["state"][0]


def test_the_fake_google_brings_the_browser_back_to_the_front_end(client):
    links = sign_in_links(client)
    assert all(link.startswith(f"{FRONT_END}/?") for link in links)
    codes = [code_and_state(link) for link in links]
    named = [*dev_api.ACCOUNTS, *dev_api.REFUSALS]
    assert len(links) == len(named) + 2
    assert codes[:len(named)] == [(code, STATE) for code in named]
    assert codes[len(named)] == ("dev-student", dev_api.WRONG_STATE)
    assert parse_qs(urlparse(links[-1]).query) == {"error": ["access_denied"], "state": [STATE]}


def test_a_preview_build_comes_back_to_its_own_port(client):
    preview = dev_api.FRONT_ENDS[1]
    assert all(link.startswith(f"{preview}/?") for link in sign_in_links(client, preview))


def test_a_restart_logs_everyone_out(client):
    client.post("/auth/callback", headers=WRITE,
                json={"code": "dev-student", "session": "cookie", "redirect_uri": f"{FRONT_END}/"})
    assert client.get("/auth/me").status_code == 200
    first = settings.session_secret
    dev_api.configure(settings, Path(settings.sqlite_path))
    assert settings.session_secret != first and len(settings.session_secret) >= 32
    assert client.get("/auth/me").status_code == 401


def test_settings_start_from_the_codes_defaults(settings_back, tmp_path):
    """Whatever .env or the environment says (a request limit, a log level) changes nothing here; only the Gemini key,
    which has no default, is left alone. 中文：.env 或环境变量（限流、日志级别）在这里都不起作用；只有没有默认值的
    Gemini key 不动。"""
    fields = type(settings).model_fields
    settings.request_guard_enabled = True
    settings.log_level = "DEBUG"
    dev_api.configure(settings, tmp_path / "dev.sqlite3")
    assert settings.request_guard_enabled is fields["request_guard_enabled"].default is False
    assert settings.log_level == fields["log_level"].default != "DEBUG"
    assert set(fields) - set(dev_api.pinned(settings)) == {"gemini_api_key"}


def test_a_setting_the_routes_copy_on_import_starts_from_its_default_too(tmp_path):
    """api/routes/common.py copies rerank_pool_size when it is first imported, which in the dev API's own process
    happens inside build_dev_app; a fresh process shows whether the reset came first (B26). 中文：api/routes/common.py
    第一次被 import 时就拷走 rerank_pool_size，在开发 API 自己的进程里这发生在 build_dev_app 里面；新开一个进程才看得出复位
    是不是在它之前（B26）。"""
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from tests.support import dev_api\n"
        "dev_api.build_dev_app(Path(sys.argv[1]), base='https://dev-api.test')\n"
        "import api.routes.chat, api.routes.common, api.routes.search\n"
        "from config import settings\n"
        "field = type(settings).model_fields['rerank_pool_size']\n"
        "print('pool', field.get_default(call_default_factory=True), api.routes.common.RERANK_POOL_SIZE,\n"
        "      api.routes.chat.RERANK_POOL_SIZE, api.routes.search.RERANK_POOL_SIZE)\n"
    )
    done = subprocess.run([sys.executable, "-c", script, str(tmp_path / "dev.sqlite3")], cwd=ROOT,
                          env={**os.environ, "RERANK_POOL_SIZE": "3"}, capture_output=True, text=True, timeout=300,
                          check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    # Log lines may share stdout; the answer is the line the script printed. 中文：日志也可能写到 stdout，只看脚本打的那行。
    [line] = [line for line in done.stdout.splitlines() if line.startswith("pool ")]
    default, *copies = line.split()[1:]
    assert default != "3" and copies == [default] * 3


def test_the_access_log_is_filtered_as_in_production(settings_back, tmp_path):
    access = logging.getLogger("uvicorn.access")
    for installed in list(access.filters):  # Whatever an earlier test installed. 中文：之前的测试装上的。
        access.removeFilter(installed)
    dev_api.build_dev_app(tmp_path / "dev.sqlite3", base="https://dev-api.test")
    # The login address (production's filter) and the sign-in page Google is replaced by (the dev API's own) both
    # carry the state. 中文：登录地址（生产的过滤器）和代替 Google 的登录页（开发 API 自己的）都带着 state。
    for target, kept in ((f"/auth/login-url?state={STATE}", "/auth/login-url"),
                         (f"/__dev/google?state={STATE}&redirect_uri=x", "/__dev/google")):
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, '%s - "%s %s HTTP/%s" %d',
                                   ("127.0.0.1:50000", "GET", target, "1.1", 200), None)
        assert access.filter(record)
        assert STATE not in record.getMessage() and f"GET {kept} HTTP" in record.getMessage()


def test_the_dev_api_listens_on_this_machine_only(settings_back, monkeypatch, capsys):
    import uvicorn  # noqa: PLC0415

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append(options))
    assert dev_api.main(["--port", "8123"]) == 0
    assert calls == [{"host": "127.0.0.1", "port": 8123, "log_level": "info"}]
    assert "http://127.0.0.1:8123" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX SIGTERM delivery")
def test_sigterm_removes_the_dev_api_directory(tmp_path):
    with socket.socket() as sock:
        sock.bind((dev_api.HOST, 0))
        port = sock.getsockname()[1]

    with subprocess.Popen(
        [sys.executable, "-m", "tests.support.dev_api", "--port", str(port)],
        cwd=ROOT, env={**os.environ, "TMPDIR": str(tmp_path)},
    ) as server:
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                assert server.poll() is None, "Dev API exited before serving"
                connection = HTTPConnection(dev_api.HOST, port, timeout=1)
                try:
                    connection.request("GET", "/health")
                    with connection.getresponse() as response:
                        assert response.status == 200
                        break
                except (OSError, HTTPException):  # Not listening yet, or slow on a busy machine.
                    time.sleep(0.05)
                finally:
                    connection.close()
            else:
                pytest.fail("Dev API did not start in time")

            assert list(tmp_path.glob("nc-dev-api-*"))
            server.send_signal(signal.SIGTERM)
            status = server.wait(timeout=10)
            assert not list(tmp_path.glob("nc-dev-api-*"))
            assert status == 128 + signal.SIGTERM
        finally:
            if server.poll() is None:
                server.kill()


def test_the_front_ends_are_the_dev_server_and_the_preview():
    """The ports of web/src/api/apiBase.ts, which web/vite.config.ts serves on, on 127.0.0.1 and never localhost: one
    host name keeps the page and this API one site for the browser. 中文：web/src/api/apiBase.ts 的端口，也就是
    web/vite.config.ts 用的那两个，用 127.0.0.1、不用 localhost：同一个主机名，浏览器才把页面和这个 API 算作同一个站点。"""
    base = (ROOT / "web" / "src" / "api" / "apiBase.ts").read_text(encoding="utf-8")
    port = {name: int(re.search(rf"export const {name} = (\d+);", base).group(1))
            for name in ("DEV_PORT", "PREVIEW_PORT")}
    config = (ROOT / "web" / "vite.config.ts").read_text(encoding="utf-8")
    assert "const port = devPort(VITE_DEV_PORT);" in config
    assert "server: { host: '127.0.0.1', port, strictPort: true }" in config
    assert "preview: { host: '127.0.0.1', port: PREVIEW_PORT, strictPort: true }" in config
    assert (dev_api.DEV_PORT, dev_api.PREVIEW_PORT) == (port["DEV_PORT"], port["PREVIEW_PORT"])
    assert dev_api.FRONT_ENDS == (f"http://127.0.0.1:{port['DEV_PORT']}", f"http://127.0.0.1:{port['PREVIEW_PORT']}")
    assert dev_api.HOST == "127.0.0.1"


def test_a_dev_server_on_another_port_is_the_one_let_in_and_signed_in_back_to(settings_back, tmp_path):
    """--web-port (R3e): the dev server's port when 5173 cannot be used. 中文：5173 用不了时开发服务器的端口。"""
    app = dev_api.build_dev_app(tmp_path / "dev.sqlite3", base="https://dev-api.test", web_port=5300)
    assert settings.web_origins == ["http://127.0.0.1:5300", dev_api.FRONT_ENDS[1]]
    assert settings.google_oauth_redirect_uri == "http://127.0.0.1:5300/"
    with TestClient(app, base_url="https://testserver") as client:
        links = sign_in_links(client, "http://127.0.0.1:5300")
        assert all(link.startswith("http://127.0.0.1:5300/?") for link in links)
        refused = client.get("/auth/login-url", params={"state": STATE, "redirect_uri": f"{FRONT_END}/"})
        assert refused.status_code == 422


@pytest.mark.parametrize("port", ["5300", "1024", "65535"])
def test_the_web_port_is_passed_on(port, settings_back, monkeypatch, capsys):
    # Both ends of the range are ports the dev server may have (review B32).
    import uvicorn  # noqa: PLC0415

    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    assert dev_api.main(["--port", "8123", "--web-port", port]) == 0
    assert settings.web_origins[0] == f"http://127.0.0.1:{port}"
    assert f"http://127.0.0.1:{port}" in capsys.readouterr().out


@pytest.mark.parametrize("port", ["1023", "65536", "4173", "8123"])
def test_a_web_port_the_dev_server_cannot_have_is_refused(port, monkeypatch, capsys):
    # Were one let through, main would start a real server and the test would hang instead of failing (review B32).
    import uvicorn  # noqa: PLC0415

    def started(app, **options):
        raise AssertionError(f"--web-port {port} was let through")

    monkeypatch.setattr(uvicorn, "run", started)
    with pytest.raises(SystemExit) as refused:
        dev_api.main(["--port", "8123", "--web-port", port])
    assert refused.value.code == 2 and "--web-port" in capsys.readouterr().err


def test_answer_feedback_and_the_query_log_can_be_as_production_has_them(settings_back, tmp_path):
    """--answer-feedback and --query-log-retention-days (R6): the opt-in, its notice and the votes, as production's
    compose has them, for the web front end's end-to-end tests. 中文：和生产的 compose 一样打开回答反馈、设查询日志的
    天数，给新前端的端到端测试用（R6）。"""
    app = dev_api.build_dev_app(tmp_path / "dev.sqlite3", base="https://dev-api.test", answer_feedback=True,
                                retention_days=90)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/config").json() == {"answer_feedback_enabled": True, "login_available": True}
        assert client.get("/privacy").json()["capture_notice"] == capture_notice(90)


@pytest.mark.parametrize("days", ["0", "90", "3650"])
def test_answer_feedback_and_the_days_are_passed_on(days, settings_back, monkeypatch, capsys):
    import uvicorn  # noqa: PLC0415

    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    assert dev_api.main(["--port", "8123", "--answer-feedback", "--query-log-retention-days", days]) == 0
    assert settings.answer_feedback_enabled is True and settings.query_log_retention_days == int(days)
    assert f"Answer feedback on, query log {days} days." in capsys.readouterr().out


def test_without_them_answer_feedback_is_off_and_the_log_keeps_no_days(settings_back, monkeypatch, capsys):
    # Whatever the process had before, as for every other setting. 中文：不管进程里原来是什么，和别的设置一样。
    import uvicorn  # noqa: PLC0415

    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    settings.answer_feedback_enabled = True
    settings.query_log_retention_days = 30
    assert dev_api.main(["--port", "8123"]) == 0
    assert settings.answer_feedback_enabled is False and settings.query_log_retention_days == 0
    assert "Answer feedback off, query log 0 days." in capsys.readouterr().out


@pytest.mark.parametrize("days", ["-1", "3651"])
def test_days_the_setting_cannot_have_are_refused(days, monkeypatch, capsys):
    """The setting's own range (config/settings.py), which assigning it does not check. 中文：设置本身的范围；直接
    赋值不会检查。"""
    import uvicorn  # noqa: PLC0415

    bounds = {type(rule).__name__: rule for rule in type(settings).model_fields["query_log_retention_days"].metadata}
    assert (bounds["Ge"].ge, bounds["Le"].le) == (0, 3650)

    def started(app, **options):
        raise AssertionError(f"--query-log-retention-days {days} was let through")

    monkeypatch.setattr(uvicorn, "run", started)
    with pytest.raises(SystemExit) as refused:
        dev_api.main(["--port", "8123", "--query-log-retention-days", days])
    assert refused.value.code == 2
    assert "--query-log-retention-days must be from 0 to 3650." in capsys.readouterr().err


def test_build_dev_app_and_configure_without_the_two_are_off_with_no_days(settings_back, tmp_path):
    """As the tests call them, without the two: off and 0, whatever the process had, as main() without the flags
    (review B35). 中文：测试里直接调用、不给这两个参数时也是关、0，不管进程里原来是什么，和 main() 不带参数一样。"""
    settings.answer_feedback_enabled = True
    settings.query_log_retention_days = 30
    dev_api.configure(settings, tmp_path / "configured.sqlite3")
    assert settings.answer_feedback_enabled is False and settings.query_log_retention_days == 0
    settings.answer_feedback_enabled = True
    settings.query_log_retention_days = 30
    dev_api.build_dev_app(tmp_path / "built.sqlite3", base="https://dev-api.test")
    assert settings.answer_feedback_enabled is False and settings.query_log_retention_days == 0


def test_the_pages_have_a_made_up_class_schedule_of_the_catalogs_own_courses(client):
    """One of each thing the pages can show (tests/support/dev_catalog.py). 中文：页面能显示的各有一个。"""
    known = {row[1] for row in dev_catalog.COURSES} | {"AAI 6600", "CS 5800", "DS 5220"}
    schedule = dev_catalog.class_schedule()
    assert set(schedule.courses) == known - {"CS 5001", "CS 5008", "PJM 5900"} | {"CS 5990"}
    pages = {code: client.get(f"/course/c-{code.lower().replace(' ', '-')}").json()["class_schedule"] for code in known}
    assert {page["term"]["season"] + str(page["term"]["year"]) for page in pages.values()} == {"spring2027"}
    sections = {code: page["sections"] for code, page in pages.items()}
    assert [section["count"] for section in sections["CS 5800"]] == [3, 1, 1, 1]
    # A course's own name is never repeated on its classes. 中文：班的题目和课名一样时不重复。
    assert {code for code, items in sections.items() if any(item["title"] for item in items)} == {"CS 7800"}
    assert sections["CS 6140"][0]["ends_on"] == "2027-03-02" and sections["CS 6220"][0]["meetings"][0]["dates"] == 8
    assert sections["AAI 5025"][0]["meetings"] == [] and len(sections["CS 5010"][0]["meetings"]) == 2
    assert sections["CS 7990"] == [] and pages["CS 7990"]["arranged"] == 4
    assert sections["CS 5200"] == [] and pages["CS 5200"]["past"] and not pages["PJM 5900"]["past"]
    # The plans' open list ("any DS course") has something to show too. 中文：方案里开放的候选也有东西可看。
    assert client.get("/programs/cs-ms").json()["class_schedule"]["courses"]["DS 5110"]["boston"] == 1
    # And a course only the schedule has. 中文：还有一门只有课表上有的课。
    only = client.get("/resolve/course", params={"ref": "CS-5990"}).json()
    assert only["matches"] == [] and len(only["scheduled"]["class_schedule"]["sections"]) == 1


@pytest.mark.parametrize(("flags", "printed"), [
    ([], "Class schedule on."), (["--no-class-schedule"], "Class schedule off."),
])
def test_the_class_schedule_can_be_left_out(flags, printed, settings_back, monkeypatch, capsys):
    import uvicorn  # noqa: PLC0415

    seen = []

    def ask(app, **options):  # While the temporary folder is there. 中文：趁临时文件夹还在。
        with TestClient(app, base_url="https://testserver") as client:
            seen.extend(client.get(url).json()["class_schedule"] for url in ("/course/c-cs-5800", "/programs/cs-ms"))
        seen.append(settings.class_schedule_path.parent == Path(settings.sqlite_path).parent)

    monkeypatch.setattr(uvicorn, "run", ask)
    settings.class_schedule_path = Path("elsewhere.json")  # Whatever the process had. 中文：不管进程里原来是什么。
    assert dev_api.main(["--port", "8123", *flags]) == 0
    assert [bool(item) for item in seen] == [not flags, not flags, True] and printed in capsys.readouterr().out


def test_a_code_the_sign_in_page_never_gave_is_refused_as_google_would():
    with pytest.raises(api.google_oauth.OAuthError) as refused:
        dev_api.exchange("not-a-dev-code")
    assert refused.value.reason == "token_exchange_rejected"


def test_logging_in_and_out_with_the_cookie(client):
    response = client.post("/auth/callback", headers=WRITE,
                           json={"code": "dev-student", "session": "cookie", "redirect_uri": f"{FRONT_END}/"})
    assert response.status_code == 200 and response.json()["email"] == "synthetic.student@husky.neu.edu"
    assert client.cookies.get(COOKIE_NAME)
    me = client.get("/auth/me")
    assert me.status_code == 200 and me.json()["display_name"] == "Synthetic Student"
    assert client.post("/auth/logout", headers=WRITE).status_code == 204
    assert client.get("/auth/me").status_code == 401


@pytest.mark.parametrize("code", list(dev_api.REFUSALS))
def test_the_refused_codes_say_why(client, code):
    response = client.post("/auth/callback", headers=WRITE,
                           json={"code": code, "session": "cookie", "redirect_uri": f"{FRONT_END}/"})
    assert response.status_code == 401 and response.json()["reason"] == dev_api.REFUSALS[code][1]


def test_the_sign_in_page_sends_nobody_elsewhere_and_escapes_what_it_echoes(client):
    response = client.get("/__dev/google", params={"state": STATE, "redirect_uri": "https://evil.test/"})
    assert response.status_code == 400 and "evil" not in response.text
    response = client.get("/__dev/google", params={"state": '"><script>x</script>', "redirect_uri": f"{FRONT_END}/"})
    assert response.status_code == 200 and "<script>" not in response.text


def test_the_front_end_reads_the_courses_and_the_config(client):
    assert client.get("/config").json() == {"answer_feedback_enabled": False, "login_available": True}
    assert client.get("/course/c-cs-5800").json()["primary_code"] == "CS 5800"


def log_in(client, code):
    response = client.post("/auth/callback", headers=WRITE,
                           json={"code": code, "session": "cookie", "redirect_uri": f"{FRONT_END}/"})
    assert response.status_code == 200
    return response.json()


def coop_list(client):
    response = client.get("/coop")
    assert response.status_code == 200
    return response.json()


# The tier each detail needs (api/routes/coop.py). 中文：每个细节字段要几级（api/routes/coop.py）。
TIERS = {"interview_summary": 1, "technical_questions": 1, "salary_range_usd": 2}


def test_the_co_op_list_has_every_tier_in_a_fixed_order_and_a_guest_sees_no_details(client):
    """R5d: the browser acceptance needs locked fields at every tier. 中文：浏览器验收要看到每一级都有锁住的字段。"""
    rows = coop_list(client)
    assert [row["coop_id"] for row in rows] == [fields["coop_id"] for _, fields in dev_api.COOP]
    assert [row["visibility_level"] for row in rows] == [2, 2, 1, 1, 1, 0, 0]
    assert all(row[name] is None for row in rows for name in TIERS)


@pytest.mark.parametrize(("code", "count"), [("dev-student", 0), ("dev-one", 1), ("dev-two", 2)])
def test_each_account_sees_what_its_credited_contributions_unlock(client, code, count):
    assert log_in(client, code)["contribution_count"] == count
    assert client.get("/auth/me").json()["contribution_count"] == count
    experiences = {fields["coop_id"]: fields for _, fields in dev_api.COOP}
    for row in coop_list(client):
        for name, tier in TIERS.items():
            assert row[name] == (experiences[row["coop_id"]].get(name) if count >= tier else None), (row, name)


def test_the_counts_were_credited_by_the_real_review_never_written_by_hand(client):
    conn = sqlite3.connect(settings.sqlite_path)
    try:
        credits = dict(conn.execute("SELECT user_id, count(*) FROM coop_contribution_credits GROUP BY user_id"))
        counts = dict(conn.execute("SELECT user_id, contribution_count FROM users"))
        statuses = {status for (status,) in conn.execute("SELECT review_status FROM coop_submissions")}
    finally:
        conn.close()
    assert credits == counts == {dev_api.ONE: 1, dev_api.TWO: 2, dev_api.PEER["user_id"]: 1}
    assert statuses == {"published"}


def test_deleting_an_account_runs_for_real_and_withdraws_the_groups_it_helped_publish(client):
    log_in(client, "dev-two")
    response = client.post("/auth/delete-account", headers=WRITE, json={"confirm": "delete"})
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "published_experiences": 2, "unlocks_of_those": 0, "own_unlocks": 0,
                               "submissions": 2, "credits": 2, "planned_courses": 0, "withdrawn_from_groups": 2}
    assert client.get("/auth/me").status_code == 401
    # Both groups are left with one contributor, so only the seeds stay public. 中文：两组都只剩一个投稿人，只剩种子公开。
    seeds = [fields["coop_id"] for contributor, fields in dev_api.COOP if contributor is None]
    assert [row["coop_id"] for row in coop_list(client)] == seeds
    # No credit is taken back from the others. 中文：别人的记功不收回。
    assert log_in(client, "dev-one")["contribution_count"] == 1


def ask(client, query):
    response = client.post("/chat", json={"query": query, "k": 5, "allow_feedback_capture": False})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def test_the_catalog_has_programs_to_start_with_and_plans_to_ask_under(client):
    """R3e's synthetic catalog (tests/support/dev_catalog.py). 中文：R3e 的合成目录。"""
    assert [row["program_id"] for row in client.get("/programs").json()] == ["aai-ms", "cs-ms", "ds-ms", "pjm-ms"]
    first = {program: [(course["primary_code"], course["requirement_type"]) for group in body["semesters"]
                       if group["semester"] == 1 for course in group["courses"]]
             for program in ("aai-ms", "cs-ms", "ds-ms") for body in [client.get(f"/programs/{program}").json()]}
    assert first == {"aai-ms": [("AAI 5025", "elective_pool"), ("AAI 6600", "foundation"), ("CS 5100", "core")],
                     "cs-ms": [("CS 5010", "core"), ("CS 5800", "core")], "ds-ms": [("DS 5110", "elective_pool")]}
    cs = client.get("/programs/cs-ms").json()
    assert cs["plan_schema_available"] is True
    assert {plan["plan_id"]: plan["review_status"] for plan in cs["plans"]} == {
        "cs-ms-boston-2026-2027-standard": "source_checked", "cs-ms-boston-2026-2027-align": "source_checked",
        "cs-ms-boston-2026-2027-bridge": "draft", "cs-ms-boston-2025-2026-standard": "source_checked"}
    assert set(cs["plan_revisions"]) == {plan["plan_id"] for plan in cs["plans"]}
    # ds-ms's one plan is the one with a concentration (review B32). 中文：ds-ms 唯一的方案带 concentration。
    ds = client.get("/programs/ds-ms").json()
    assert [(plan["plan_id"], plan["concentration"], plan["review_status"]) for plan in ds["plans"]] == [
        ("ds-ms-boston-2026-2027-standard-ai", "Synthetic AI concentration", "source_checked")]


def plan_question(client, plan_id, *, revision=None):
    body = client.get("/programs/cs-ms").json()
    plan = next(plan for plan in body["plans"] if plan["plan_id"] == plan_id)
    selection = {key: plan[key] for key in ("program_id", "plan_id", "campus", "catalog_year", "pathway",
                                            "concentration")}
    selection["plan_content_sha256"] = revision or body["plan_revisions"][plan_id]
    return client.post("/chat", json={"query": "CS 6140 讲什么？", "k": 10, "allow_feedback_capture": False,
                                      "program_id": "cs-ms", "plan": selection})


def test_a_question_goes_with_a_checked_plan_and_never_with_a_draft_or_an_old_version(client, monkeypatch):
    monkeypatch.setattr(dev_api, "PIECE_SECONDS", 0)
    answered = plan_question(client, "cs-ms-boston-2026-2027-align")
    assert answered.status_code == 200
    meta = json.loads(answered.text.splitlines()[0])
    assert meta["type"] == "meta" and meta["results"][0]["primary_code"] == "CS 6140"
    draft = plan_question(client, "cs-ms-boston-2026-2027-bridge")
    assert draft.status_code == 409 and draft.json()["reason"] == "plan_draft"
    stale = plan_question(client, "cs-ms-boston-2026-2027-align", revision="f" * 64)
    assert stale.status_code == 409 and stale.json()["reason"] == "plan_stale"


def test_a_nickname_names_two_courses_and_a_course_has_its_catalog_requisites(client):
    matches = client.get("/resolve/course", params={"ref": "ML"}).json()["matches"]
    assert sorted(match["course_id"] for match in matches) == ["c-cs-6140", "c-ds-5220"]
    ml = client.get("/course/c-cs-6140").json()
    assert sorted(document["catalog_year"] for document in ml["course_requisites"]["documents"]) == [
        "2025-2026", "2026-2027"]
    # And everything else a course page shows. 中文：课程页能显示的别的东西也都有。
    assert (ml["credits"], ml["workload_hours_per_week"], len(ml["grading_components"])) == (4, 7.5, 4)
    assert ml["ai_policy"]["disclosure_required"] is True and len(ml["evidence_snippets"]) == 4
    assert ml["answer_evidence"]["catalog"]["description"].startswith("Covers supervised learning")
    flat = client.get("/course/c-cs-7800").json()
    assert flat["course_requisites"]["documents"] == []
    assert [(edge["primary_code"], edge["requirement"]) for edge in flat["prerequisites"]] == [
        ("CS 5100", "recommended"), ("CS 5800", "required"), ("CS 6140", "concurrent")]


def test_a_question_gets_the_scripted_answer_and_never_a_model(client, monkeypatch):
    def no_model(*_args, **_kwargs):
        raise AssertionError("a model was called")

    monkeypatch.setattr(dev_api, "PIECE_SECONDS", 0)
    monkeypatch.setattr(settings, "hyde_rescue", True)
    monkeypatch.setattr(api.dependencies, "generate_text_stream", no_model)
    monkeypatch.setattr("rag.hyde.rescue_expand", no_model)
    events = ask(client, "CS 5800 讲什么？")
    assert [event["type"] for event in events] == ["meta", *["token"] * len(dev_api.ANSWER), "done"]
    assert "".join(event["text"] for event in events[1:-1]) == "".join(dev_api.ANSWER)
    overrides = client.app.dependency_overrides
    assert overrides[api.dependencies.get_hyde_rescue_fn]() is None
    assert overrides[api.dependencies.get_chat_stream_fn]() is dev_api.chat_stream


@pytest.mark.parametrize(("word", "types", "error_type"), [
    ("dev:model-error", ["meta", "token", "token", "error", "done"], "upstream_error"),
    ("dev:no-answer", ["meta", "error", "done"], "no_answer"),
    ("dev:daily-limit", ["meta", "error", "done"], "daily_limit"),
])
def test_a_question_can_ask_for_a_failure(client, monkeypatch, word, types, error_type):
    monkeypatch.setattr(dev_api, "PIECE_SECONDS", 0)
    events = ask(client, f"CS 5800 {word}")
    assert [event["type"] for event in events] == types
    assert events[-2]["error_type"] == error_type


def test_a_question_can_ask_for_a_stream_without_done(client, monkeypatch):
    monkeypatch.setattr(dev_api, "PIECE_SECONDS", 0)
    assert [event["type"] for event in ask(client, "CS 5800 dev:no-done")] == ["meta", "token", "token"]


@pytest.mark.parametrize(("word", "ends"), [("dev:cut", False), ("dev:no-done", True)])
def test_a_cut_never_ends_the_response_and_no_done_ends_it_early(word, ends):
    async def five_lines(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for number in range(5):
            await send({"type": "http.response.body", "body": f"{number}\n".encode(), "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    sent = []

    async def receive():
        return {"type": "http.request", "body": json.dumps({"query": f"x {word}"}).encode(), "more_body": False}

    async def send(message):
        sent.append(message)

    anyio.run(dev_api.CutChat(five_lines), {"type": "http", "path": "/chat"}, receive, send)
    bodies = [message for message in sent if message["type"] == "http.response.body"]
    assert b"".join(message["body"] for message in bodies) == b"0\n1\n2\n"
    assert bodies[-1]["more_body"] is not ends


def test_a_stall_is_longer_than_the_front_end_waits(monkeypatch):
    slept = []
    monkeypatch.setattr(dev_api.time, "sleep", slept.append)
    assert list(dev_api.chat_stream("x dev:stall")) == list(dev_api.ANSWER)
    assert slept[2] == dev_api.STALL_SECONDS > 30
    assert slept[:2] + slept[3:] == [dev_api.PIECE_SECONDS] * (len(dev_api.ANSWER) - 1)


def imported_names(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):  # `from tests import support` counts as tests.support. 中文：也算。
            yield from (f"{node.module or ''}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)


def test_production_code_never_imports_the_dev_api():
    """What is deployed (the wheel's packages, read from pyproject.toml) imports nothing from tests; the tools in
    scripts/ may use test helpers, never the dev API. 中文：部署的代码（wheel 里的包，从 pyproject.toml 读）不 import
    tests 里的任何东西；scripts/ 里的工具可以用测试的辅助函数，但不碰开发用的 API。"""
    wheel = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    packages = wheel["wheel"]["packages"]
    assert {"api", "scrapers"} <= set(packages) and "app" not in packages  # app/ went in R8. 中文：R8 删了 app/。
    for package in packages:
        for path in (ROOT / package).rglob("*.py"):
            assert not any(name.startswith("tests") for name in imported_names(path)), path
    for path in (ROOT / "scripts").rglob("*.py"):
        assert not any(name.startswith("tests.support") for name in imported_names(path)), path
