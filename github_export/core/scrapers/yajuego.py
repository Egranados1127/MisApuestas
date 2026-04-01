"""
core/scrapers/yajuego.py
Scraper para Yajuego.co
Yajuego usa la plataforma SBTech. Menor tráfico que BetPlay,
por lo general cuotas más altas en mercados secundarios.
"""
from __future__ import annotations

from loguru import logger
from playwright.async_api import Page

from core.processors.arbitrage import Event, OddsEntry
from core.processors.normalizer import get_normalizer
from core.scrapers.base_scraper import BaseScraper


class YajuegoScraper(BaseScraper):

    BOOKMAKER_NAME = "yajuego"
    BASE_URL = "https://yajuego.co"

    FOOTBALL_URL = "https://yajuego.co/es/sports/football"
    NBA_URL = "https://yajuego.co/es/sports/basketball/nba"

    # SBTech usa atributos data-* consistentes
    SELECTORS = {
        "event_row": "[data-eventid], .event-view, .sport-event-list-item",
        "team_home": "[data-role='home-competitor'], .home-competitor-name",
        "team_away": "[data-role='away-competitor'], .away-competitor-name",
        "odds": "[data-odd], .market-odds .odd-value, .btn-odd span",
        "event_time": "[data-starttime], .event-time-wrapper",
    }

    def __init__(self):
        super().__init__()
        self._norm = get_normalizer()

    async def _parse_event_row(self, row, market: str, sport: str) -> Event | None:
        try:
            home_el = await row.query_selector(self.SELECTORS["team_home"])
            away_el = await row.query_selector(self.SELECTORS["team_away"])
            time_el = await row.query_selector(self.SELECTORS["event_time"])

            if not home_el or not away_el:
                return None

            home_raw = (await home_el.inner_text()).strip()
            away_raw = (await away_el.inner_text()).strip()
            date_str = (await time_el.inner_text()).strip() if time_el else "TBD"

            home = self._norm.normalize(home_raw)
            away = self._norm.normalize(away_raw)

            odd_els = await row.query_selector_all(self.SELECTORS["odds"])
            odd_values = []
            for el in odd_els:
                # SBTech a veces pone la cuota en data-odd directamente
                val_attr = await el.get_attribute("data-odd")
                if val_attr:
                    try:
                        val = float(val_attr)
                        if 1.01 <= val <= 500.0:
                            odd_values.append(val)
                            continue
                    except ValueError:
                        pass
                # Fallback: leer texto
                txt = (await el.inner_text()).strip().replace(",", ".")
                try:
                    val = float(txt)
                    if 1.01 <= val <= 500.0:
                        odd_values.append(val)
                except ValueError:
                    continue

            link_el = await row.query_selector("a")
            url_link = ""
            if link_el:
                href = await link_el.get_attribute("href") or ""
                url_link = f"{self.BASE_URL}{href}" if href.startswith("/") else href

            if market == "1X2" and len(odd_values) >= 3:
                odds = [
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_values[0], url_link),
                    OddsEntry(self.BOOKMAKER_NAME, "draw", odd_values[1], url_link),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_values[2], url_link),
                ]
            elif market == "winner" and len(odd_values) >= 2:
                odds = [
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_values[0], url_link),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_values[1], url_link),
                ]
            else:
                return None

            return Event(
                sport=sport,
                home_team=home,
                away_team=away,
                date_str=date_str,
                market=market,
                odds=odds,
            )
        except Exception as e:
            logger.debug(f"[YAJUEGO] Parse skip: {e}")
            return None

    async def scrape_football(self) -> list[Event]:
        page = await self._get_page()
        events: list[Event] = []
        try:
            if not await self._navigate_with_retry(page, self.FOOTBALL_URL):
                return []
            await self._human_delay(2000, 4000)
            await page.wait_for_selector(self.SELECTORS["event_row"], timeout=20_000)
            rows = await page.query_selector_all(self.SELECTORS["event_row"])
            logger.info(f"[YAJUEGO] {len(rows)} eventos de futbol")
            for row in rows:
                ev = await self._parse_event_row(row, "1X2", "football")
                if ev:
                    events.append(ev)
        except Exception as e:
            logger.error(f"[YAJUEGO] Error futbol: {e}")
        finally:
            await page.close()
        return events

    async def scrape_nba(self) -> list[Event]:
        page = await self._get_page()
        events: list[Event] = []
        try:
            if not await self._navigate_with_retry(page, self.NBA_URL):
                return []
            await self._human_delay(2000, 4000)
            await page.wait_for_selector(self.SELECTORS["event_row"], timeout=20_000)
            rows = await page.query_selector_all(self.SELECTORS["event_row"])
            logger.info(f"[YAJUEGO] {len(rows)} eventos NBA")
            for row in rows:
                ev = await self._parse_event_row(row, "winner", "nba")
                if ev:
                    events.append(ev)
        except Exception as e:
            logger.error(f"[YAJUEGO] Error NBA: {e}")
        finally:
            await page.close()
        return events
