"""Offline Google ID token checks with ephemeral RSA keys. 中文：用临时 RSA 密钥离线核验。"""

from __future__ import annotations

import base64
import json
import time
from functools import partial
from urllib.parse import parse_qs

import httpx
import pytest
from authlib.jose import JsonWebKey, jwt
from authlib.jose.errors import (
    BadSignatureError,
    ExpiredTokenError,
    InvalidClaimError,
    MissingClaimError,
)

from api import google_oauth as oauth
from config import settings

CLIENT = "synthetic-client"
ISSUER = "https://accounts.google.com"


@pytest.fixture(scope="module")
def keys():
    return tuple(JsonWebKey.generate_key("RSA", 2048, is_private=True) for _ in range(2))


@pytest.fixture
def claims():
    return {
        "sub": "synthetic-sub", "email": "one@husky.neu.edu", "email_verified": True,
        "name": "One", "aud": CLIENT, "iss": ISSUER, "exp": int(time.time()) + 600,
    }


def signed(key, claims, kid="first"):
    return jwt.encode({"alg": "RS256", "kid": kid}, claims, key).decode("ascii")


def public(key, kid="first"):
    return {"keys": [{**key.as_dict(is_private=False), "kid": kid, "use": "sig", "alg": "RS256"}]}


@pytest.fixture(autouse=True)
def google(monkeypatch, keys):
    monkeypatch.setattr(settings, "google_oauth_client_id", CLIENT)
    monkeypatch.setattr(settings, "google_oauth_client_secret", "synthetic-secret")
    replies = {"jwks": public(keys[0]), "gets": 0}

    def handle(request):
        # Every call to Google has a time limit; a login that waits for ever keeps a worker thread.
        # 中文：每次找谷歌都有时限；一直等下去的登录会占住一个工作线程。
        assert all(request.extensions["timeout"].values())
        if request.method == "POST":
            assert str(request.url) == "https://oauth2.googleapis.com/token"
            form = parse_qs(request.content.decode())
            assert form["code"] == ["synthetic-code"] and form["client_id"] == [CLIENT]
            assert form["client_secret"] == ["synthetic-secret"]
            return httpx.Response(200, json={"id_token": replies["token"]})
        assert request.method == "GET"
        assert str(request.url) == "https://www.googleapis.com/oauth2/v3/certs"
        replies["gets"] += 1
        return httpx.Response(replies.get("status", 200), json=replies["jwks"])

    client = partial(httpx.Client, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "Client", client)
    oauth._fetch_google_jwks.cache_clear()
    try:
        yield replies
    finally:
        oauth._fetch_google_jwks.cache_clear()


@pytest.mark.parametrize("issuer", [ISSUER, "accounts.google.com"])
def test_both_google_issuers_return_the_signed_claims(keys, claims, issuer):
    claims["iss"] = issuer
    assert oauth._verify_google_id_token(signed(keys[0], claims)) == claims


@pytest.mark.parametrize(("field", "value", "error"), [
    ("aud", "another-client", InvalidClaimError),
    ("iss", "https://elsewhere.example.test", InvalidClaimError),
    ("aud", None, MissingClaimError),
    ("iss", None, MissingClaimError),
])
def test_invalid_or_missing_claims_are_rejected(keys, claims, field, value, error):
    if value is None:
        del claims[field]
    else:
        claims[field] = value
    token = signed(keys[0], claims)
    with pytest.raises(error):
        oauth._verify_google_id_token(token)


def test_a_token_that_expired_an_hour_ago_is_rejected(keys, claims):
    claims["exp"] = int(time.time()) - 3600
    with pytest.raises(ExpiredTokenError):
        oauth._verify_google_id_token(signed(keys[0], claims))


def segment(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def test_changing_the_subject_invalidates_the_signature(keys, claims):
    header, _, signature = signed(keys[0], claims).split(".")
    changed = segment({**claims, "sub": "another-sub"})
    with pytest.raises(BadSignatureError):
        oauth._verify_google_id_token(f"{header}.{changed}.{signature}")


def test_the_same_key_id_does_not_make_a_different_signer_valid(keys, claims, google):
    token = signed(keys[1], claims)
    with pytest.raises(BadSignatureError):
        oauth._verify_google_id_token(token)
    assert google["gets"] == 2


@pytest.mark.parametrize("algorithm", ["none", "HS256"])
def test_the_exchange_rejects_tokens_without_an_rsa_signature(keys, claims, google, algorithm):
    header = {"alg": algorithm, "kid": "first"}
    if algorithm == "none":
        google["token"] = f"{segment(header)}.{segment(claims)}."
    else:
        public_bytes = keys[0].as_der(is_private=False)
        google["token"] = jwt.encode(header, claims, public_bytes).decode()
    with pytest.raises(oauth.OAuthError) as exc:
        oauth.exchange_code_for_token("synthetic-code")
    assert exc.value.reason == "id_token_invalid"
    assert google["gets"] == 2


def test_a_new_key_id_refreshes_a_previously_working_cache_once(keys, claims, google):
    old = signed(keys[0], claims)
    assert oauth._verify_google_id_token(old) == claims
    google["jwks"] = public(keys[1], "second")
    assert oauth._verify_google_id_token(old) == claims
    assert google["gets"] == 1
    new = signed(keys[1], claims, "second")
    assert oauth._verify_google_id_token(new) == claims
    assert oauth._verify_google_id_token(new) == claims
    assert google["gets"] == 2


def test_an_unknown_key_id_stops_after_one_refresh(keys, claims, google):
    token = signed(keys[1], claims, "unknown")
    with pytest.raises(ValueError):
        oauth._verify_google_id_token(token)
    assert google["gets"] == 2


def test_a_failed_key_request_propagates_the_http_error(keys, claims, google):
    google["status"] = 503
    token = signed(keys[0], claims)
    with pytest.raises(httpx.HTTPStatusError) as exc:
        oauth._verify_google_id_token(token)
    assert exc.value.response.status_code == 503


def test_exchanging_a_code_verifies_the_token_and_returns_only_the_identity(keys, claims, google):
    google["token"] = signed(keys[0], claims)
    assert oauth.exchange_code_for_token("synthetic-code") == {
        "user_id": "synthetic-sub", "email": "one@husky.neu.edu", "name": "One",
    }
    assert google["gets"] == 1
