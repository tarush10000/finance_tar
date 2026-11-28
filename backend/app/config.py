"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT_DIR / ".env"


class Settings(BaseSettings):
    """Centralized settings for backend, database, providers, and Telegram bot."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_api_key: str = Field(default="", alias="telegram_api_key")
    allowed_telegram_chat_ids: str = Field(default="", alias="ALLOWED_TELEGRAM_CHAT_IDS")
    telegram_webhook_secret: str = Field(default="", alias="TELEGRAM_WEBHOOK_SECRET")

    # MongoDB Atlas
    mongodb_uri: str = Field(default="", alias="MONGODB_URI")
    mongodb_db_name: str = Field(default="investment_monitor", alias="MONGODB_DB_NAME")

    # Stock data comes from Yahoo Finance (yfinance) by default. FYERS is an opt-in alternative.
    use_fyers: bool = Field(default=False, alias="USE_FYERS")
    fyers_app_id: str = Field(default="", alias="FYERS_APP_ID")
    fyers_secret_key: str = Field(default="", alias="FYERS_SECRET_KEY")
    fyers_redirect_uri: str = Field(default="", alias="FYERS_REDIRECT_URI")
    fyers_access_token: str = Field(default="", alias="FYERS_ACCESS_TOKEN")

    # Zerodha Kite Connect (https://kite.trade) - used to import demat holdings, ETFs and MF holdings
    zerodha_api_key: str = Field(default="", alias="ZERODHA_API_KEY")
    zerodha_api_secret: str = Field(default="", alias="ZERODHA_API_SECRET")

    # Optional alternatives
    upstox_api_key: str = Field(default="", alias="UPSTOX_API_KEY")
    upstox_api_secret: str = Field(default="", alias="UPSTOX_API_SECRET")
    upstox_access_token: str = Field(default="", alias="UPSTOX_ACCESS_TOKEN")
    angel_api_key: str = Field(default="", alias="ANGEL_API_KEY")
    angel_client_id: str = Field(default="", alias="ANGEL_CLIENT_ID")

    # Backend & Security & Vercel
    backend_host: str = Field(default="0.0.0.0", alias="BACKEND_HOST")
    backend_port: int = Field(default=8000, alias="BACKEND_PORT")
    backend_base_url: str = Field(default="http://localhost:8000", alias="BACKEND_BASE_URL")
    backend_api_key: str = Field(default="", alias="BACKEND_API_KEY")
    cron_secret: str = Field(default="", alias="CRON_SECRET")
    vercel: str = Field(default="", alias="VERCEL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    timezone: str = Field(default="Asia/Kolkata", alias="TIMEZONE")

    # Financial Defaults
    risk_free_rate_annual: float = Field(default=0.065, alias="RISK_FREE_RATE_ANNUAL")
    default_benchmark_symbol: str = Field(default="^NSEI", alias="DEFAULT_BENCHMARK_SYMBOL")

    # Calculation Versioning
    calculation_version: str = "1.0.0"

    @property
    def resolved_telegram_token(self) -> str:
        """Return the configured Telegram bot token from either env var."""
        return (self.telegram_bot_token or self.telegram_api_key or "").strip()

    @property
    def allowed_chat_id_list(self) -> List[int]:
        """Parse comma-separated allowed Telegram chat IDs."""
        raw = self.allowed_telegram_chat_ids.strip()
        if not raw:
            return []
        result: List[int] = []
        for part in raw.split(","):
            part = part.strip()
            if part:
                try:
                    result.append(int(part))
                except ValueError:
                    continue
        return result

    @property
    def is_zerodha_configured(self) -> bool:
        return bool(self.zerodha_api_key.strip() and self.zerodha_api_secret.strip())

    @property
    def is_fyers_configured(self) -> bool:
        return bool(self.fyers_app_id.strip() and self.fyers_access_token.strip())

    @property
    def is_mongo_configured(self) -> bool:
        return bool(self.mongodb_uri.strip())

    @property
    def is_vercel(self) -> bool:
        return self.vercel.strip() in ("1", "true", "TRUE", "yes")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
