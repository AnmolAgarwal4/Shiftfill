"""SMS provider interface. Messages are stored in the DB by the caller, for both modes."""

from typing import Protocol


class SmsSender(Protocol):
    mode: str

    async def send(self, to: str, body: str) -> str:
        """Send an SMS and return the provider's message id."""
        ...
