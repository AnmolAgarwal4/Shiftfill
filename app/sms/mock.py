"""MOCK mode (default): nothing leaves the machine. Replies come from /dev/mock-reply."""

import uuid


class MockSms:
    mode = "MOCK"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, to: str, body: str) -> str:
        self.sent.append((to, body))
        return f"MOCK-OUT-{uuid.uuid4().hex[:16]}"
