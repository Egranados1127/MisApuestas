"""
core/scrapers/wplay.py
Scraper para Wplay.co — Primera casa objetivo (menor protección que BetPlay).
Extrae cuotas 1X2 de fútbol colombiano y ganador de NBA.

IMPORTANTE: Este scraper es un punto de partida. Los selectores CSS/XPath
pueden cambiar cuando Wplay actualice su frontend. Revisar periódicamente.
"""
from __future__ import annotations

from loguru import logger
from playwright.async_api import Page

from core.processors.arbitrage import Event, OddsEntry
from core.processors.normalizer import get_normalizer
from core.scrapers.base_scraper import BaseScraper


class WplayScraper(BaseScraper):

    BOOKMAKER_NAME = "wplay"
    BASE_URL = "https://wplay.co"

    # URLs específicas (ajustar si cambian)
    FOOTBALL_URL = "https://wplay.co/apuestas/futbol/colombia"
    NBA_URL = "https://wplay.co/apuestas/baloncesto/nba"

    def __init__(self):
        super().__init__()
        self._norm = get_normalizer()

    # ─── Fútbol ───────────────────────────────────────────────────────────────

    async def scrape_football(self) -> list[Event]:
        """Extrae eventos de fútbol colombiano con mercado 1X2."""
        page = await self._get_page()
        events: list[Event] = []

        try:
            if not await self._navigate_with_retry(page, self.FOOTBALL_URL):
                return []

            await self._human_delay(1500, 4000)

            # Espera a que los contenedores de cuotas aparezcan
            await page.wait_for_selector(".event-row, .coupon-event", timeout=15_000)

            event_rows = await page.query_selector_all(".event-row, .coupon-event")
            logger.info(f"[WPLAY] Encontrados {len(event_rows)} eventos de fútbol")

            for row in event_rows:
                event = await self._parse_football_row(row)
                if event:
                    events.append(event)

        except Exception as e:
            logger.error(f"[WPLAY] Error scraping fútbol: {e}")
        finally:
            await page.close()

        return events

    async def _parse_football_row(self, row) -> Event | None:
        """Parsea una fila de evento y devuelve un objeto Event."""
        try:
            # ── Equipos ───────────────────────────────────────────────────────
            # Selectores aproximados — ajustar según inspección del DOM real
            home_el = await row.query_selector(".home-team, [data-team='home']")
            away_el = await row.query_selector(".away-team, [data-team='away']")
            date_el = await row.query_selector(".event-date, .match-time")

            if not home_el or not away_el:
                return None

            home_raw = (await home_el.inner_text()).strip()
            away_raw = (await away_el.inner_text()).strip()
            date_str = (await date_el.inner_text()).strip() if date_el else "TBD"

            # Normalizar nombres
            home = self._norm.normalize(home_raw)
            away = self._norm.normalize(away_raw)

            # ── Cuotas 1X2 ────────────────────────────────────────────────────
            odd_els = await row.query_selector_all(".odd-value, .bet-button span")
            if len(odd_els) < 3:
                return None

            odds_texts = [await el.inner_text() for el in odd_els[:3]]
            odd_home = float(odds_texts[0].replace(",", "."))
            odd_draw = float(odds_texts[1].replace(",", "."))
            odd_away = float(odds_texts[2].replace(",", "."))

            # URL del evento
            link_el = await row.query_selector("a")
            url = ""
            if link_el:
                href = await link_el.get_attribute("href")
                url = f"{self.BASE_URL}{href}" if href and href.startswith("/") else href or ""

            return Event(
                sport="football",
                home_team=home,
                away_team=away,
                date_str=date_str,
                market="1X2",
                odds=[
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_home, url),
                    OddsEntry(self.BOOKMAKER_NAME, "draw", odd_draw, url),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_away, url),
                ],
            )

        except (ValueError, AttributeError, TypeError) as e:
            logger.debug(f"[WPLAY] Row parse skip: {e}")
            return None

    # ─── NBA ──────────────────────────────────────────────────────────────────

    async def scrape_nba(self) -> list[Event]:
        """Extrae eventos NBA con mercado Ganador."""
        page = await self._get_page()
        events: list[Event] = []

        try:
            if not await self._navigate_with_retry(page, self.NBA_URL):
                return []

            await self._human_delay(1500, 4000)
            await page.wait_for_selector(".event-row, .coupon-event", timeout=15_000)

            event_rows = await page.query_selector_all(".event-row, .coupon-event")
            logger.info(f"[WPLAY] Encontrados {len(event_rows)} eventos NBA")

            for row in event_rows:
                event = await self._parse_nba_row(row)
                if event:
                    events.append(event)

        except Exception as e:
            logger.error(f"[WPLAY] Error scraping NBA: {e}")
        finally:
            await page.close()

        return events

    async def _parse_nba_row(self, row) -> Event | None:
        """Parsea una fila de evento NBA."""
        try:
            home_el = await row.query_selector(".home-team, [data-team='home']")
            away_el = await row.query_selector(".away-team, [data-team='away']")
            date_el = await row.query_selector(".event-date, .match-time")

            if not home_el or not away_el:
                return None

            home_raw = (await home_el.inner_text()).strip()
            away_raw = (await away_el.inner_text()).strip()
            date_str = (await date_el.inner_text()).strip() if date_el else "TBD"

            home = self._norm.normalize(home_raw)
            away = self._norm.normalize(away_raw)

            # NBA: solo 2 outcomes (ganador)
            odd_els = await row.query_selector_all(".odd-value, .bet-button span")
            if len(odd_els) < 2:
                return None

            odds_texts = [await el.inner_text() for el in odd_els[:2]]
            odd_home = float(odds_texts[0].replace(",", "."))
            odd_away = float(odds_texts[1].replace(",", "."))

            link_el = await row.query_selector("a")
            url = ""
            if link_el:
                href = await link_el.get_attribute("href")
                url = f"{self.BASE_URL}{href}" if href and href.startswith("/") else href or ""

            return Event(
                sport="nba",
                home_team=home,
                away_team=away,
                date_str=date_str,
                market="winner",
                odds=[
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_home, url),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_away, url),
                ],
            )

        except (ValueError, AttributeError, TypeError) as e:
            logger.debug(f"[WPLAY NBA] Row parse skip: {e}")
            return None
