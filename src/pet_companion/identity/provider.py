from typing import Protocol


class IdentityProvider(Protocol):
    def generate_sheet(self, source: bytes, mime_type: str) -> bytes:
        raise NotImplementedError
