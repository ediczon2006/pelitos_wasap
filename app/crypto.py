"""AES-256-GCM authenticated encryption, key-version keyring, and constant-time comparisons."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AES_KEY_BYTES = 32
GCM_IV_BYTES = 12
GCM_TAG_BYTES = 16


class CryptoError(ValueError):
    """Raised when encryption/decryption fails or keys/tags are invalid."""


def decode_aes256_key(key_b64: str, env_name: str = "ENCRYPTION_KEY") -> bytes:
    """Decode and validate a base64-encoded 32-byte (256-bit) key."""
    if not key_b64 or not key_b64.strip():
        raise CryptoError(
            f"{env_name} es obligatoria. Genérala con: "
            'python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"'
        )
    try:
        raw = base64.b64decode(key_b64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CryptoError(f"{env_name} no es una cadena base64 válida.") from exc

    if len(raw) != AES_KEY_BYTES:
        raise CryptoError(
            f"{env_name} debe decodificar exactamente a {AES_KEY_BYTES} bytes (recibidos: {len(raw)})."
        )
    return raw


def timing_safe_equal(value_a: str, value_b: str) -> bool:
    """
    Constant-time comparison over equal-length SHA-256 digests so neither content
    nor string length leaks through timing side-channels.
    """
    digest_a = hashlib.sha256(value_a.encode("utf-8")).digest()
    digest_b = hashlib.sha256(value_b.encode("utf-8")).digest()
    return hmac.compare_digest(digest_a, digest_b)


@dataclass(frozen=True)
class EncryptedEnvelope:
    iv_b64: str
    ciphertext_b64: str
    auth_tag_b64: str
    key_version: int


class EncryptionManager:
    """
    AES-256-GCM encryption manager with 12-byte random IV per encryption,
    explicit 16-byte authentication tag storage, and multi-version keyring for rotation.
    """

    def __init__(
        self,
        primary_key_b64: str,
        primary_version: int = 1,
        historical_keys_b64: dict[int, str] | None = None,
    ) -> None:
        if primary_version < 1:
            raise CryptoError("key_version debe ser un entero positivo >= 1.")

        self.primary_version = primary_version
        self._keyring: dict[int, bytes] = {
            primary_version: decode_aes256_key(primary_key_b64, "ENCRYPTION_KEY")
        }
        for ver, k_b64 in (historical_keys_b64 or {}).items():
            self._keyring[int(ver)] = decode_aes256_key(k_b64, f"HISTORICAL_KEY_v{ver}")

    def encrypt_str(
        self,
        plaintext: str,
        aad: str | None = None,
    ) -> EncryptedEnvelope:
        """Encrypt UTF-8 plaintext with a fresh 12-byte random IV and return separated ciphertext + 16B tag."""
        iv = os.urandom(GCM_IV_BYTES)
        key = self._keyring[self.primary_version]
        aesgcm = AESGCM(key)
        aad_bytes = aad.encode("utf-8") if aad else None

        combined = aesgcm.encrypt(iv, plaintext.encode("utf-8"), aad_bytes)
        ciphertext = combined[:-GCM_TAG_BYTES]
        auth_tag = combined[-GCM_TAG_BYTES:]

        return EncryptedEnvelope(
            iv_b64=base64.b64encode(iv).decode("ascii"),
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
            auth_tag_b64=base64.b64encode(auth_tag).decode("ascii"),
            key_version=self.primary_version,
        )

    def decrypt_str(
        self,
        envelope: EncryptedEnvelope,
        aad: str | None = None,
    ) -> str:
        """Verify 16-byte GCM authentication tag and decrypt UTF-8 plaintext."""
        key = self._keyring.get(envelope.key_version)
        if key is None:
            raise CryptoError(f"Versión de clave desconocida: v{envelope.key_version}.")

        try:
            iv = base64.b64decode(envelope.iv_b64, validate=True)
            ciphertext = base64.b64decode(envelope.ciphertext_b64, validate=True)
            auth_tag = base64.b64decode(envelope.auth_tag_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise CryptoError("Datos cifrados corruptos (base64 inválido).") from exc

        if len(iv) != GCM_IV_BYTES:
            raise CryptoError("Longitud de IV inválida para AES-256-GCM.")
        if len(auth_tag) != GCM_TAG_BYTES:
            raise CryptoError("Longitud de auth_tag inválida para AES-256-GCM.")

        aesgcm = AESGCM(key)
        aad_bytes = aad.encode("utf-8") if aad else None
        try:
            plaintext_bytes = aesgcm.decrypt(iv, ciphertext + auth_tag, aad_bytes)
        except InvalidTag as exc:
            raise CryptoError(
                "Fallo de autenticación AES-256-GCM: clave incorrecta o datos alterados."
            ) from exc

        return plaintext_bytes.decode("utf-8")

    def encrypt_json(self, data: dict[str, Any], aad: str | None = None) -> EncryptedEnvelope:
        serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return self.encrypt_str(serialized, aad=aad)

    def decrypt_json(self, envelope: EncryptedEnvelope, aad: str | None = None) -> dict[str, Any]:
        raw = self.decrypt_str(envelope, aad=aad)
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise CryptoError("El bloque cifrado no contiene un objeto JSON válido.")
        return parsed
