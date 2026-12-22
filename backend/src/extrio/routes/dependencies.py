"""Application-owned resources shared by synchronous route handlers."""

from typing import Protocol

from extrio.config import Settings
from extrio.contracts import ContractBundle
from extrio.credentials import CredentialCipher
from extrio.integrity import LocalEd25519Signer
from extrio.store import Store


class Services(Protocol):
    store: Store
    settings: Settings
    contracts: ContractBundle
    rule_signer: LocalEd25519Signer
    credential_cipher: CredentialCipher
    EXPORT_ITEMS_CAP: int

    def verify_password(self, password: str, encoded: str) -> bool: ...


services: Services
