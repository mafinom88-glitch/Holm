from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HOLM_", env_file=".env", extra="ignore")

    telegram_token: str = ""
    telegram_chat_ids: str = ""
    scan_interval_seconds: int = Field(default=60, ge=15, le=3600)
    crypto_symbols_per_cycle: int = Field(default=12, ge=1, le=100)
    fx_scan_interval_seconds: int = Field(default=3600, ge=300, le=86400)
    fx_symbols_per_cycle: int = Field(default=1, ge=1, le=10)
    min_signal_score: int = Field(default=75, ge=50, le=100)
    max_market_data_age_seconds: int = Field(default=180, ge=30, le=3600)
    binance_base_url: str = "https://api.binance.com"
    binance_futures_base_url: str = "https://fapi.binance.com"
    fx_provider: str = ""
    fx_api_key: str = ""
    news_api_key: str = ""
    news_scan_interval_seconds: int = Field(default=900, ge=300, le=3600)
    log_level: str = "INFO"
    timezone: str = "UTC"

    @property
    def allowed_chat_ids(self) -> set[int]:
        values = {part.strip() for part in self.telegram_chat_ids.split(",") if part.strip()}
        return {int(value) for value in values}
