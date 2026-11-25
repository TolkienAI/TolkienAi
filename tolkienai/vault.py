"""The vault: API keys and website logins, encrypted at rest, locked until the owner unlocks it.

File:  <home>/vault.enc  (mode 600, written atomically).  Nothing in it is readable without the passphrase —
not the provider names, not the usernames, not the number of entries.

Construction (the `cryptography` package; nothing hand-rolled):
  key   = scrypt(passphrase, 16-byte random salt, n=2**15, r=8, p=1) -> 32 bytes
  seal  = AES-256-GCM, fresh 12-byte random nonce on EVERY write, the header (version + KDF settings + salt)
          bound in as the associated data, so a tampered header or ciphertext fails to open.
The KDF settings are stored in the file, so they can be raised later without breaking old vaults.

Lifecycle: `unlock(passphrase)` derives the key and decrypts into memory; `lock()` drops the derived key and
the decrypted entries. The service holds decrypted values in memory only while unlocked. The passphrase itself
is never kept — only the derived key, so edits can re-seal the file.

Contents:
  keys    {NAME_IN_SECRETS_ENV: {key, updated}}       provider API keys (and any other named secret)
  logins  {lg-xxxxxxxx: {service, username, password, notes, updated}}

Values are never returned whole by anything here except `secret()` / `secret_values()`, which the service's
own code uses; the API layer only ever sees `mask()`.
"""

from __future__ import annotations

import base64
import json
import os
import secrets as _random
import tempfile
import threading
import time
from pathlib import Path

VERSION = 1
DEFAULT_KDF = {"name": "scrypt", "n": 2 ** 15, "r": 8, "p": 1, "length": 32}
KDF = dict(DEFAULT_KDF)          # what new vaults use; tests may lower the cost, the file header records it
MIN_PASSPHRASE = 8
NAME_RE = r"^[A-Z][A-Z0-9_]{2,63}$"


class VaultError(Exception):
    """A plain-words problem. `code` is one of: locked, no_vault, exists, wrong_passphrase, bad_input,
    not_found, corrupt, unavailable."""

    def __init__(self, message: str, code: str = "bad_input"):
        super().__init__(message)
        self.code = code


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def mask(value: str) -> str:
    """The only form of a secret that leaves the service: the last four characters, only when the value is long
    enough that four characters give nothing away; otherwise just dots."""
    value = value or ""
    if len(value) >= 12:
        return "…" + value[-4:]
    return "••••••••" if value else ""


def _crypto():
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError:
        raise VaultError("The vault needs the 'cryptography' package: pip install cryptography",
                         "unavailable") from None
    return InvalidTag, AESGCM, Scrypt


def _derive(passphrase: str, salt: bytes, kdf: dict) -> bytes:
    _, _, Scrypt = _crypto()
    return Scrypt(salt=salt, length=kdf["length"], n=kdf["n"], r=kdf["r"], p=kdf["p"]).derive(
        passphrase.encode("utf-8"))


def _header(salt: bytes, kdf: dict) -> dict:
    return {"v": VERSION, "kdf": dict(kdf, salt=_b64(salt))}


