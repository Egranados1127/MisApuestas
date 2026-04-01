"""
core/providers/odds_api.py
Cliente para The Odds API v4 — https://the-odds-api.com
Obtiene cuotas en tiempo real de múltiples bookmakers sin scraping.

Plan gratuito: 500 consultas/mes
Costo por llamada:
  - /sports: GRATIS
  - /odds:   1 crédito × mercado × región

Estrategia de ahorro de créditos:
  - Cada ciclo solicita fútbol (soccer_colombia) + NBA (basketball_nba)
  - Usa regiones eu+us para máxima cobertura con 2 créditos/deporte
  - Total estimado: 4 créditos/ciclo × 60 ciclos/día ≈ 240 créditos/día
    → Con 500/mes: usar SCRAPE_INTERVAL_SECONDS=3600 (hourly) en plan free
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import httpx
from loguru import logger

from config.settings import settings
from core.processors.arbitrage import Event, OddsEntry
from core.processors.normalizer import get_normalizer


# ─── Constantes de la API ─────────────────────────────────────────────────────

BASE_URL = "https://api.the-odds-api.com/v4"

# Claves de deportes en The Odds API
# Nota: soccer_colombia no está disponible. Alternativas activas cubierto por casas colombianas:
SPORT_KEYS = {
    "football":        "soccer_conmebol_copa_libertadores",  # Copa Liberta — Atlético Nacional, Junior, etc.
    "football_alt1":   "soccer_spain_la_liga",              # La Liga — alta liquidez
    "football_alt2":   "soccer_epl",                        # Premier League
    "football_latam":  "soccer_argentina_primera_division", # Argentina — casas CO también cubren
    "nba":             "basketball_nba",
}

# Regiones disponibles: us, us2, uk, eu, au
# Para Colombia: usar "eu" (cubre Bet365, Unibet, Bwin, etc. — comparables)
# Nota: BetPlay/Wplay/Rushbet NO están en The Odds API directamente.
# Se usan bookmakers internacionales como referencia para detectar value vs colombianos.
REGIONS = "eu,us"

# Mapeo de nombres de bookmakers API → nombres que usamos internamente
BOOKMAKER_NAME_MAP = {
    "bet365":        "bet365",
    "unibet_eu":     "unibet",
    "betfair":       "betfair",
    "bwin":          "bwin",
    "williamhill":   "williamhill",
    "draftkings":    "draftkings",
    "fanduel":       "fanduel",
    "bovada":        "bovada",
    "betmgm":        "betmgm",
    "pinnacle":      "pinnacle",
    "marathonbet":   "marathonbet",
    "mybookieag":    "mybookie",
    "betonlineag":   "betonline",
    "lowvig":        "lowvig",
    "sport888":      "888sport",
}

# Mapeo mercado interno → clave de mercado en la API
MARKET_MAP = {
    "1X2":    "h2h",     # Head to head con empate (fútbol)
    "winner": "h2h",     # Head to head sin empate (NBA)
}

# Mapeo inverso: nombre de outcome de la API → nombre interno
def _outcome_key(outcome_name: str, home_team: str, away_team: str) -> str:
    """Convierte el nombre del outcome a home/draw/away."""
    norm = get_normalizer()
    canonical_outcome = norm.normalize(outcome_name)
    canonical_home    = norm.normalize(home_team)
    canonical_away    = norm.normalize(away_team)

    if canonical_outcome == canonical_home:
        return "home"
    elif canonical_outcome == canonical_away:
        return "away"
    else:
        return "draw"  # Tercer outcome = empate en fútbol


# ─── Dataclass de cuota de uso ────────────────────────────────────────────────

@dataclass
class ApiQuota:
    remaining: int = -1
    used: int = -1
    last_cost: int = -1

    def log(self):
        if self.remaining >= 0:
            logger.info(
                f"[ODDS API] Cuota: {self.used} usados / {self.remaining} restantes "
                f"(costo de la última llamada: {self.last_cost})"
            )
            if self.remaining < 50:
                logger.warning(
                    f"[ODDS API] ⚠️ ALERTA: Solo quedan {self.remaining} créditos este mes!"
                )


# ─── Cliente principal ────────────────────────────────────────────────────────

class OddsApiClient:
    """
    Cliente asíncrono para The Odds API v4.

    Convierte automáticamente la respuesta JSON de la API en objetos
    Event + OddsEntry compatibles con el ArbitrageEngine existente.
    """

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or settings.odds_api_key
        self.quota = ApiQuota()
        self._norm = get_normalizer()

        if not self.api_key:
            logger.error(
                "[ODDS API] API key no configurada. "
                "Obtén una en https://the-odds-api.com y añádela a .env como ODDS_API_KEY"
            )

    def _parse_quota_headers(self, headers: httpx.Headers) -> None:
        """Extrae y almacena los headers de cuota de la respuesta."""
        try:
            self.quota.remaining  = int(headers.get("x-requests-remaining", -1))
            self.quota.used       = int(headers.get("x-requests-used", -1))
            self.quota.last_cost  = int(headers.get("x-requests-last", -1))
            self.quota.log()
        except (ValueError, TypeError):
            pass

    async def get_sports(self) -> list[dict]:
        """Lista todos los deportes en temporada (no consume créditos)."""
        url = f"{BASE_URL}/sports/"
        params = {"apiKey": self.api_key}

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            self._parse_quota_headers(resp.headers)
            return resp.json()

    async def get_odds(
        self,
        sport: str,
        regions: str = REGIONS,
        markets: str = "h2h",
    ) -> list[Event]:
        """
        Obtiene cuotas para un deporte y las transforma en objetos Event.

        Args:
            sport:    Clave de deporte (ej: "soccer_colombia", "basketball_nba")
            regions:  Regiones de bookmakers separadas por coma
            markets:  Mercados separados por coma ("h2h", "spreads", "totals")

        Returns:
            Lista de Event con OddsEntry por cada bookmaker
        """
        if not self.api_key:
            logger.error("[ODDS API] Sin API key — no se puede llamar a la API")
            return []

        url = f"{BASE_URL}/sports/{sport}/odds/"
        params = {
            "apiKey":     self.api_key,
            "regions":    regions,
            "markets":    markets,
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }

        logger.info(f"[ODDS API] GET odds/{sport} (regions={regions}, markets={markets})")

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                self._parse_quota_headers(resp.headers)
                raw_events = resp.json()

        except httpx.HTTPStatusError as e:
            logger.error(
                f"[ODDS API] HTTP {e.response.status_code}: {e.response.text[:200]}"
            )
            if e.response.status_code == 401:
                logger.error("[ODDS API] API key inválida o expirada.")
            elif e.response.status_code == 422:
                logger.error(
                    f"[ODDS API] Parámetro inválido. ¿El deporte '{sport}' existe y está en temporada?"
                )
            return []
        except httpx.RequestError as e:
            logger.error(f"[ODDS API] Error de red: {e}")
            return []

        events = self._parse_events(raw_events, markets)
        logger.success(f"[ODDS API] {len(events)} eventos parseados de {sport}")
        return events

    def _parse_events(self, raw_events: list[dict], markets: str) -> list[Event]:
        """Transforma la respuesta JSON de la API en objetos Event."""
        events: list[Event] = []
        market_key = markets.split(",")[0].strip()  # Tomar el primer mercado

        # Mapear market_key de API a mercado interno
        market_internal = {
            "h2h": "1X2",     # Se decide abajo si hay draw o no
        }.get(market_key, market_key)

        for raw in raw_events:
            try:
                home_raw  = raw.get("home_team", "")
                away_raw  = raw.get("away_team", "")
                date_str  = raw.get("commence_time", "")
                sport_key = raw.get("sport_key", "")

                # Normalizar equipos
                home = self._norm.normalize(home_raw)
                away = self._norm.normalize(away_raw)

                # Determinar deporte interno y mercado
                if "soccer" in sport_key or "football" in sport_key:
                    sport_internal   = "football"
                    market_formatted = "1X2"
                elif "basketball" in sport_key:
                    sport_internal   = "nba"
                    market_formatted = "winner"
                else:
                    sport_internal   = sport_key
                    market_formatted = market_internal

                # Formatear fecha
                try:
                    dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                    dt_local = dt.astimezone()
                    date_formatted = dt_local.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    date_formatted = date_str

                # Recolectar OddsEntry de cada bookmaker
                odds_entries: list[OddsEntry] = []
                bookmakers = raw.get("bookmakers", [])

                for bm in bookmakers:
                    bm_key   = bm.get("key", "")
                    bm_name  = BOOKMAKER_NAME_MAP.get(bm_key, bm_key)
                    link     = bm.get("link", "")  # disponible con includeLinks=true

                    for market in bm.get("markets", []):
                        if market.get("key") != market_key:
                            continue
                        for outcome in market.get("outcomes", []):
                            name  = outcome.get("name", "")
                            price = outcome.get("price", 0)

                            if price < 1.01:
                                continue

                            outcome_key = _outcome_key(name, home_raw, away_raw)
                            odds_entries.append(
                                OddsEntry(
                                    bookmaker=bm_name,
                                    outcome=outcome_key,
                                    odd=float(price),
                                    url=link or f"https://the-odds-api.com",
                                )
                            )

                if odds_entries:
                    events.append(Event(
                        sport=sport_internal,
                        home_team=home,
                        away_team=away,
                        date_str=date_formatted,
                        market=market_formatted,
                        odds=odds_entries,
                    ))

            except Exception as e:
                logger.debug(f"[ODDS API] Error parseando evento: {e}")
                continue

        return events

    async def get_football(self, sport_key: str = None) -> list[Event]:
        """Obtiene fútbol para un deporte específico o Copa Libertadores por defecto."""
        key = sport_key or SPORT_KEYS["football"]
        return await self.get_odds(sport=key, regions=REGIONS, markets="h2h")

    async def get_nba(self) -> list[Event]:
        """Obtiene NBA (ganador de partido)."""
        return await self.get_odds(
            sport=SPORT_KEYS["nba"],
            regions=REGIONS,
            markets="h2h",
        )

    async def get_all(self) -> list[Event]:
        """
        Obtiene todos los deportes configurados en paralelo.
        Prioriza deportes donde las casas colombianas tienen mayor actividad.
        Costo: 1 crédito x deporte x región = ~8 créditos por ciclo (2 regiones x 4 deportes).
        """
        # Para ahorrar créditos, consulta Copa Libertadores + NBA como mínimo.
        # Añade los otros si tienes créditos de sobra.
        tasks = [
            self.get_football(SPORT_KEYS["football"]),      # Copa Libertadores
            self.get_football(SPORT_KEYS["football_alt1"]), # La Liga
            self.get_football(SPORT_KEYS["football_latam"]),# Argentina Primera
            self.get_nba(),                                  # NBA
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        all_events: list[Event] = []
        sport_names = ["Copa Libertadores", "La Liga", "Argentina Primera", "NBA"]
        for name, r in zip(sport_names, results):
            if isinstance(r, Exception):
                logger.error(f"[ODDS API] Error en {name}: {r}")
            else:
                logger.info(f"[ODDS API] {name}: {len(r)} eventos")
                all_events.extend(r)
        return all_events

    async def check_quota(self) -> dict:
        """Verifica cuántos créditos quedan haciendo una llamada a /sports (gratis)."""
        await self.get_sports()
        return {
            "remaining": self.quota.remaining,
            "used": self.quota.used,
        }


# ─── Instancia global ─────────────────────────────────────────────────────────
_client: Optional[OddsApiClient] = None


def get_odds_client() -> OddsApiClient:
    global _client
    if _client is None:
        _client = OddsApiClient()
    return _client
