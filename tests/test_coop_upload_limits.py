"""POST /coop caps company and role at 200 characters, coop_term at 40, and related_courses at 20 entries of 32
characters each, counted after leading and trailing whitespace is stripped. Only the upload body is capped: a stored
row longer than the caps still lists through GET /coop.

中文：POST /coop 的 company、role 最长 200 个字符，coop_term 最长 40 个，related_courses 最多 20 项、每项最长 32 个
字符，都按去掉两端空白以后算。只有上传的请求体有上限：已经存下的、比上限长的行，GET /coop 照样列得出来。
"""

from __future__ import annotations

import importlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from api.session_tokens import issue_session_token
from config import settings
from db.coop_repository import CoopRepository
from schemas.coop import CoopExperience


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch):
    monkeypatch.setattr(settings, "session_secret", "test-secret-coop-limits")


def _auth(user_id: str) -> dict[str, str]:
    token = issue_session_token(user_id, f"{user_id}@husky.neu.edu")
    assert token is not None
    return {"Authorization": f"Bearer {token}"}


def _seed_user(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute(
        "INSERT INTO users (user_id, email, domain, contribution_count) VALUES (?, ?, ?, 0)",
        (user_id, f"{user_id}@husky.neu.edu", "husky.neu.edu"),
    )
    conn.commit()


def _submissions(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM coop_submissions").fetchone()[0]


def test_a_body_at_every_cap_is_stored_stripped(
    api_client: TestClient, empty_db: sqlite3.Connection
) -> None:
    _seed_user(empty_db, "u-caps")
    body = {
        "company": "  " + "C" * 200 + "  ",
        "role": "R" * 200,
        "coop_term": "\t" + "T" * 40 + "\n",
        "related_courses": [f" {i:02d}" + "X" * 30 + " " for i in range(20)],
    }
    r = api_client.post("/coop", json=body, headers=_auth("u-caps"))
    assert r.status_code == 201
    row = empty_db.execute(
        "SELECT payload FROM coop_submissions WHERE coop_id = ?", (r.json()["coop_id"],)
    ).fetchone()
    stored = json.loads(row["payload"])
    assert stored["company"] == "C" * 200
    assert stored["role"] == "R" * 200
    assert stored["coop_term"] == "T" * 40
    assert stored["related_courses"] == [f"{i:02d}" + "X" * 30 for i in range(20)]


def test_each_field_over_its_cap_is_refused_and_nothing_is_stored(
    api_client: TestClient, empty_db: sqlite3.Connection
) -> None:
    _seed_user(empty_db, "u-over")
    before = _submissions(empty_db)
    over = {
        "company": "C" * 201,
        "role": "R" * 201,
        "coop_term": "T" * 41,
        "related_courses": ["CS 5800", "X" * 33],
    }
    for field, value in over.items():
        r = api_client.post(
            "/coop", json={"company": "Acme", "role": "Engineer", field: value}, headers=_auth("u-over"),
        )
        assert r.status_code == 422, field
        assert r.json()["error_type"] == "invalid_input", field
        assert r.json()["detail"].startswith(field), r.json()["detail"]
    too_many = {"company": "Acme", "role": "Engineer", "related_courses": [f"CS {5000 + i}" for i in range(21)]}
    r = api_client.post("/coop", json=too_many, headers=_auth("u-over"))
    assert r.status_code == 422
    assert r.json()["detail"].startswith("related_courses")
    assert _submissions(empty_db) == before


def test_the_api_document_shows_the_caps() -> None:
    # web/openapi.json is this document (test_export_openapi.py); the front end reads the caps from it.
    # 中文：web/openapi.json 就是这份文档（test_export_openapi.py 核），前端从这里读到上限。
    exporter = importlib.import_module("scripts.export_openapi")
    schemas = json.loads(exporter.openapi_text())["components"]["schemas"]
    upload = schemas["CoopUploadRequest"]["properties"]
    assert upload["company"]["maxLength"] == 200
    assert upload["role"]["maxLength"] == 200
    assert {"maxLength": 40, "type": "string"} in upload["coop_term"]["anyOf"]
    assert upload["related_courses"]["maxItems"] == 20
    assert upload["related_courses"]["items"] == {"maxLength": 32, "type": "string"}
    view = json.dumps(schemas["CoopOut"])
    assert "maxLength" not in view and "maxItems" not in view


def test_a_stored_row_longer_than_the_caps_still_lists(
    api_client_unseeded: TestClient, empty_db: sqlite3.Connection
) -> None:
    CoopRepository(empty_db).add(CoopExperience(
        coop_id="c-long", company="C" * 300, role="R" * 300, coop_term="T" * 60,
        related_courses=["X" * 40 for _ in range(25)], is_seed_data=True,
    ))
    empty_db.commit()
    r = api_client_unseeded.get("/coop")
    assert r.status_code == 200
    [row] = [row for row in r.json() if row["coop_id"] == "c-long"]
    assert row["company"] == "C" * 300
    assert row["coop_term"] == "T" * 60
    assert row["related_courses"] == ["X" * 40 for _ in range(25)]
