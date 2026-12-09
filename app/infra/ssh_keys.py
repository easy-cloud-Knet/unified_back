from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@dataclass(frozen=True)
class SshKeyPair:
    private_key_pem: str
    public_key_openssh: str


class SshKeyGenerator(ABC):
    @abstractmethod
    def generate(self) -> SshKeyPair: ...


class RsaSshKeyGenerator(SshKeyGenerator):
    """Control pkg/ssh/keygen.go 와 같은 RSA 4096 / PKCS#1 PEM (Guacamole가 읽는 형식)."""

    def __init__(self, bits: int = 4096):
        self._bits = bits

    def generate(self) -> SshKeyPair:
        key = rsa.generate_private_key(public_exponent=65537, key_size=self._bits)
        private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                    serialization.NoEncryption()).decode()
        public = key.public_key().public_bytes(serialization.Encoding.OpenSSH,
                                               serialization.PublicFormat.OpenSSH).decode()
        return SshKeyPair(private, public)
