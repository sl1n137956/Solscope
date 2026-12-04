from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(ROOT / '.env', ROOT / 'backend' / '.env'), extra='ignore')

    data_mode: Literal['demo', 'live'] = 'demo'
    database_url: str = 'postgresql://solana:solana@127.0.0.1:55432/solana'
    redis_url: str = 'redis://127.0.0.1:56379/0'
    jupiter_api_key: str = ''
    solana_rpc_url: str = 'https://api.mainnet-beta.solana.com'
    poll_seconds: int = Field(default=60, ge=15)
    # Applies to a deploy approval and the drift sample; both can be configured in .env.
    challenger_days: int = Field(default=7, ge=1)
    model_min_forward_trades: int = Field(default=100, ge=1)
    retrain_interval_hours: int = Field(default=24, ge=1)


settings = Settings()
