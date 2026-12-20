"""Master 4 closure: the JWT library behind core.security was changed from python-jose to PyJWT (python-jose has an unfixed advisory and pulled in `ecdsa`). The wire format is plain RFC 7519 HS256, so
tokens must stay interchangeable. A reference token is built here from the specification (base64url + HMAC-SHA256, no JWT library); the same bytes were produced by python-jose when this test was
written (proved once in training/evidence/production_program/master4/closure/jwt_cross_compat.txt), so tokens issued before the change still verify after it."""
import base64
import hashlib
import hmac
import json
import time

import pytest

from app.core import security
from app.core.security import InvalidTokenError, TokenType, create_access_token, create_refresh_token, decode_token

SECRET = "golden-secret-0123456789abcdef0123456789abcdef"
SUB = "11111111-2222-3333-4444-555555555555"


def b64(b: bytes) -> bytes:
    return base64.urlsafe_b64encode(b).rstrip(b"=")


def spec_token(payload: dict, secret: str = SECRET, alg: str = "HS256") -> str:
    header = b64(json.dumps({"alg": alg, "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = b64(hmac.new(secret.encode(), header + b"." + body, {"HS256": hashlib.sha256, "HS512": hashlib.sha512}[alg]).digest()) if alg != "none" else b""
    return (header + b"." + body + b"." + sig).decode()


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_secret_key", SECRET)
    monkeypatch.setattr(security.settings, "jwt_algorithm", "HS256")


def claims(**over):
    now = int(time.time())
    return {"sub": SUB, "type": "access", "role": "admin", "iat": now, "exp": now + 600, "jti": "golden-jti", **over}


def test_a_spec_built_token_decodes_and_keeps_its_claims():
    got = decode_token(spec_token(claims()), TokenType.ACCESS)
    assert got["sub"] == SUB and got["role"] == "admin" and got["jti"] == "golden-jti"


def test_tokens_issued_by_the_application_are_plain_hs256_that_an_independent_verifier_accepts():
    tok = create_access_token(SUB, "student")
    h, b, s = tok.split(".")
    assert json.loads(base64.urlsafe_b64decode(h + "==")) == {"alg": "HS256", "typ": "JWT"}
    assert hmac.compare_digest(s.encode(), b64(hmac.new(SECRET.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest()))
    refresh, jti = create_refresh_token(SUB)
    assert decode_token(refresh, TokenType.REFRESH)["jti"] == jti


@pytest.mark.parametrize("make", [
    lambda: spec_token(claims(exp=int(time.time()) - 5)),                                  # expired
    lambda: spec_token(claims(), secret="another-secret-0123456789abcdef0123456789abcdef"),   # wrong key
    lambda: spec_token(claims(), alg="none"),                                              # unsigned token / algorithm confusion
    lambda: spec_token(claims(), alg="HS512"),                                             # other algorithm: refused because algorithms=[HS256] is explicit
    lambda: spec_token(claims()) + "x",                                                    # tampered signature
    lambda: "not-a-token",
])
def test_invalid_tokens_are_refused(make):
    with pytest.raises(InvalidTokenError):
        decode_token(make(), TokenType.ACCESS)


def test_the_token_type_is_still_enforced():
    with pytest.raises(InvalidTokenError):
        decode_token(spec_token(claims(type="refresh")), TokenType.ACCESS)


def test_an_attacker_who_knows_a_public_key_cannot_forge_a_token_with_it():
    """The advisory behind the change (DER public key accepted as an HMAC key): the verifier only uses the configured secret and an explicit algorithm list."""
    der_like = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE" + "A" * 60
    with pytest.raises(InvalidTokenError):
        decode_token(spec_token(claims(), secret=der_like), TokenType.ACCESS)
