"""N26: a Google login whose email already belongs to another account (another Google `sub`) is refused with the
login's usual 401, carrying one new reason, and the account that has the email stays exactly as it was; no second
account is made. Emails compare without regard to case, and an existing account that comes back with an email another
account already has is refused the same way.
"""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from api.dependencies import get_oauth_exchange_fn
from api.google_oauth import OAuthError

REASON = "email_linked_to_other_account"
MESSAGE = "This email is already linked to a different Google account. Please sign in with the original account."
OLD_REASONS = {
    "token_exchange_rejected", "token_endpoint_unreachable", "missing_id_token", "id_token_invalid",
    "claims_invalid", "email_unverified", "domain_not_allowed",
}

# user_id, email, domain, display_name, contribution_count, created_at, last_login_at
OWNER = ("synthetic-sub-n26-owner", "n26.owner@husky.neu.edu", "husky.neu.edu", "Owner Name", 4,
         "2026-01-02 03:04:05", "2026-02-03 04:05:06")
OTHER = ("synthetic-sub-n26-other", "n26.other@northeastern.edu", "northeastern.edu", "Other Name", 1,
         "2026-01-05 06:07:08", "2026-02-06 07:08:09")
NEWCOMER = "synthetic-sub-n26-newcomer"
COLUMNS = "user_id, email, domain, display_name, contribution_count, created_at, last_login_at"


def _seed(conn, *rows):
    conn.executemany(f"INSERT INTO users ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()


def _rows(conn):
    return [tuple(row) for row in conn.execute(f"SELECT {COLUMNS} FROM users ORDER BY user_id")]


def _login(client, user_id, email, name="Someone Else"):
    def exchange(code, *, redirect_uri=None):
        return {"user_id": user_id, "email": email, "name": name}

    client.app.dependency_overrides[get_oauth_exchange_fn] = lambda: exchange
    return client.post("/auth/callback", json={"code": "synthetic-code"})


def _assert_refused(response):
    assert response.status_code == 401
    assert response.json() == {"detail": MESSAGE, "error_type": "unauthorized", "status_code": 401,
                               "reason": REASON}


def test_one_new_reason_with_its_message():
    assert set(OAuthError.MESSAGES) == OLD_REASONS | {REASON}
    assert OAuthError.MESSAGES[REASON] == MESSAGE
    refused = OAuthError(reason=REASON)
    assert refused.reason == REASON and refused.safe_detail == MESSAGE


def test_the_same_email_from_another_google_account_is_refused(api_client, empty_db):
    _seed(empty_db, OWNER)
    before = _rows(empty_db)
    _assert_refused(_login(api_client, NEWCOMER, OWNER[1]))
    assert _rows(empty_db) == before


def test_an_email_differing_only_in_case_is_refused(api_client, empty_db):
    _seed(empty_db, OWNER)
    before = _rows(empty_db)
    _assert_refused(_login(api_client, NEWCOMER, "N26.Owner@Husky.NEU.edu"))
    assert _rows(empty_db) == before


def test_an_account_coming_back_with_another_accounts_email_is_refused(api_client, empty_db):
    _seed(empty_db, OWNER, OTHER)
    before = _rows(empty_db)
    _assert_refused(_login(api_client, OWNER[0], OTHER[1], name="Owner Name"))
    assert _rows(empty_db) == before


def test_coming_back_with_another_accounts_email_in_other_case_is_refused(api_client, empty_db):
    _seed(empty_db, OWNER, OTHER)
    before = _rows(empty_db)
    _assert_refused(_login(api_client, OTHER[0], "N26.OWNER@husky.neu.edu", name="Other Name"))
    assert _rows(empty_db) == before


def test_a_refused_login_names_no_account_in_the_log(api_client, empty_db):
    _seed(empty_db, OWNER)
    with capture_logs() as logs:
        _assert_refused(_login(api_client, NEWCOMER, "N26.Owner@husky.neu.edu"))
    text = repr(logs).lower()
    assert "synthetic-sub-n26" not in text and "n26.owner" not in text


def test_the_repository_refuses_and_writes_nothing(empty_db):
    from db.user_repository import EmailLinkedToOtherAccount, UserRepository  # noqa: PLC0415

    _seed(empty_db, OWNER, OTHER)
    before = _rows(empty_db)
    repo = UserRepository(empty_db)
    attempts = [(NEWCOMER, OWNER[1]), (NEWCOMER, OWNER[1].upper()), (OWNER[0], OTHER[1]),
                (OTHER[0], "N26.Owner@HUSKY.neu.edu")]
    for user_id, email in attempts:
        with pytest.raises(EmailLinkedToOtherAccount):
            repo.upsert_login(user_id=user_id, email=email, domain=email.partition("@")[2].lower(),
                              display_name="Someone Else")
        assert _rows(empty_db) == before


def test_the_same_account_still_logs_in_with_its_email_in_another_case(api_client, empty_db):
    _seed(empty_db, OWNER, OTHER)
    response = _login(api_client, OWNER[0], "N26.Owner@husky.neu.edu", name="Owner Name")
    assert response.status_code == 200
    assert response.json()["user_id"] == OWNER[0]
    assert [row[0] for row in _rows(empty_db)] == sorted([OWNER[0], OTHER[0]])


def test_an_account_may_still_move_to_an_unused_email(api_client, empty_db):
    _seed(empty_db, OWNER, OTHER)
    response = _login(api_client, OWNER[0], "n26.renamed@husky.neu.edu", name="Owner Name")
    assert response.status_code == 200
    assert response.json()["email"] == "n26.renamed@husky.neu.edu"
    rows = {row[0]: row for row in _rows(empty_db)}
    assert set(rows) == {OWNER[0], OTHER[0]}
    assert rows[OWNER[0]][1] == "n26.renamed@husky.neu.edu"
    assert rows[OTHER[0]] == OTHER


def test_an_underscore_in_a_new_email_is_a_literal_character(api_client, empty_db):
    _seed(empty_db, OWNER)
    email = "n26_owner@husky.neu.edu"
    response = _login(api_client, NEWCOMER, email)
    assert response.status_code == 200
    assert {row[0]: row[1] for row in _rows(empty_db)} == {OWNER[0]: OWNER[1], NEWCOMER: email}