def _aad(header: dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


class Vault:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._key: bytes | None = None
        self._salt: bytes = b""
        self._kdf: dict = dict(KDF)
        self._data: dict | None = None
        self._failures = 0
        self._blocked_until = 0.0

    # -- state ---------------------------------------------------------------
    @property
    def exists(self) -> bool:
        return self.path.is_file()

    @property
    def unlocked(self) -> bool:
        return self._data is not None

    def _need_open(self) -> dict:
        if self._data is None:
            raise VaultError("The vault is locked. Unlock it with the vault passphrase first.", "locked")
        return self._data

    # -- file ---------------------------------------------------------------
    def _seal(self) -> None:
        _, AESGCM, _ = _crypto()
        header = _header(self._salt, self._kdf)
        nonce = os.urandom(12)
        plain = json.dumps(self._data, separators=(",", ":")).encode("utf-8")
        blob = AESGCM(self._key).encrypt(nonce, plain, _aad(header))
        doc = json.dumps({**header, "nonce": _b64(nonce), "ct": _b64(blob)})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".vault-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(doc)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- lifecycle -----------------------------------------------------------
    def create(self, passphrase: str) -> None:
        with self._lock:
            if self.exists:
                raise VaultError("A vault already exists here. Unlock it instead.", "exists")
            if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE:
                raise VaultError(f"Choose a passphrase of at least {MIN_PASSPHRASE} characters.")
            self._salt = os.urandom(16)
            self._kdf = dict(KDF)
            self._key = _derive(passphrase, self._salt, self._kdf)
            self._data = {"keys": {}, "logins": {}}
            self._seal()

    def unlock(self, passphrase: str) -> None:
        with self._lock:
            if not self.exists:
                raise VaultError("No vault has been set up yet. Choose a passphrase to create your vault.", "no_vault")
            if time.time() < self._blocked_until:
                raise VaultError("Too many wrong passphrases. Wait a little and try again.", "rate_limited")
            InvalidTag, AESGCM, _ = _crypto()
            try:
                doc = json.loads(self.path.read_text(encoding="utf-8"))
                kdf = {k: doc["kdf"][k] for k in ("name", "n", "r", "p", "length")}
                salt = _unb64(doc["kdf"]["salt"])
                header = _header(salt, kdf)
                if doc["v"] != VERSION or kdf["name"] != "scrypt":
                    raise ValueError("unsupported vault version")
                nonce, blob = _unb64(doc["nonce"]), _unb64(doc["ct"])
            except (ValueError, KeyError, TypeError, OSError):
                raise VaultError("The vault file is damaged or not a vault.", "corrupt") from None
            key = _derive(str(passphrase or ""), salt, kdf)
            try:
                data = json.loads(AESGCM(key).decrypt(nonce, blob, _aad(header)))
            except InvalidTag:
                self._failures += 1
                if self._failures >= 5:
                    self._blocked_until = time.time() + 30
                    self._failures = 0
                raise VaultError("That is not the vault passphrase.", "wrong_passphrase") from None
            except ValueError:
                raise VaultError("The vault file is damaged.", "corrupt") from None
            self._failures = 0
            self._key, self._salt, self._kdf = key, salt, kdf
            self._data = {"keys": dict(data.get("keys") or {}), "logins": dict(data.get("logins") or {})}

    def lock(self) -> None:
        with self._lock:
            self._key = None
            self._data = None

    # -- keys (named secrets, by their secrets.env name) ------------------------
    def set_key(self, name: str, value: str) -> None:
        import re
        with self._lock:
            data = self._need_open()
            if not re.match(NAME_RE, name or ""):
                raise VaultError("A key name is capital letters, digits and underscores, e.g. XAI_API_KEY.")
            if not isinstance(value, str) or not value.strip() or len(value) > 4096:
                raise VaultError("The key is empty or too long.")
            data["keys"][name] = {"key": value.strip(), "updated": time.time()}
            self._seal()

    def remove_key(self, name: str) -> bool:
        with self._lock:
            data = self._need_open()
            gone = data["keys"].pop(name, None) is not None
            if gone:
                self._seal()
            return gone

    def key_names(self) -> list[str]:
        with self._lock:
            return sorted(self._need_open()["keys"])

    def secret(self, name: str) -> str | None:
        with self._lock:
            entry = self._need_open()["keys"].get(name)
            return entry["key"] if entry else None

    def key_masked(self, name: str) -> str | None:
        value = self.secret(name)
        return None if value is None else mask(value)

    # -- logins -----------------------------------------------------------------
    @staticmethod
    def _login_fields(service, username, password, notes=None, *, partial: bool = False) -> dict:
        out = {}
        for field, value, limit in (("service", service, 200), ("username", username, 200),
                                    ("password", password, 1024)):
            if value is None and partial:
                continue
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise VaultError(f"A login needs a {field} (text, up to {limit} characters).")
            out[field] = value if field == "password" else value.strip()
        if notes is not None:
            if not isinstance(notes, str) or len(notes) > 2000:
                raise VaultError("Notes must be text, up to 2000 characters.")
            out["notes"] = notes
        return out

    def add_login(self, service: str, username: str, password: str, notes: str | None = None) -> str:
        with self._lock:
            data = self._need_open()
            fields = self._login_fields(service, username, password, notes)
            fields.setdefault("notes", "")
            login_id = f"lg-{_random.token_hex(4)}"
            data["logins"][login_id] = {**fields, "updated": time.time()}
            self._seal()
            return login_id

    def edit_login(self, login_id: str, service=None, username=None, password=None, notes=None) -> None:
        with self._lock:
            data = self._need_open()
            if login_id not in data["logins"]:
                raise VaultError("There is no such login.", "not_found")
            fields = self._login_fields(service, username, password, notes, partial=True)
            if not fields:
                raise VaultError("Nothing to change: give a service, username, password or notes.")
            data["logins"][login_id].update(fields, updated=time.time())
            self._seal()

    def remove_login(self, login_id: str) -> bool:
        with self._lock:
            data = self._need_open()
            gone = data["logins"].pop(login_id, None) is not None
            if gone:
                self._seal()
            return gone

    def logins(self) -> list[dict]:
        """Masked view: no password ever leaves here."""
        with self._lock:
            return [{"id": lid, "service": e["service"], "username": e["username"],
                     "masked": mask(e["password"]), "updated": e["updated"], "notes": e.get("notes", "")}
                    for lid, e in sorted(self._need_open()["logins"].items(), key=lambda kv: kv[1]["service"].lower())]

    def login_password(self, login_id: str) -> str | None:
        """For the service's own use of a stored login (never the API)."""
        with self._lock:
            entry = self._need_open()["logins"].get(login_id)
            return entry["password"] if entry else None

    # -- what the rest of the service sees -----------------------------------------
    def overlay(self) -> dict[str, str]:
        """NAME -> value for every key, while unlocked; empty while locked."""
        with self._lock:
            if self._data is None:
                return {}
            return {n: e["key"] for n, e in self._data["keys"].items()}

    def secret_values(self) -> list[str]:
        """Every stored value (keys and passwords), for log redaction."""
        with self._lock:
            if self._data is None:
                return []
            return [e["key"] for e in self._data["keys"].values()] + \
                   [e["password"] for e in self._data["logins"].values()]

    def import_env(self, values: dict[str, str]) -> dict:
        """Migration: add every NAME=value from a secrets.env. Existing vault entries are kept (not overwritten)."""
        with self._lock:
            data = self._need_open()
            imported, kept = [], []
            for name, value in sorted(values.items()):
                if name in data["keys"]:
                    kept.append(name)
                    continue
                self.set_key(name, value)
                imported.append(name)
            return {"imported": imported, "already_in_vault": kept}


_SHARED: dict[str, Vault] = {}
_SHARED_LOCK = threading.Lock()


def shared(path: Path | str) -> Vault:
    """The one in-process Vault for this file, so the API and the service's key loader see the same unlock."""
    key = str(Path(path).resolve())
    with _SHARED_LOCK:
        if key not in _SHARED:
            _SHARED[key] = Vault(path)
        return _SHARED[key]


def vault_path_for(secrets_path: Path | str) -> Path:
    return Path(secrets_path).parent / "vault.enc"
