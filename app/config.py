"""Environment settings (pydantic-settings). See docs/SPEC.md section 14."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://shiftfill:shiftfill@localhost:5432/shiftfill"
    redis_url: str = "redis://localhost:6379/0"

    llm_provider: Literal["ollama", "groq", "fake"] = "ollama"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model_parser: str = "qwen2.5:7b-instruct"
    llm_model_classifier: str = "qwen2.5:7b-instruct"
    llm_model_drafter: str = "qwen2.5:7b-instruct"
    llm_max_rpm_per_model: int = 8
    llm_max_retries: int = 3
    llm_timeout_seconds: float = 60.0
    llm_cache_evals: bool = True
    llm_cache_dir: str = "evals/.cache"
    # Free tiers cost $0. Set these to a paid model's price to see what it *would* cost.
    llm_price_in_per_mtok: float = 0.0
    llm_price_out_per_mtok: float = 0.0

    sms_mode: Literal["MOCK", "TWILIO"] = "MOCK"
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    public_base_url: str = "http://localhost:8000"

    agency_timezone: str = "America/New_York"
    offer_timeout_minutes: int = 10
    offer_batch_size: int = 3
    max_candidates: int = 10
    no_show_grace_minutes: int = 15
    parser_confidence_threshold: float = 0.8
    week_start_day: int = 0  # 0 = Monday; overtime week boundary
    cors_origins: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
