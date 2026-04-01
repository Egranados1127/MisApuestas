"""
config/settings.py
Configuración centralizada del sistema MyApuesta.
Carga automáticamente desde .env en la raíz del proyecto.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Telegram ──────────────────────────────────────────────
    telegram_bot_token: str = Field(default="", description="Token del bot de Telegram")
    telegram_chat_id: str = Field(default="", description="Chat ID destino")

    # ── The Odds API ──────────────────────────────────────────
    odds_api_key: str = Field(default="", description="API key de The Odds API")
    use_odds_api: bool = Field(
        default=True,
        description="True = usa The Odds API; False = scraping directo",
    )

    # ── Capital ───────────────────────────────────────────────
    bankroll: float = Field(default=500_000, description="Capital base en COP")

    # ── Umbrales de detección ─────────────────────────────────
    min_surebet_profit: float = Field(default=0.5, description="% mínimo ganancia surebet")
    min_value_bet_edge: float = Field(default=3.0, description="% mínimo ventaja value bet")
    fuzzy_match_threshold: int = Field(default=85, description="Umbral similitud nombre equipos")

    # ── Casas activas ─────────────────────────────────────────
    enable_betplay: bool = True
    enable_wplay: bool = True
    enable_rushbet: bool = True
    enable_yajuego: bool = True

    # ── Scraping ──────────────────────────────────────────────
    scrape_interval_seconds: int = Field(default=60, description="Intervalo entre ciclos")
    use_proxy: bool = False
    proxy_url: str = ""

    # ── Paths internos ────────────────────────────────────────
    @property
    def data_dir(self) -> Path:
        return BASE_DIR / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "events_cache.db"

    @property
    def aliases_path(self) -> Path:
        return self.data_dir / "team_aliases.json"


# Instancia global — importar desde aquí en cualquier módulo
settings = Settings()
