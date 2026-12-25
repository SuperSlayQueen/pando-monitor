"""Конфигурация приложения. Все секреты — только из окружения/.env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict, EnvSettingsSource, DotEnvSettingsSource

from app.classifier.models import Category

BASE_DIR = Path(__file__).resolve().parents[2]


class PlainAdminIds:
    def prepare_field_value(self, field_name, field, value, value_is_complex):
        if field_name == "admin_ids" and isinstance(value, str) and not value.lstrip().startswith("["):
            return value
        return super().prepare_field_value(field_name, field, value, value_is_complex)


class EnvSource(PlainAdminIds, EnvSettingsSource):
    pass


class DotEnvSource(PlainAdminIds, DotEnvSettingsSource):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    # --- Telegram ---------------------------------------------------------
    bot_token: str = Field(min_length=20)
    target_chat_id: int
    admin_chat_id: int | None = None
    admin_ids: list[int] = Field(default_factory=list)

    source_mode: str = "account"  # account | bot
    telegram_api_id: int | None = None
    telegram_api_hash: str | None = None
    telegram_session: Path = BASE_DIR / "data" / "reader"
    telegram_session_string: str | None = None
    source_poll_interval: int = Field(default=120, ge=60)
    source_request_interval: float = Field(default=3.5, ge=1)
    source_batch_size: int = Field(default=50, ge=1, le=100)
    source_lookback_hours: int = Field(default=24, ge=1, le=168)

    # --- Topics (ID веток рабочего чата) ---------------------------------
    graphic_design_topic_id: int | None = None
    infographic_topic_id: int | None = None
    branding_topic_id: int | None = None
    presentation_topic_id: int | None = None
    ai_topic_id: int | None = None

    # --- Поведение --------------------------------------------------------
    max_message_age_days: int = Field(default=7, ge=1)
    message_retention_days: int = Field(default=30, ge=1)
    forward_threshold: int = Field(default=70, ge=0, le=100)
    review_threshold: int = Field(default=50, ge=0, le=100)
    multi_category_mode: str = "primary"  # primary | multiple
    duplicate_similarity_threshold: float = Field(default=0.85, gt=0, le=1)
    duplicate_lookback_days: int = Field(default=14, ge=1)
    send_header_card: bool = True

    # --- AI (по умолчанию выключен) ---------------------------------------
    ai_classification_enabled: bool = False
    ai_api_key: str | None = None
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"

    # --- Инфраструктура ---------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./data/leadjam.sqlite"
    channels_config_path: Path = BASE_DIR / "app" / "config" / "channels.yaml"
    timezone: str = "Europe/Moscow"
    log_level: str = "INFO"
    health_file: Path = BASE_DIR / "data" / "heartbeat"
    health_max_age_seconds: int = 180

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        return init_settings, EnvSource(settings_cls), DotEnvSource(settings_cls, env_file=dotenv_settings.env_file), file_secret_settings

    @field_validator("admin_chat_id", "graphic_design_topic_id", "infographic_topic_id", "branding_topic_id", "presentation_topic_id", "ai_topic_id", "telegram_api_id", mode="before")
    @classmethod
    def _empty_optional(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("source_mode")
    @classmethod
    def _source_mode(cls, value):
        if value not in {"account", "bot"}:
            raise ValueError("SOURCE_MODE must be account or bot")
        return value

    @model_validator(mode="after")
    def _validate_settings(self):
        if self.review_threshold > self.forward_threshold:
            raise ValueError("REVIEW_THRESHOLD must not exceed FORWARD_THRESHOLD")
        if self.admin_chat_id == self.target_chat_id:
            raise ValueError("ADMIN_CHAT_ID must differ from TARGET_CHAT_ID")
        ZoneInfo(self.timezone)
        return self

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return [int(p) for p in value.replace(";", ",").split(",") if p.strip()]
        return value

    @field_validator("multi_category_mode")
    @classmethod
    def _check_mode(cls, value: str) -> str:
        if value not in {"primary", "multiple"}:
            raise ValueError("MULTI_CATEGORY_MODE must be 'primary' or 'multiple'")
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def topic_map(self) -> dict[Category, int | None]:
        return {
            Category.GRAPHIC_DESIGN: self.graphic_design_topic_id,
            Category.INFOGRAPHIC: self.infographic_topic_id,
            Category.BRANDING: self.branding_topic_id,
            Category.PRESENTATION: self.presentation_topic_id,
            Category.AI: self.ai_topic_id,
        }

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.admin_ids

    def safe_dump(self) -> dict[str, object]:
        """Дамп настроек без секретов — безопасно писать в лог."""
        data = self.model_dump()
        for secret in ("bot_token", "ai_api_key", "telegram_api_hash", "telegram_session_string"):
            if data.get(secret):
                data[secret] = "***"
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
