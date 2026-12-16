"""Provider credentials. Loaded only inside administrator processes, never serialised."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr

from cloud_gpu_controller.policy import check_admin_only_file


class CredentialError(RuntimeError):
    pass


class ProviderCredential:
    """A secret read from an administrator-owned file. ``repr`` and ``str`` never show it."""

    __slots__ = ("_path", "_secret")

    def __init__(self, path: Path) -> None:
        self._path = path
        self._secret: SecretStr | None = None

    @property
    def configured(self) -> bool:
        return self._path.is_file()

    def reveal(self) -> str:
        if self._secret is None:
            if not self._path.is_file():
                raise CredentialError(f"credential file not found: {self._path}")
            check_admin_only_file(self._path, "credential file")
            value = self._path.read_text(encoding="utf-8").strip()
            if not value:
                raise CredentialError("credential file is empty")
            self._secret = SecretStr(value)
        return self._secret.get_secret_value()

    def __repr__(self) -> str:
        return f"ProviderCredential(path={self._path.name!r}, value=<redacted>)"

    __str__ = __repr__

    def __reduce__(self) -> object:
        raise TypeError("credentials cannot be pickled")
