"""
core/scrapers/betplay_direct.py
Scraper de Betplay.com.co (Proveedor: Kambi).
Extrae eventos y cuotas 1X2 leyendo el DOM generado por React/Kambi.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from core.processors.arbitrage import OddsEntry
from core.processors.normalizer import get_normalizer

BASE_URL = "https://betplay.com.co"
BOOKMAKER_NAME = "betplay"

# Ligas monitoreadas en Betplay (usando el formato de filtro de Kambi)
LEAGUE_URLS = {
    "football_colombia": f"{BASE_URL}/apuestas#filter/football/colombia/primera_a",
    "football_libertadores": f"{BASE_URL}/apuestas#filter/football/copa_libertadores",
    "nba": f"{BASE_URL}/apuestas#filter/basketball/nba",
}

@dataclass
class BetplayEvent:
    home_team: str
    away_team: str
    home_odd: float
    draw_odd: Optional[float]
    away_odd: float
    league: str


async def scrape_league(url: str, league_key: str) -> list[BetplayEvent]:
    """Extrae eventos de una liga en Betplay usando Playwright."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.error("[BETPLAY] Playwright no instalado.")
        return []

    events: list[BetplayEvent] = []

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            )
            
            # Evitar cargar imágenes pesadas y trackers
            await context.route("**/*.{png,jpg,jpeg,gif,svg,woff,woff2}", lambda r: r.abort())

            page = await context.new_page()
            
            # Aplicar stealth mode
            try:
                from playwright_stealth import stealth_async
                await stealth_async(page)
                logger.debug("[BETPLAY] Stealth mode activado")
            except ImportError:
                logger.warning("[BETPLAY] playwright-stealth no instalado, la casa podría bloquearnos.")

            logger.info(f"[BETPLAY] Accediendo a {url}")
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

            # En Betplay el iframe del sportsbook (Kambi) puede tardar o estar incrustado.
            # Normalmente carga en el DOM principal o en un iframe de id "sportsbook_iframe"
            iframe_element = None
            try:
                # Esperar 5 segs a ver si hay iframe
                iframe_element = await page.wait_for_selector("iframe", timeout=5000)
            except Exception:
                pass

            frame = page
            if iframe_element:
                # Si hay múltiples iframes, buscar el de Kambi
                frames = page.frames
                kambi_frame = next((f for f in frames if "kambi" in f.url or "sportsbook" in f.url), frames[-1] if len(frames) > 1 else page.main_frame)
                frame = kambi_frame

            # Esperar a los botones de cuotas
            try:
                await frame.wait_for_selector(".KambiBC-betty-outcome, button[data-odds]", timeout=15_000)
            except Exception:
                logger.warning(f"[BETPLAY] Timeout esperando cuotas en {url}")
                await browser.close()
                return []

            await asyncio.sleep(2) # Dar tiempo extra de renderizado JS

            # Extraer los datos usando JavaScript
            raw_data = await frame.evaluate("""
            () => {
                const results = [];
                // Kambi envuelve cada partido en un KambiBC-event-item
                document.querySelectorAll('.KambiBC-event-item').forEach(item => {
                    // Nombres
                    const nameEls = item.querySelectorAll('.KambiBC-event-participants__name');
                    if (nameEls.length < 2) return;
                    const home = nameEls[0].innerText.trim();
                    const away = nameEls[1].innerText.trim();

                    // Cuotas 1X2 / Moneyline
                    // Normalmente están dentro de una fila de botones .KambiBC-betty-outcome
                    const buttons = item.querySelectorAll('button.KambiBC-betty-outcome');
                    const odds = [];
                    buttons.forEach(btn => {
                        // Buscar un div que parezca un número 2.15, 1.80
                        const txt = btn.innerText.trim().replace(',', '.');
                        const lines = txt.split('\\n');
                        const oddMatch = lines.find(l => /^\\d+\\.\\d{2}$/.test(l));
                        if(oddMatch) odds.push(parseFloat(oddMatch));
                    });

                    if (odds.length >= 2) {
                        results.push({
                            home_team: home,
                            away_team: away,
                            odds: odds.slice(0, 3)
                        });
                    }
                });
                return results;
            }
            """)

            logger.info(f"[BETPLAY] {len(raw_data)} eventos en crudo encontrados.")

            await browser.close()

            norm = get_normalizer()
            for item in raw_data:
                try:
                    home_raw = item["home_team"]
                    away_raw = item["away_team"]
                    odds = item["odds"]
                    
                    if len(odds) == 2:
                        home_odd = odds[0]
                        draw_odd = None
                        away_odd = odds[1]
                    elif len(odds) == 3:
                        home_odd = odds[0]
                        draw_odd = odds[1]
                        away_odd = odds[2]
                    else:
                        continue

                    # Normalizar nombres
                    def safe_norm(name: str):
                        clean = re.sub(r'[^\x00-\x7F\u00C0-\u024F]', '', name).strip()
                        if not clean: return name
                        return norm.normalize(clean)

                    events.append(BetplayEvent(
                        home_team=safe_norm(home_raw),
                        away_team=safe_norm(away_raw),
                        home_odd=home_odd,
                        draw_odd=draw_odd,
                        away_odd=away_odd,
                        league=league_key
                    ))
                except Exception as e:
                    logger.debug(f"[BETPLAY] Parse error: {e}")

    except Exception as e:
        logger.error(f"[BETPLAY] Error general scraping {url}: {e}")

    logger.success(f"[BETPLAY] {len(events)} eventos parseados de {league_key}")
    return events


async def test_betplay_scraper():
    logger.info("Testeando scraper Betplay (Copa Libertadores)...")
    url = LEAGUE_URLS["football_libertadores"]
    events = await scrape_league(url, "football_libertadores")

    print(f"\n{'='*60}")
    print(f"  BETPLAY -- {len(events)} eventos encontrados")
    print(f"{'='*60}")
    for ev in events[:10]:
        print(f"  {ev.home_team} vs {ev.away_team}")
        print(f"    HOME: {ev.home_odd} | DRAW: {ev.draw_odd} | AWAY: {ev.away_odd}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    asyncio.run(test_betplay_scraper())
