from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HOLM_", env_file=".env", extra="ignore")

    telegram_token: str = ""
    telegram_chat_ids: str = ""
    scan_interval_seconds: int = Field(default=60, ge=15, le=3600)
    crypto_symbols_per_cycle: int = Field(default=19, ge=1, le=100)
    scan_worker_count: int = Field(default=15, ge=1, le=15)
    analysis_timeout_seconds: int = Field(default=12, ge=3, le=30)
    order_flow_weight_budget: int = Field(default=100, ge=0, le=1000)
    engine_health_interval_seconds: int = Field(default=30, ge=10, le=300)
    min_futures_quote_volume_usdt: float = Field(default=50_000_000, ge=0)
    min_listing_age_days: int = Field(default=90, ge=0, le=3650)
    max_futures_symbols: int = Field(default=30, ge=5, le=100)
    min_signal_score: int = Field(default=75, ge=50, le=100)
    max_market_data_age_seconds: int = Field(default=180, ge=30, le=3600)
    binance_futures_base_url: str = "https://fapi.binance.com"
    news_api_key: str = ""
    news_scan_interval_seconds: int = Field(default=900, ge=300, le=3600)
    log_level: str = "INFO"
    timezone: str = "UTC"

    @property
    def allowed_chat_ids(self) -> set[int]:
        values = {part.strip() for part in self.telegram_chat_ids.split(",") if part.strip()}
        return {int(value) for value in values}
