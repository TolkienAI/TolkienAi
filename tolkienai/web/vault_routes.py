"""Vault routes — the lockable store for provider API keys and website logins (see tolkienai/vault.py).

All of these need the `approvals` capability (the owner's devices). No full secret is ever returned: a key or
password goes in once and comes back only as `masked` (the last four characters when long enough, else dots).

  status  GET    /api/v1/vault/status                   {exists, locked} (+ message when there is no vault yet)
  keys    GET    /api/v1/settings/keys                  per provider {id, label, name, configured, masked,
                                                        source, locked} + vault_exists + vault_locked
          PUT    /api/v1/settings/keys                  {provider | name, key}   empty key removes it
          DELETE /api/v1/settings/keys[/<provider>]     {provider | name}        remove
          POST   /api/v1/settings/keys/unlock           {passphrase, create?}    create:true makes the vault
          POST   /api/v1/settings/keys/lock             drop every decrypted value from memory
          POST   /api/v1/settings/keys/import-env       migrate secrets.env into the (unlocked) vault
  logins  GET    /api/v1/settings/logins                {id, service, site, username, masked, masked_password,
                                                        updated, updated_at, notes, source}
          POST   /api/v1/settings/logins                {service|site, username, password, notes?}
          PUT    /api/v1/settings/logins                 same body, plus {id} to edit instead of add
          PUT    /api/v1/settings/logins/<id>           any of {service|site, username, password, notes}
          DELETE /api/v1/settings/logins/<id>

While the vault is locked the service still uses whatever is in secrets.env; once unlocked, vault keys win.
A key added here is live at once (no restart): the registry re-reads it and newly Ready brains are published.
"""

from __future__ import annotations

import re

from ..plugins import PluginError, route
from ..secrets import Secrets
from ..vault import NAME_RE, VaultError, mask
from .provider_routes import _publish, _registry

_STATUS = {"locked": "conflict", "no_vault": "conflict", "exists": "conflict", "wrong_passphrase": "forbidden",
           "rate_limited": "rate_limited", "not_found": "not_found", "corrupt": "internal_error",
           "unavailable": "internal_error"}


def _vault(app):
    return app.agent.secrets.vault


def _wrap(call):
    try:
        return call()
    except VaultError as exc:
        raise PluginError(str(exc), _STATUS.get(exc.code, "bad_request")) from None


def _providers(app) -> dict[str, tuple[str, str]]:
    """provider id -> (label, secrets.env name), for every provider that takes a key."""
    reg = _registry(app)
    out = {}
    for pid in reg.ids():
        cfg = reg._entry_cfg(pid)
        if cfg.get("key_name"):
            out[pid] = (cfg.get("label") or pid, cfg["key_name"])
    return out


def _entry(app, pid: str, label: str, name: str) -> dict:
    vault = _vault(app)
    file_value = app.agent.secrets.file_values().get(name)
    if vault.unlocked and (value := vault.secret(name)) is not None:
        configured, source, shown = True, "vault", mask(value)
    elif file_value:
        configured, source, shown = True, "secrets.env", mask(file_value)
    else:
        # Locked and not in secrets.env: the vault may hold it, but nothing is readable until unlock.
        configured, source, shown = False, None, None
    return {"id": pid, "label": label, "name": name, "configured": configured, "masked": shown,
            "source": source, "locked": vault.exists and not vault.unlocked}


def _view(app) -> dict:
    vault = _vault(app)
    providers = _providers(app)
    names = {n for _, n in providers.values()}
    other = []
    if vault.unlocked:
        other = [{"name": n, "masked": vault.key_masked(n)} for n in vault.key_names() if n not in names]
    return {"keys": [_entry(app, pid, label, name) for pid, (label, name) in providers.items()],
            "other_secrets": other, **_state(vault)}


