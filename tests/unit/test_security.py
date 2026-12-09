"""U-10, G-01, W-C10"""
from datetime import timedelta

import pytest

from app.clients.guacamole import GuacamolePasswordHasher
from app.domain.errors import AuthenticationError
from app.services.security import BcryptPasswordHasher, TokenService
from app.services.subnet import next_subnet, subnet_of
from tests.fakes import FixedClock


def test_bcrypt_hash_roundtrip():
    h = BcryptPasswordHasher()
    hashed = h.hash("pw")
    assert hashed != "pw"
    assert h.verify("pw", hashed)
    assert not h.verify("nope", hashed)


def test_access_token_roundtrip_and_expiry():
    clock = FixedClock()
    tokens = TokenService("a", "b", clock=clock, access_ttl=timedelta(hours=6))
    t = tokens.create_access_token("user-1")
    assert tokens.decode_access_token(t) == "user-1"
    with pytest.raises(AuthenticationError):
        tokens.decode_refresh_token(t)  # 다른 비밀키


def test_expired_token_rejected():
    from datetime import datetime
    tokens = TokenService("a", "b", clock=FixedClock(datetime(2000, 1, 1)))
    t = tokens.create_access_token("user-1")
    with pytest.raises(AuthenticationError):
        TokenService("a", "b").decode_access_token(t)


def test_guacamole_hash_matches_go_implementation():
    """G-01: Go pkg/crypto.HashPasswordWithSalt = SHA256(password + HEX_UPPER(salt))."""
    import hashlib
    salt = bytes(range(32))
    expected = hashlib.sha256(b"secret" + salt.hex().upper().encode()).hexdigest()
    assert GuacamolePasswordHasher.hash_hex("secret", salt) == expected


@pytest.mark.parametrize("last,expected", [
    ("10.0.0.1", "10.0.1."),
    ("10.0.255.7", "10.1.0."),
    ("10.0.3.", "10.0.4."),
])
def test_next_subnet(last, expected):
    """W-C10 (Control pkg/network.FindSubnet와 동일)"""
    assert next_subnet(last) == expected


def test_subnet_of():
    assert subnet_of("10.0.3.17") == "10.0.3."
