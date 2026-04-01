"""
core/scrapers/betplay.py
Scraper para BetPlay.com.co — Casa principal del mercado colombiano.
Protegida por Cloudflare => usamos playwright-stealth + fingerprint spoofing.

Estrategia anti-Cloudflare:
  1. playwright-stealth oculta señales de automatización
  2. Simula movimientos de ratón y scroll antes de leer datos
  3. Delays aleatorios con distribución gaussiana (más humano que uniforme)
  4. User-agent de Chrome real rotatorio
  5. Espera activa a que carguen los datos reales (no solo el HTML inicial)
"""
from __future__ import annotations

import asyncio
import random

from loguru import logger

try:
    from playwright_stealth import stealth_async
    STEALTH_AVAILABLE = True
except ImportError:
    STEALTH_AVAILABLE = False
    logger.warning("playwright-stealth no disponible. BetPlay puede fallar con Cloudflare.")

from playwright.async_api import Page

from core.processors.arbitrage import Event, OddsEntry
from core.processors.normalizer import get_normalizer
from core.scrapers.base_scraper import BaseScraper


class BetplayScraper(BaseScraper):

    BOOKMAKER_NAME = "betplay"
    BASE_URL = "https://betplay.com.co"

    # URLs de sección deportiva
    FOOTBALL_URL = "https://betplay.com.co/apuestas#sports/football/colombia/primera-a"
    NBA_URL = "https://betplay.com.co/apuestas#sports/basketball/usa/nba"

    # Selectores aproximados — BetPlay usa un SPA (Single Page App)
    # Estos pueden cambiar; inspeccionar con DevTools si fallan
    SELECTORS = {
        "event_container": ".gl-MarketGroup, .gl-Event, [class*='event-row']",
        "team_home": ".gl-Participant--Home span, .home-team",
        "team_away": ".gl-Participant--Away span, .away-team",
        "odds": ".gl-Participant__OddsLabel, .betslip-btn span, [class*='odds']",
        "event_time": ".gl-MarketGroup__DateTime, .event-time",
        "cloudflare_check": "#challenge-form, #cf-challenge-running",
    }

    def __init__(self):
        super().__init__()
        self._norm = get_normalizer()

    # ─── Anti-Cloudflare ──────────────────────────────────────────────────────

    async def _apply_stealth(self, page: Page) -> None:
        """Aplica todas las técnicas de evasión disponibles."""
        if STEALTH_AVAILABLE:
            await stealth_async(page)
            logger.debug("[BETPLAY] playwright-stealth aplicado")

        # Override adicional de propiedades del navigator
        await page.evaluate("""() => {
            // Ocultar webdriver
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            // Simular plugins reales de Chrome
            Object.defineProperty(navigator, 'plugins', {
                get: () => [
                    { name: 'Chrome PDF Plugin' },
                    { name: 'Chrome PDF Viewer' },
                    { name: 'Native Client' }
                ]
            });
            // Simular idiomas colombianos
            Object.defineProperty(navigator, 'languages', {
                get: () => ['es-CO', 'es', 'en']
            });
            // Hardware concurrency realista
            Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
        }""")

    async def _human_mouse_movement(self, page: Page) -> None:
        """Simula movimiento de ratón antes de interactuar — ayuda a pasar Cloudflare."""
        viewport = page.viewport_size or {"width": 1280, "height": 720}
        w, h = viewport["width"], viewport["height"]

        # Mueve el ratón en una trayectoria curva aleatoria
        steps = random.randint(3, 6)
        for _ in range(steps):
            x = random.randint(100, w - 100)
            y = random.randint(100, h - 100)
            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.1, 0.4))

    async def _gaussian_delay(self, mean_ms: int = 2000, std_ms: int = 500) -> None:
        """Delay con distribución gaussiana — más realista que uniforme."""
        delay_ms = max(500, random.gauss(mean_ms, std_ms))
        await asyncio.sleep(delay_ms / 1000)

    async def _scroll_to_load(self, page: Page) -> None:
        """Hace scroll progresivo para disparar la carga de eventos (lazy load)."""
        total_height = await page.evaluate("document.body.scrollHeight")
        current = 0
        step = random.randint(200, 400)

        while current < total_height:
            current = min(current + step, total_height)
            await page.evaluate(f"window.scrollTo(0, {current})")
            await asyncio.sleep(random.uniform(0.1, 0.3))

        # Scroll de vuelta arriba
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.5)

    async def _wait_for_cloudflare(self, page: Page, timeout_ms: int = 20_000) -> bool:
        """
        Espera a que pase el challenge de Cloudflare.
        Retorna True si la página cargó correctamente, False si sigue bloqueada.
        """
        try:
            # Si hay un challenge activo, esperar a que desaparezca
            cf_selector = self.SELECTORS["cloudflare_check"]
            challenge = await page.query_selector(cf_selector)
            if challenge:
                logger.warning("[BETPLAY] Cloudflare challenge detectado. Esperando...")
                await page.wait_for_selector(
                    cf_selector,
                    state="detached",
                    timeout=timeout_ms,
                )
                logger.info("[BETPLAY] Cloudflare challenge superado.")
                await self._gaussian_delay(3000, 800)
            return True
        except Exception as e:
            logger.error(f"[BETPLAY] No se pudo superar Cloudflare: {e}")
            return False

    # ─── Navegación principal ─────────────────────────────────────────────────

    async def _navigate_betplay(self, page: Page, url: str) -> bool:
        """Navegación completa con anti-cloudflare."""
        # Primero ir a la home para establecer cookies
        if not await self._navigate_with_retry(page, self.BASE_URL):
            return False

        await self._apply_stealth(page)
        await self._human_mouse_movement(page)
        await self._gaussian_delay(2000, 600)

        # Ahora navegar a la URL objetivo
        if not await self._navigate_with_retry(page, url):
            return False

        ok = await self._wait_for_cloudflare(page)
        if not ok:
            return False

        await self._human_mouse_movement(page)
        await self._gaussian_delay(3000, 800)
        await self._scroll_to_load(page)

        return True

    # ─── Parsers ──────────────────────────────────────────────────────────────

    async def _wait_for_events(self, page: Page) -> bool:
        """Espera a que carguen los eventos reales (BetPlay es un SPA)."""
        try:
            await page.wait_for_selector(
                self.SELECTORS["event_container"],
                timeout=20_000,
            )
            return True
        except Exception:
            logger.warning("[BETPLAY] Timeout esperando eventos. Página puede estar vacía.")
            return False

    async def _parse_event_row(self, row, market: str, sport: str) -> Event | None:
        """Parsea un contenedor de evento de BetPlay."""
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

            # Cuotas (orden: home, draw, away para 1X2 / home, away para NBA)
            odd_els = await row.query_selector_all(self.SELECTORS["odds"])
            odd_values = []
            for el in odd_els:
                txt = (await el.inner_text()).strip().replace(",", ".")
                try:
                    val = float(txt)
                    if 1.01 <= val <= 500.0:  # Rango válido de cuotas
                        odd_values.append(val)
                except ValueError:
                    continue

            # URL directa
            link_el = await row.query_selector("a")
            url = ""
            if link_el:
                href = await link_el.get_attribute("href") or ""
                url = f"{self.BASE_URL}{href}" if href.startswith("/") else href

            # Construir OddsEntry según el mercado
            if market == "1X2" and len(odd_values) >= 3:
                odds = [
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_values[0], url),
                    OddsEntry(self.BOOKMAKER_NAME, "draw", odd_values[1], url),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_values[2], url),
                ]
            elif market == "winner" and len(odd_values) >= 2:
                odds = [
                    OddsEntry(self.BOOKMAKER_NAME, "home", odd_values[0], url),
                    OddsEntry(self.BOOKMAKER_NAME, "away", odd_values[1], url),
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
            logger.debug(f"[BETPLAY] Parse skip: {e}")
            return None

    # ─── Scrape Football ──────────────────────────────────────────────────────

    async def scrape_football(self) -> list[Event]:
        """Extrae cuotas de fútbol colombiano (Liga BetPlay)."""
        page = await self._get_page()
        events: list[Event] = []

        try:
            if not await self._navigate_betplay(page, self.FOOTBALL_URL):
                return []

            if not await self._wait_for_events(page):
                return []

            rows = await page.query_selector_all(self.SELECTORS["event_container"])
            logger.info(f"[BETPLAY] Encontrados {len(rows)} eventos de fútbol")

            for row in rows:
                ev = await self._parse_event_row(row, "1X2", "football")
                if ev:
                    events.append(ev)

        except Exception as e:
            logger.error(f"[BETPLAY] Error scraping fútbol: {e}")
        finally:
            await page.close()

        return events

    # ─── Scrape NBA ───────────────────────────────────────────────────────────

    async def scrape_nba(self) -> list[Event]:
        """Extrae cuotas NBA (ganador)."""
        page = await self._get_page()
        events: list[Event] = []

        try:
            if not await self._navigate_betplay(page, self.NBA_URL):
                return []

            if not await self._wait_for_events(page):
                return []

            rows = await page.query_selector_all(self.SELECTORS["event_container"])
            logger.info(f"[BETPLAY] Encontrados {len(rows)} eventos NBA")

            for row in rows:
                ev = await self._parse_event_row(row, "winner", "nba")
                if ev:
                    events.append(ev)

        except Exception as e:
            logger.error(f"[BETPLAY] Error scraping NBA: {e}")
        finally:
            await page.close()

        return events