def _state(vault) -> dict:
    """Whether a vault exists and whether it is locked. Before one is made: exists false, plain words, no steps."""
    out = {"exists": vault.exists, "locked": not vault.unlocked,
           "vault_exists": vault.exists, "vault_locked": not vault.unlocked}
    if not vault.exists:
        out["message"] = "No vault has been set up yet. Choose a passphrase to create your vault."
    return out


def _status(app, req, node, match):
    return _state(_vault(app))


# The apps' provider ids that differ from the service's own ids.
_ALIASES = {"xai": "grok", "moonshot": "kimi", "google": "gemini", "anthropic": "claude_agent"}


def _target(app, body: dict) -> tuple[str, str, str]:
    """(provider id or "", label, secrets.env name) from {provider} or {name}. An app's own provider id
    (xai, moonshot, google, anthropic) or its `secret_name` resolves to the same key as the service's id."""
    providers = _providers(app)
    pid = str(body.get("provider") or "").strip().lower()
    pid = _ALIASES.get(pid, pid)
    name = str(body.get("name") or body.get("secret_name") or "").strip()
    if pid:
        if pid in providers:
            return pid, providers[pid][0], providers[pid][1]
        if not name:
            raise PluginError(f"{pid!r} is not a provider that takes a key.", "not_found")
        # a provider that has no key of its own here (e.g. chatgpt): save under the secret name instead
    if not re.match(NAME_RE, name):
        raise PluginError("Say which key: a provider id, or a secret name like XAI_API_KEY.")
    for p, (label, n) in providers.items():
        if n == name:
            return p, label, n
    return "", name, name


def _keys(app, req, node, match):
    if req.method.upper() == "GET":
        return _view(app)
    body = app._body(req)
    pid, label, name = _target(app, body)
    key = body.get("key")
    if key is None or (isinstance(key, str) and not key.strip()):
        return _remove(app, node, pid, label, name)
    if not isinstance(key, str):
        raise PluginError("The key must be text.")
    _wrap(lambda: _vault(app).set_key(name, key))
    app._record("vault_key_set", node, name=name)
    _publish(app, _registry(app))
    return {"key": _entry(app, pid, label, name)}


def _remove(app, node, pid, label, name):
    gone = _wrap(lambda: _vault(app).remove_key(name))
    app._record("vault_key_removed", node, name=name, removed=gone)
    note = None
    if app.agent.secrets.file_values().get(name):
        note = "It is still in secrets.env; delete that line there too."
    return {"key": _entry(app, pid, label, name), "removed": gone, **({"note": note} if note else {})}


def _key_delete(app, req, node, match):
    body = app._body(req) if req.body.strip() else {}
    if match is not None and match.groups() and match.group(1):
        body = {"provider": match.group(1)}
    pid, label, name = _target(app, body)
    return _remove(app, node, pid, label, name)


def _unlock(app, req, node, match):
    body = app._body(req)
    passphrase = body.get("passphrase")
    if not isinstance(passphrase, str) or not passphrase:
        raise PluginError("Send the vault passphrase.")
    vault = _vault(app)
    created = False
    if body.get("create") is True:
        _wrap(lambda: vault.create(passphrase))
        created = True
    if not vault.unlocked:
        _wrap(lambda: vault.unlock(passphrase))
    app._record("vault_unlocked", node, created=created)
    _publish(app, _registry(app))
    return {"vault_locked": False, "created": created, "keys": _view(app)["keys"]}


def _lock(app, req, node, match):
    _vault(app).lock()
    app._record("vault_locked", node)
    return {"vault_locked": True}


def _import_env(app, req, node, match):
    secrets = app.agent.secrets
    values = Secrets(secrets.path).file_values()      # a fresh read: only what is in the plaintext file
    result = _wrap(lambda: _vault(app).import_env(values))
    app._record("vault_imported_env", node, imported=result["imported"], already=result["already_in_vault"])
    _publish(app, _registry(app))
    return {**result, "file": secrets.display_path,
            "next_step": f"Your keys are now in the vault. Delete {secrets.display_path} yourself once you have "
                         f"checked they work — TolkienAI never deletes it for you."}


