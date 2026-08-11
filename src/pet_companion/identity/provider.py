from typing import Protocol


class IdentityProvider(Protocol):
    async def generate_sheet(
        self,
        source: bytes,
        mime_type: str,
    ) -> bytes: ...
