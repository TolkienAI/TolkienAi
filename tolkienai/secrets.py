"""Secrets loader.

Reads KEY=VALUE lines from ~/.tolkienai/secrets.env. Values are never logged,
printed or put in an exception message; `redact()` scrubs them from any text.
"""

from __future__ import annotations

from pathlib import Path

from . import hostos, paths, vault as vault_mod


class SecretsError(Exception):
    pass


class Secrets:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.secrets_file()
        self._values: dict[str, str] = {}
        self.loaded = False
        self.problem: str | None = None
        self._load()

    def _load(self) -> None:
        try:
            self.path.stat()
        except FileNotFoundError:
            self.problem = "secrets file not found"
            return
        try:
            others = hostos.readable_by_others(self.path)
        except OSError:
            others = ["unknown"]          # cannot tell who can read it = fail closed
        if others:
            # Fail closed: a secrets file other users can read is not a secrets file.
            self.problem = ("secrets file is readable by other users (want mode 600)" if not hostos.IS_WINDOWS
                            else "secrets file is readable by other users (want owner-only access: "
                                 "run `tolkienai secure-secrets`)")
            return
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            self.problem = f"secrets file unreadable ({exc.__class__.__name__})"
            return
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key.strip() and value:
                self._values[key.strip()] = value
        self.loaded = True

    @property
    def vault(self) -> "vault_mod.Vault":
        """The vault beside this secrets file (the one process-wide instance for that file)."""
        return vault_mod.shared(vault_mod.vault_path_for(self.path))

    def file_values(self) -> dict[str, str]:
        """Only what is in the plaintext secrets.env (used by the migration and the status view)."""
        return dict(self._values)

    def _merged(self) -> dict[str, str]:
        """secrets.env overlaid by the vault's keys while the vault is unlocked (the vault wins). Read live on
        every call, so unlocking or adding a key needs no restart and no reload."""
        return {**self._values, **self.vault.overlay()}

    def get(self, name: str) -> str | None:
        return self._merged().get(name)

    def has(self, name: str) -> bool:
        return name in self._merged()

    def names(self) -> list[str]:
        return sorted(self._merged())

    @property
    def display_path(self) -> str:
        """The secrets file as the owner sees it: the home directory shown as ~, never the resolved username."""
        try:
            return "~/" + self.path.relative_to(Path.home()).as_posix()
        except ValueError:
            return str(self.path)

    def redact(self, text: str) -> str:
        for value in [*self._values.values(), *self.vault.secret_values()]:
            if len(value) >= 6 and value in text:
                text = text.replace(value, "[REDACTED]")
        return text

    def __repr__(self) -> str:  # never show values
        return f"Secrets(path={str(self.path)!r}, names={self.names()!r})"
