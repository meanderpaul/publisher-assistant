"""Minimal macaroon support for the Snap Store login flow.

The Snap Store hands out a *root* macaroon with a third-party caveat for
login.ubuntu.com. Ubuntu One returns a *discharge* macaroon for that caveat.
Every request then sends the root plus the discharge *bound* to the root.

If python3-pymacaroons is installed we use it. Otherwise we fall back to a
small pure-Python implementation of the v1 (libmacaroons) format, which is
all the store uses. The fallback is tested against known vectors in
tests/test_macaroons.py.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from dataclasses import dataclass, field

try:  # pragma: no cover - depends on the system
    import pymacaroons as _pym  # type: ignore
except Exception:  # pragma: no cover
    _pym = None

SSO_LOCATION = "login.ubuntu.com"
_ZERO_KEY = b"\0" * 32


class MacaroonError(ValueError):
    pass


@dataclass
class Caveat:
    caveat_id: bytes
    verification_id: bytes | None = None
    location: str | None = None

    @property
    def third_party(self) -> bool:
        return self.verification_id is not None


@dataclass
class Macaroon:
    location: str
    identifier: bytes
    signature: bytes  # raw 32 bytes
    caveats: list[Caveat] = field(default_factory=list)


def _b64decode(data: str) -> bytes:
    data = data.strip()
    pad = "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(data + pad)
    except (binascii.Error, ValueError):
        try:
            return base64.b64decode(data + pad)
        except (binascii.Error, ValueError) as exc:
            raise MacaroonError("Not a valid macaroon (bad base64)") from exc


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def deserialize(serialized: str) -> Macaroon:
    """Parse a v1 serialized macaroon."""
    raw = _b64decode(serialized)
    if raw[:1] in (b"\x02",):
        raise MacaroonError("v2 binary macaroons are not supported; install python3-pymacaroons")
    pos = 0
    location = None
    identifier = None
    signature = None
    caveats: list[Caveat] = []
    while pos < len(raw):
        try:
            size = int(raw[pos:pos + 4], 16)
        except ValueError as exc:
            raise MacaroonError("Not a valid macaroon (bad packet header)") from exc
        if size < 6 or pos + size > len(raw):
            raise MacaroonError("Not a valid macaroon (bad packet length)")
        packet = raw[pos + 4:pos + size]
        pos += size
        if not packet.endswith(b"\n") or b" " not in packet:
            raise MacaroonError("Not a valid macaroon (bad packet)")
        key, _, value = packet[:-1].partition(b" ")
        if key == b"location":
            location = value.decode()
        elif key == b"identifier":
            identifier = value
        elif key == b"cid":
            caveats.append(Caveat(caveat_id=value))
        elif key == b"vid":
            if not caveats:
                raise MacaroonError("vid before cid")
            caveats[-1].verification_id = value
        elif key == b"cl":
            if not caveats:
                raise MacaroonError("cl before cid")
            caveats[-1].location = value.decode()
        elif key == b"signature":
            signature = value
        else:
            raise MacaroonError(f"Unknown macaroon field {key!r}")
    if identifier is None or signature is None or len(signature) != 32:
        raise MacaroonError("Not a valid macaroon (missing identifier or signature)")
    return Macaroon(location or "", identifier, signature, caveats)


def _packet(key: bytes, value: bytes) -> bytes:
    size = 4 + len(key) + 1 + len(value) + 1
    if size > 0xFFFF:
        raise MacaroonError("packet too large")
    return b"%04x" % size + key + b" " + value + b"\n"


def serialize(m: Macaroon) -> str:
    out = _packet(b"location", m.location.encode())
    out += _packet(b"identifier", m.identifier)
    for c in m.caveats:
        out += _packet(b"cid", c.caveat_id)
        if c.verification_id is not None:
            out += _packet(b"vid", c.verification_id)
        if c.location is not None:
            out += _packet(b"cl", c.location.encode())
    out += _packet(b"signature", m.signature)
    return _b64encode(out)


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def bind_signature(root_sig: bytes, discharge_sig: bytes) -> bytes:
    """libmacaroons macaroon_bind(): HMAC(0, HMAC(0, root) || HMAC(0, discharge))."""
    return _hmac(_ZERO_KEY, _hmac(_ZERO_KEY, root_sig) + _hmac(_ZERO_KEY, discharge_sig))


def sso_caveat_id(root_serialized: str) -> str:
    """Return the caveat id that Ubuntu One must discharge."""
    if _pym is not None:
        root = _pym.Macaroon.deserialize(root_serialized)
        for c in root.third_party_caveats():
            if c.location == SSO_LOCATION:
                return c.caveat_id if isinstance(c.caveat_id, str) else c.caveat_id.decode()
        raise MacaroonError("The store did not ask for an Ubuntu One sign-in")
    root = deserialize(root_serialized)
    for c in root.caveats:
        if c.third_party and c.location == SSO_LOCATION:
            return c.caveat_id.decode()
    raise MacaroonError("The store did not ask for an Ubuntu One sign-in")


def bind_discharge(root_serialized: str, discharge_serialized: str) -> str:
    """Return the discharge macaroon bound to the root, serialized."""
    if _pym is not None:
        root = _pym.Macaroon.deserialize(root_serialized)
        discharge = _pym.Macaroon.deserialize(discharge_serialized)
        return root.prepare_for_request(discharge).serialize()
    root = deserialize(root_serialized)
    discharge = deserialize(discharge_serialized)
    discharge.signature = bind_signature(root.signature, discharge.signature)
    return serialize(discharge)


def authorization_header(root_serialized: str, discharge_serialized: str) -> str:
    bound = bind_discharge(root_serialized, discharge_serialized)
    return f'Macaroon root="{root_serialized}", discharge="{bound}"'


# --- helpers used by tests to mint macaroons (same maths as libmacaroons) ---

def mint(location: str, identifier: bytes, key: bytes) -> Macaroon:
    sig = _hmac(_derive(key), identifier)
    return Macaroon(location, identifier, sig, [])


def _derive(key: bytes) -> bytes:
    return _hmac(b"macaroons-key-generator", key)


def add_first_party(m: Macaroon, predicate: bytes) -> None:
    m.caveats.append(Caveat(predicate))
    m.signature = _hmac(m.signature, predicate)


def add_third_party(m: Macaroon, location: str, caveat_id: bytes, vid: bytes = b"\1" * 56) -> None:
    """Test helper. Real vids are secretbox-encrypted keys; the client never
    decrypts them, so an opaque value is enough to exercise parsing."""
    m.caveats.append(Caveat(caveat_id, vid, location))
    m.signature = _hmac(m.signature, _hmac(m.signature, vid) + _hmac(m.signature, caveat_id))
