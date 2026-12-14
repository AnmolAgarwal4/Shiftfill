"""Twilio Programmable Messaging over plain HTTPS (no SDK needed), plus webhook signatures."""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping

import httpx


class TwilioSms:
    mode = "TWILIO"

    def __init__(self, account_sid: str, auth_token: str, from_number: str) -> None:
        if not (account_sid and auth_token and from_number):
            raise ValueError("SMS_MODE=TWILIO needs TWILIO_ACCOUNT_SID/AUTH_TOKEN/FROM_NUMBER")
        self.sid, self.token, self.from_number = account_sid, auth_token, from_number

    async def send(self, to: str, body: str) -> str:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json"
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                url,
                data={"To": to, "From": self.from_number, "Body": body},
                auth=(self.sid, self.token),
            )
            r.raise_for_status()
            return str(r.json()["sid"])


def compute_signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """Twilio's scheme: HMAC-SHA1 over the full URL + each POST param (sorted) as key+value."""
    payload = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def validate_signature(
    auth_token: str, url: str, params: Mapping[str, str], signature: str | None
) -> bool:
    if not signature or not auth_token:
        return False
    return hmac.compare_digest(compute_signature(auth_token, url, params), signature)