# -- logins ---------------------------------------------------------------
def _login_view(entry: dict) -> dict:
    """Add the client's field names (site, masked_password, updated_at) next to the existing ones."""
    return {**entry, "site": entry["service"], "masked_password": entry["masked"],
            "updated_at": entry["updated"], "source": "vault"}


def _service_field(body: dict) -> str:
    """`service`, or its client-side alias `site`."""
    value = body.get("service")
    if value is None:
        value = body.get("site")
    return value


def _logins(app, req, node, match):
    vault = _vault(app)
    if req.method.upper() == "GET":
        entries = _wrap(vault.logins) if vault.unlocked else []
        return {"logins": [_login_view(e) for e in entries], "vault_exists": vault.exists,
                "vault_locked": not vault.unlocked}
    body = app._body(req)
    if req.method.upper() == "PUT" and body.get("id"):
        return _edit_login(app, node, str(body["id"]), body)
    lid = _wrap(lambda: vault.add_login(_service_field(body), body.get("username"), body.get("password"),
                                         body.get("notes")))
    app._record("vault_login_added", node, login=lid, service=str(_service_field(body))[:80])
    return {"login": _login_view(next(l for l in vault.logins() if l["id"] == lid))}


def _edit_login(app, node, lid: str, body: dict) -> dict:
    vault = _vault(app)
    _wrap(lambda: vault.edit_login(lid, _service_field(body), body.get("username"), body.get("password"),
                                    body.get("notes")))
    app._record("vault_login_edited", node, login=lid,
                fields=sorted(k for k in ("service", "site", "username", "password", "notes")
                              if body.get(k) is not None))
    return {"login": _login_view(next(l for l in vault.logins() if l["id"] == lid))}


def _login_one(app, req, node, match):
    vault, lid = _vault(app), match.group(1)
    if req.method.upper() == "DELETE":
        gone = _wrap(lambda: vault.remove_login(lid))
        if not gone:
            raise PluginError("There is no such login.", "not_found")
        app._record("vault_login_removed", node, login=lid)
        return {"removed": lid}
    body = app._body(req)
    return _edit_login(app, node, lid, body)


_PID = r"([a-z0-9][a-z0-9_-]{0,31})"
VAULT_ROUTES = [
    route("GET", r"/api/v1/settings/keys", "approvals", _keys, "provider keys, masked, + whether the vault is locked"),
    route("GET", r"/api/v1/vault/status", "approvals", _status, "does a vault exist, and is it locked"),
    route("PUT", r"/api/v1/settings/keys", "approvals", _keys, "set a provider key (empty key removes it)"),
    route("DELETE", r"/api/v1/settings/keys", "approvals", _key_delete, "remove a provider key"),
    route("DELETE", r"/api/v1/settings/keys/" + _PID, "approvals", _key_delete, "remove one provider's key"),
    route("POST", r"/api/v1/settings/keys/unlock", "approvals", _unlock, "unlock (or create) the vault"),
    route("POST", r"/api/v1/settings/keys/lock", "approvals", _lock, "lock the vault: drop decrypted keys"),
    route("POST", r"/api/v1/settings/keys/import-env", "approvals", _import_env, "migrate secrets.env into the vault"),
    route("GET", r"/api/v1/settings/logins", "approvals", _logins, "stored logins, masked"),
    route("POST", r"/api/v1/settings/logins", "approvals", _logins, "add a login"),
    route("PUT", r"/api/v1/settings/logins", "approvals", _logins, "add (no id) or edit (id in body) a login -- the client's collection contract"),
    route("PUT", r"/api/v1/settings/logins/(lg-[0-9a-f]{8})", "approvals", _login_one, "edit a login"),
    route("DELETE", r"/api/v1/settings/logins/(lg-[0-9a-f]{8})", "approvals", _login_one, "remove a login"),
]
