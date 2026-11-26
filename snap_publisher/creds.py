"""Credential format and storage.

Credentials use the same format as ``snapcraft export-login``
(base64 of ``{"t": "u1-macaroon", "v": {"r": root, "d": discharge}}``), so a
file exported by snapcraft can be imported here, and credentials saved here
can be handed to the snapcraft CLI through SNAPCRAFT_STORE_CREDENTIALS.

They are kept in the desktop keyring (GNOME Keyring / KWallet via libsecret).
If no keyring is available they fall back to a 0600 file in the user's
config directory, and the UI says so.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from dataclasses import dataclass
from pathlib import Path

TOKEN_TYPE = "u1-macaroon"
APP_ID = "io.github.meanderpaul.SnapPublisher"


class CredentialsError(ValueError):
    pass


@dataclass
class Credentials:
    root: str
    discharge: str

    def marshal(self) -> str:
        payload = {"t": TOKEN_TYPE, "v": {"r": self.root, "d": self.discharge}}
        return base64.b64encode(json.dumps(payload).encode()).decode()

    @classmethod
    def unmarshal(cls, text: str) -> "Credentials":
        text = (text or "").strip()
        if not text:
            raise CredentialsError("The credentials are empty.")
        try:
            data = json.loads(base64.b64decode(text + "=" * (-len(text) % 4)))
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise CredentialsError(
                "These don't look like exported Snap Store credentials. "
                "Create them with: snapcraft export-login <file>") from exc
        if not isinstance(data, dict):
            raise CredentialsError("Unrecognised credentials.")
        if data.get("t") not in (None, TOKEN_TYPE):
            raise CredentialsError(
                f"Credentials of type '{data.get('t')}' aren't supported. "
                "Export them with the default Ubuntu One sign-in, not Candid.")
        v = data.get("v", data)
        root, discharge = v.get("r"), v.get("d")
        if not root or not discharge:
            raise CredentialsError("The credentials are missing a part (root or discharge).")
        return cls(root, discharge)


# ---------------------------------------------------------------- storage

def _config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "snap-publisher"


def _fallback_file() -> Path:
    return _config_dir() / "credentials"


def _secret():
    try:
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
    except Exception:
        return None, None
    schema = Secret.Schema.new(
        APP_ID, Secret.SchemaFlags.NONE, {"service": Secret.SchemaAttributeType.STRING})
    return Secret, schema


class CredentialStore:
    """Save/load/forget credentials. ``backend`` reports where they live."""

    ATTRS = {"service": "snap-store"}

    def __init__(self, use_keyring: bool = True):
        self.use_keyring = use_keyring
        self.backend = "none"

    def save(self, creds: Credentials) -> str:
        text = creds.marshal()
        if self.use_keyring:
            Secret, schema = _secret()
            if Secret is not None:
                try:
                    ok = Secret.password_store_sync(
                        schema, self.ATTRS, Secret.COLLECTION_DEFAULT,
                        "Snap Store sign-in (Publisher Assistant)", text, None)
                    if ok:
                        self._remove_file()
                        self.backend = "keyring"
                        return self.backend
                except Exception:
                    pass
        path = _fallback_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(path, 0o600)
        self.backend = "file"
        return self.backend

    def load(self) -> Credentials | None:
        if self.use_keyring:
            Secret, schema = _secret()
            if Secret is not None:
                try:
                    text = Secret.password_lookup_sync(schema, self.ATTRS, None)
                    if text:
                        self.backend = "keyring"
                        return Credentials.unmarshal(text)
                except Exception:
                    pass
        path = _fallback_file()
        if path.exists():
            try:
                creds = Credentials.unmarshal(path.read_text())
                self.backend = "file"
                return creds
            except CredentialsError:
                return None
        return None

    def forget(self) -> None:
        if self.use_keyring:
            Secret, schema = _secret()
            if Secret is not None:
                try:
                    Secret.password_clear_sync(schema, self.ATTRS, None)
                except Exception:
                    pass
        self._remove_file()
        self.backend = "none"

    @staticmethod
    def _remove_file() -> None:
        try:
            _fallback_file().unlink()
        except FileNotFoundError:
            pass
