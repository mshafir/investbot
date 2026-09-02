"""Settings loaded from the environment / .env file."""
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Field names map to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    #: Which connector in brokers.REGISTRY talks to the brokerage.
    broker: str = "schwab"
    schwab_app_key: str
    schwab_app_secret: str
    schwab_callback_url: str = "https://127.0.0.1:8182"
    token_path: Path = Path("~/.investbot/token.json")
    risk_config_path: Path = Path("risk.toml")

    @field_validator("token_path")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        return v.expanduser().resolve()


def load_settings(**overrides) -> Settings:
    """Build Settings, allowing test overrides such as ``_env_file=None``."""
    return Settings(**overrides)
