from app.config import Settings
from app.sms.base import SmsSender
from app.sms.mock import MockSms
from app.sms.twilio import TwilioSms


def make_sms(settings: Settings) -> SmsSender:
    if settings.sms_mode == "TWILIO":
        return TwilioSms(
            settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_from_number
        )
    return MockSms()
