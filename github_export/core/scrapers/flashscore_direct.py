"""
core/scrapers/flashscore_direct.py
Scraper para Flashscore.co que extrae cuotas agregadas de casas de apuestas colombianas
(Wplay, BetPlay, Codere, Rushbet, etc.) superando las protecciones anti-bot.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from core.processors.arbitrage import OddsEntry
from core.processors.normalizer import get_normalizer

BASE_URL = "https://www.flashscore.co"

# Ligas monitoreadas en Flashscore
LEAGUE_URLS = {
    "football_colombia": f"{BASE_URL}/futbol/colombia/primera-a/",
    "football_libertadores": f"{BASE_URL}/futbol/sudamerica/copa-libertadores/",
}

@dataclass
class FlashscoreMatch:
    match_id: str
    home_team: str
    away_team: str
    league: str
    odds: dict[str, dict[str, float]]  # Ej: {"BetPlay": {"home": 2.1, "draw": 3.0, "away": 3.5}}


async def _get_match_ids(page, url: str) -> list[tuple[str, str, str]]:
    """Extrae los IDs de partidos y nombres de equipos de la vista de liga."""
    logger.info(f"[FLASHSCORE] Accediendo a liga: {url}")
    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    
    # Esperar a que cargue la lista de partidos
    try:
        await page.wait_for_selector(".event__match", timeout=10_000)
    except Exception:
        logger.warning(f"[FLASHSCORE] No se cargaron partidos en {url}")
        return []

    # Extraer datos vía JavaScript
    matches = await page.evaluate("""
    () => {
        return [...document.querySelectorAll('.event__match')].map(el => {
            const id = el.id.split('_').pop();
            const home = el.querySelector('.event__participant--home')?.innerText?.trim() || '';
            const away = el.querySelector('.event__participant--away')?.innerText?.trim() || '';
            return [id, home, away];
        }).filter(m => m[0] && m[1] && m[2]);
    }
    """)
    
    logger.info(f"[FLASHSCORE] {len(matches)} partidos encontrados en esta liga.")
    return matches


async def _get_match_odds(page, match_id: str, home_team: str, away_team: str) -> Optional[FlashscoreMatch]:
    """Navega a la comparativa de cuotas de un partido y extrae la tabla."""
    odds_url = f"{BASE_URL}/partido/{match_id}/#/comparacion-de-cuotas/cuotas-1x2/tiempo-reglamentario"
    
    try:
        await page.goto(odds_url, wait_until="domcontentloaded", timeout=20_000)
        
        # Esperar al contenedor de cuotas o al caso en que no haya cuotas
        try:
            # Esperamos a que aparezcan los rows de cuotas, o termine el timeout
            await page.wait_for_selector(".ui-table__row", timeout=5000)
        except Exception:
            # Si no aparecen en 5 segs, probablemente no hay cuotas para el partido
            return None
            
        # Extraer cuotas
        scraped_odds = await page.evaluate("""
        () => {
            const results = {};
            document.querySelectorAll('.ui-table__row').forEach(row => {
                // El nombre de la casa suele estar en el 'title' del link o de la imagen
                let bookmaker = '';
                const aTag = row.querySelector('a[title]');
                const imgTag = row.querySelector('img[title], img[alt]');
                
                if (aTag && aTag.title) bookmaker = aTag.title.trim();
                else if (imgTag) bookmaker = (imgTag.title || imgTag.alt).trim();
                
                if (!bookmaker) return;
                
                // Las cuotas son usualmente 3 columnas con clase .oddsCell__odd o similar
                const cells = [...row.querySelectorAll('.oddsCell__odd, .ui-table__cell')];
                const odds = [];
                
                cells.forEach(cell => {
                    const txt = cell.innerText.trim();
                    if (/^\d+\.\d+$/.test(txt)) {
                        odds.push(parseFloat(txt));
                    }
                });
                
                // 1X2 = home, draw, away
                if (odds.length >= 3) {
                    results[bookmaker] = {
                        "home": odds[0],
                        "draw": odds[1],
                        "away": odds[2]
                    };
                }
            });
            return results;
        }
        """)
        
        if scraped_odds:
            return FlashscoreMatch(
                match_id=match_id,
                home_team=home_team,
                away_team=away_team,
                league="",  # Rellenado después
                odds=scraped_odds
            )
            
    except Exception as e:
        logger.debug(f"[FLASHSCORE] Error en partido {match_id}: {e}")
        
    return None


async def scrape_league(league_key: str, url: str) -> list[FlashscoreMatch]:
    """Orquesta la extracción de todos los partidos de una liga."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.error("[FLASHSCORE] Playwright no instalado.")
        return []

    results: list[FlashscoreMatch] = []
    
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled"
                ],
            )
            # Simular navegador humano para evadir bloqueos básicos
            context = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                locale="es-CO",
            )
            # Evitar cargar imágenes pesadas y trackers
            await context.route("**/*.{png,jpg,jpeg,gif,svg,woff,woff2,ttf}", lambda r: r.abort() if "bookmaker" not in r.request.url else r.continue_())
            await context.route("**/*google-analytics*", lambda r: r.abort())
            await context.route("**/*ads*", lambda r: r.abort())

            page = await context.new_page()
            
            # 1. Obtener lista de partidos
            match_list = await _get_match_ids(page, url)
            
            # Limitar a los próximos 6 partidos para que no tarde demasiado en escaneos frecuentes
            match_list = match_list[:6]
            
            if not match_list:
                await browser.close()
                return []

            logger.info(f"[FLASHSCORE] Escaneando {len(match_list)} partidos buscando cuotas de casas colombianas...")
            
            # 2. Visitar cada partido y extraer cuotas
            for match_id, home, away in match_list:
                match_data = await _get_match_odds(page, match_id, home, away)
                if match_data:
                    match_data.league = league_key
                    results.append(match_data)
                    logger.success(f"  ✅ {home} vs {away}: {len(match_data.odds)} casas (ej. {', '.join(list(match_data.odds.keys())[:2])})")
                else:
                    logger.debug(f"  ❌ {home} vs {away}: Sin cuotas disponibles")
                    
                # Retardo humano para evitar ban
                await asyncio.sleep(1.5)

            await browser.close()
            
    except Exception as e:
        logger.error(f"[FLASHSCORE] Error general: {e}")

    return results


async def test_flashscore_scraper():
    """Prueba rápida del scraper."""
    logger.info("Probando scraper de Flashscore (Liga Betplay)...")
    url = LEAGUE_URLS["football_colombia"]
    matches = await scrape_league("football_colombia", url)

    print(f"\n{'='*60}")
    print(f"  FLASHSCORE -- {len(matches)} eventos con cuotas extraídas")
    print(f"{'='*60}")
    for m in matches:
        print(f"\n⚽ {m.home_team} vs {m.away_team}")
        for bookie, odds in m.odds.items():
             print(f"    🏪 {bookie:<15} HOME: {odds['home']:<5} DRAW: {odds['draw']:<5} AWAY: {odds['away']:<5}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    asyncio.run(test_flashscore_scraper())
