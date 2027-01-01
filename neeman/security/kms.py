"""KMS / key-escrow integration for NE'EMAN encryption-at-rest keys.

Encryption keys are 32-byte AES-256 keys. ``KmsEnvelopeKeyProvider`` keeps
only KMS-wrapped key material on disk and asks the injected KMS client to
unwrap it; plaintext key bytes are returned in memory and never persisted.
"""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any


_PURPOSE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ENV_KEY_NAMES = {
    "memory": "NEEMAN_MEMORY_KEY",
    "storage": "NEEMAN_STORAGE_KEY",
    "audit": "NEEMAN_AUDIT_KEY",
}
_ENV_KMS_ID_NAMES = {
    "memory": "NEEMAN_KMS_MEMORY_KEY_ID",
    "storage": "NEEMAN_KMS_STORAGE_KEY_ID",
    "audit": "NEEMAN_KMS_AUDIT_KEY_ID",
}
_MAX_WRAPPED_KEY_BYTES = 4096


def _validate_purpose(purpose: Any) -> str:
    if not isinstance(purpose, str) or not _PURPOSE_RE.match(purpose):
        raise ValueError(
            "purpose must be a lowercase identifier like memory, storage or audit."
        )
    return purpose


def _decode_encoded_key(encoded: Any, *, label: str = "key") -> bytes:
    if not isinstance(encoded, (str, bytes)):
        raise TypeError(f"{label} must be a base64 string.")
    raw = encoded.encode("utf-8") if isinstance(encoded, str) else encoded
    try:
        padded = raw + b"=" * (-len(raw) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
    except Exception as exc:
        raise ValueError(
            f"{label} must be URL-safe base64 encoding of 32 random bytes."
        ) from exc
    if len(decoded) != 32:
        raise ValueError(f"{label} must decode to exactly 32 bytes.")
    return decoded


class KeyProvider:
    """Base interface for retrieving purpose-bound AES-256 keys."""

    def get_key(self, purpose: str) -> bytes:
        raise NotImplementedError

    def get_key_encoded(self, purpose: str) -> str:
        material = self.get_key(purpose)
        if not isinstance(material, (bytes, bytearray)) or len(material) != 32:
            raise RuntimeError("KeyProvider returned invalid key material.")
        return base64.urlsafe_b64encode(bytes(material)).decode("ascii")


def resolve_key_from_provider(provider: Any, purpose: str) -> str:
    """Resolve a base64url 32-byte key string from a provider-like object."""
    if provider is None:
        raise ValueError("key_provider cannot be None.")
    purpose = _validate_purpose(purpose)
    if callable(getattr(provider, "get_key_encoded", None)):
        encoded = provider.get_key_encoded(purpose)
        if not isinstance(encoded, str) or not encoded.strip():
            raise ValueError("KeyProvider returned an empty encoded key.")
        _decode_encoded_key(encoded, label=purpose)
        return encoded.strip()
    get_key = getattr(provider, "get_key", None)
    if not callable(get_key):
        raise TypeError(
            "key_provider must expose get_key_encoded or get_key."
        )
    material = get_key(purpose)
    if isinstance(material, str) and material.strip():
        _decode_encoded_key(material, label=purpose)
        return material.strip()
    if isinstance(material, (bytes, bytearray)) and len(material) == 32:
        return base64.urlsafe_b64encode(bytes(material)).decode("ascii")
    raise ValueError(
        "key_provider.get_key() must return 32 raw bytes or a base64url key string."
    )


class EnvKeyProvider(KeyProvider):
    """Key provider backed by the existing purpose-specific environment vars."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ if environ is not None else os.environ

    def get_key(self, purpose: str) -> bytes:
        purpose = _validate_purpose(purpose)
        env_name = _ENV_KEY_NAMES.get(purpose)
        if env_name is None:
            raise ValueError(f"Unsupported key purpose for EnvKeyProvider: {purpose}")
        value = self._environ.get(env_name)
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(f"Required key environment variable is missing: {env_name}")
        return _decode_encoded_key(value.strip(), label=env_name)


class KmsEnvelopeKeyProvider(KeyProvider):
    """Retrieve encryption keys through a KMS client with local wrapped-key escrow.

    The KMS client is any boto3-style object exposing ``generate_data_key`` and
    ``decrypt``. Only the KMS ciphertext blob is written to ``wrapped_dir``.
    """

    def __init__(
        self,
        client: Any,
        key_ids: Mapping[str, str],
        wrapped_dir: str | Path,
        *,
        application: str = "neeman",
    ) -> None:
        if client is None or not callable(
            getattr(client, "generate_data_key", None)
        ) or not callable(getattr(client, "decrypt", None)):
            raise TypeError(
                "KMS client must expose callable generate_data_key and decrypt methods."
            )
        if not isinstance(key_ids, Mapping) or not key_ids:
            raise ValueError("key_ids must be a non-empty mapping of purpose to key ID.")
        normalized_ids: dict[str, str] = {}
        for purpose, key_id in key_ids.items():
            checked_purpose = _validate_purpose(purpose)
            if not isinstance(key_id, str) or not key_id.strip():
                raise ValueError(f"KMS key ID for purpose '{purpose}' cannot be empty.")
            normalized_ids[checked_purpose] = key_id.strip()
        if not isinstance(wrapped_dir, (str, Path)) or not str(wrapped_dir).strip():
            raise ValueError("wrapped_dir must be a non-empty path.")
        if not isinstance(application, str) or not application.strip():
            raise ValueError("application cannot be empty.")

        self.client = client
        self.key_ids = normalized_ids
        self.wrapped_dir = Path(wrapped_dir)
        self.application = application.strip()

    @classmethod
    def from_env(
        cls,
        client: Any,
        wrapped_dir: str | Path | None = None,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> "KmsEnvelopeKeyProvider":
        env = environ if environ is not None else os.environ
        directory = wrapped_dir if wrapped_dir is not None else env.get(
            "NEEMAN_KMS_WRAPPED_KEY_DIR"
        )
        if directory is None or not str(directory).strip():
            raise ValueError(
                "wrapped_dir is required (or set NEEMAN_KMS_WRAPPED_KEY_DIR)."
            )
        key_ids = {
            purpose: env[env_name]
            for purpose, env_name in _ENV_KMS_ID_NAMES.items()
            if env.get(env_name)
        }
        generic_key_id = env.get("NEEMAN_KMS_KEY_ID")
        if generic_key_id:
            for purpose in ("storage", "audit", "memory"):
                key_ids.setdefault(purpose, generic_key_id)
        if not key_ids:
            raise ValueError(
                "No KMS key IDs configured; set NEEMAN_KMS_KEY_ID or purpose-specific IDs."
            )
        return cls(client=client, key_ids=key_ids, wrapped_dir=directory)

    def _context(self, purpose: str) -> dict[str, str]:
        return {"application": self.application, "purpose": purpose}

    @staticmethod
    def _response_value(response: Any, field_name: str) -> Any:
        if isinstance(response, Mapping) and field_name in response:
            return response[field_name]
        raise RuntimeError(
            f"KMS response is missing required field: {field_name}"
        )

    @staticmethod
    def _validate_plaintext(value: Any) -> bytes:
        if not isinstance(value, (bytes, bytearray)):
            raise RuntimeError("KMS returned non-bytes plaintext key material.")
        material = bytes(value)
        if len(material) != 32:
            raise RuntimeError("KMS returned key material with invalid length.")
        return material

    def _wrapped_path(self, purpose: str) -> Path:
        return self.wrapped_dir / f"{purpose}.key"

    def _ensure_directory(self) -> None:
        self.wrapped_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.wrapped_dir, 0o700)
        except OSError:
            pass

    def _read_wrapped(self, purpose: str) -> bytes:
        path = self._wrapped_path(purpose)
        if path.is_symlink():
            raise RuntimeError(
                f"Refusing to read wrapped key symlink for purpose '{purpose}'."
            )
        if not path.is_file():
            raise RuntimeError(
                f"Wrapped key file is missing for purpose '{purpose}'."
            )
        size = path.stat().st_size
        if size < 1 or size > _MAX_WRAPPED_KEY_BYTES:
            raise RuntimeError(
                f"Wrapped key file has invalid size for purpose '{purpose}'."
            )
        return path.read_bytes()

    def _decrypt_wrapped(self, purpose: str, blob: bytes) -> bytes:
        try:
            response = self.client.decrypt(
                CiphertextBlob=blob,
                EncryptionContext=self._context(purpose),
            )
        except Exception as exc:
            raise RuntimeError(
                f"KMS decrypt failed for purpose '{purpose}': {exc}"
            ) from exc
        return self._validate_plaintext(
            self._response_value(response, "Plaintext")
        )

    def _generate_wrapped(self, purpose: str) -> tuple[bytes, bytes]:
        try:
            response = self.client.generate_data_key(
                KeyId=self.key_ids[purpose],
                KeySpec="AES_256",
                EncryptionContext=self._context(purpose),
            )
        except Exception as exc:
            raise RuntimeError(
                f"KMS generate_data_key failed for purpose '{purpose}': {exc}"
            ) from exc
        plaintext = self._validate_plaintext(
            self._response_value(response, "Plaintext")
        )
        ciphertext = self._response_value(response, "CiphertextBlob")
        if not isinstance(ciphertext, (bytes, bytearray)) or not ciphertext:
            raise RuntimeError("KMS returned invalid ciphertext blob.")
        if len(ciphertext) > _MAX_WRAPPED_KEY_BYTES:
            raise RuntimeError("KMS returned oversized ciphertext blob.")
        return plaintext, bytes(ciphertext)

    def _write_wrapped_exclusive(self, purpose: str, blob: bytes) -> bool:
        self._ensure_directory()
        path = self._wrapped_path(purpose)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileExistsError:
            return False
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return True
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def get_key(self, purpose: str) -> bytes:
        purpose = _validate_purpose(purpose)
        if purpose not in self.key_ids:
            raise ValueError(f"No KMS key ID configured for purpose: {purpose}")
        path = self._wrapped_path(purpose)
        if path.exists():
            return self._decrypt_wrapped(purpose, self._read_wrapped(purpose))
        plaintext, ciphertext = self._generate_wrapped(purpose)
        if self._write_wrapped_exclusive(purpose, ciphertext):
            return plaintext
        # Another process created the wrapped key first; use the persisted key.
        return self._decrypt_wrapped(purpose, self._read_wrapped(purpose))
