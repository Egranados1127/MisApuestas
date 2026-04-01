"""
core/scrapers/wplay_direct.py
Scraper ligero de Wplay.co basado en DOM inspection.
Usa Playwright (ya instalado) con selectores exactos encontrados en el sitio.

Estructura de DOM de Wplay:
  <button class="price price-{seln_id}-LP seln-{seln_id} mkt-{mkt_id} ev-{ev_id}"
          name="add-to-slip" value="{base64_encoded_selection}">
    {team_name}
    {fraction_odds}   ← ej. "102/100"
    {decimal_odds}    ← ej. "2.02"
  </button>

URLs de ligas principales:
  Fútbol Colombia:  /es/t/3780/Colombia-Primera-A
  Copa Libertadores: /es/t/21/CONMEBOL-Copa-Libertadores
  NBA:              /es/t/3/NBA
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from core.processors.arbitrage import Event, OddsEntry
from core.processors.normalizer import get_normalizer

BASE_URL = "https://apuestas.wplay.co"
BOOKMAKER_NAME = "wplay"

# URLs de ligas que queremos monitorear
LEAGUE_URLS = {
    "football_colombia": f"{BASE_URL}/es/t/3780/Colombia-Primera-A",
    "football_libertadores": f"{BASE_URL}/es/t/21/CONMEBOL-Copa-Libertadores",
    "football_mundial": f"{BASE_URL}/es/t/2213/FIFA-Copa-del-Mundo",
    "nba": f"{BASE_URL}/es/t/3/NBA",
}


@dataclass
class WplayEvent:
    """Evento crudo extraído de Wplay antes de normalización."""
    home_team: str
    away_team: str
    home_odd: float
    draw_odd: Optional[float]
    away_odd: float
    league: str
    event_id: str


async def scrape_league(url: str, league_key: str) -> list[WplayEvent]:
    """
    Extrae eventos de una liga en Wplay usando Playwright.
    Retorna lista de WplayEvent con cuotas 1X2.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.error("[WPLAY] Playwright no instalado. Ejecuta: python -m playwright install chromium")
        return []

    events: list[WplayEvent] = []

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                ],
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
                locale="es-CO",
            )

            page = await context.new_page()

            # Bloquear recursos innecesarios para acelerar la carga
            await page.route("**/*.{png,jpg,jpeg,gif,svg,woff,woff2,ttf}", lambda r: r.abort())

            logger.info(f"[WPLAY] Accediendo a {url}")
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

            # Esperar a que los botones de cuotas aparezcan
            try:
                await page.wait_for_selector("button.price", timeout=15_000)
            except Exception:
                logger.warning(f"[WPLAY] Timeout esperando cuotas en {url}")
                await browser.close()
                return []

            # Pequeño delay para carga dinámica
            await asyncio.sleep(2)

            # Extraer datos via JavaScript — más rápido que Playwright selectors
            raw_data = await page.evaluate("""
            () => {
                const results = [];
                // Agrupar botones de precio por event ID
                const eventGroups = {};
                document.querySelectorAll('button.price').forEach(btn => {
                    const classes = btn.className;
                    const evMatch  = classes.match(/ev-(\\d+)/);
                    const mktMatch = classes.match(/mkt-(\\d+)/);
                    if (!evMatch) return;
                    const evId = evMatch[1];
                    if (!eventGroups[evId]) eventGroups[evId] = [];
                    // Extraer texto del botón
                    const texts = btn.innerText.split('\\n').map(t => t.trim()).filter(t => t);
                    // Buscar cuota decimal (número como 2.02, 1.54, etc.)
                    const oddMatch = texts.find(t => /^\\d+\\.\\d+$/.test(t));
                    
                    // Botón: buscar el verdadero nombre (no estrella, no número puro, no fracción 100/100)
                    const nameText = texts.find(t => t !== '★' && !/^\\d+\\/\\d+$/.test(t) && !/^[+-\\d.\\s]+$/.test(t));
                    const outcomeName = nameText || (texts.length > 1 ? texts[1] : texts[0]) || '';
                    
                    if (oddMatch) {
                        eventGroups[evId].push({
                            outcome: outcomeName,
                            odd: parseFloat(oddMatch),
                            mkt: mktMatch ? mktMatch[1] : ''
                        });
                    }
                });

                // Obtener nombre de equipos del DOM para fallback
                const eventEls = document.querySelectorAll('[class*="ev-"]');
                const nameCache = {};
                eventEls.forEach(el => {
                    const cls = el.className || '';
                    const evMatch = cls.match(/ev-(\\d+)/);
                    if (!evMatch) return;
                    const evId = evMatch[1];
                    if (nameCache[evId]) return;
                    
                    // Buscar en ancestros si hay un título para este evento
                    let parent = el.parentElement;
                    while (parent && parent !== document.body) {
                        const evtTitle = parent.querySelector('.KambiBC-event-item__event-name, .event-participants, [class*="event-name"]');
                        if (evtTitle && evtTitle.innerText.includes(' - ')) {
                            nameCache[evId] = evtTitle.innerText.trim();
                            break;
                        }
                        parent = parent.parentElement;
                    }
                });

                // Armar resultado
                for (const [evId, outcomes] of Object.entries(eventGroups)) {
                    if (outcomes.length >= 2) {
                        results.push({
                            event_id: evId,
                            team_text: nameCache[evId] || '',
                            outcomes: outcomes.slice(0, 3)
                        });
                    }
                }
                return results;
            }
            """)

            logger.info(f"[WPLAY] {len(raw_data)} grupos de eventos encontrados en {league_key}")

            # También extraemos nombres de equipos del HTML de forma más directa
            event_headers = await page.evaluate("""
            () => {
                const rows = [];
                // Wplay usa estructura: div.event-name > span (home) + span (away)
                // O: td.event-cell con texto "Home vs Away" / "Home/Away"
                const selectors = [
                    '.KambiBC-event-item__event-name',
                    '.event-participants',
                    'div[class*="coupon-event"] span[class*="name"]',
                    'span.KambiBC-event-participants__participant',
                ];
                selectors.forEach(sel => {
                    document.querySelectorAll(sel).forEach(el => {
                        const txt = el.innerText.trim();
                        if (txt.length > 2) rows.push(txt);
                    });
                });
                return [...new Set(rows)].slice(0, 100);
            }
            """)

            logger.debug(f"[WPLAY] Nombres encontrados: {event_headers[:10]}")

            await browser.close()

            # Procesar raw_data en WplayEvents
            norm = get_normalizer()
            for item in raw_data:
                try:
                    outcomes = item.get("outcomes", [])
                    if len(outcomes) < 2:
                        continue

                    # Intentar identificar home/draw/away por nombre del outcome
                    home_odd = draw_odd = away_odd = None
                    home_name = away_name = ""

                    for o in outcomes:
                        name = o.get("outcome", "").lower()
                        odd  = o.get("odd", 0)
                        if any(k in name for k in ["local", "home", "1"]) and "draw" not in name:
                            home_odd = odd
                            home_name = o.get("outcome", "Home")
                        elif any(k in name for k in ["empate", "draw", "x", "tie"]):
                            draw_odd = odd
                        elif any(k in name for k in ["visitante", "away", "2"]) and "draw" not in name:
                            away_odd = odd
                            away_name = o.get("outcome", "Away")

                    # Fallback: asignar por posición si no hubo match
                    if home_odd is None and len(outcomes) >= 1:
                        home_odd = outcomes[0]["odd"]
                        home_name = outcomes[0].get("outcome", "Local")
                    if len(outcomes) == 3 and draw_odd is None:
                        draw_odd = outcomes[1]["odd"]
                    if away_odd is None and len(outcomes) >= 2:
                        away_odd = outcomes[-1]["odd"]
                        away_name = outcomes[-1].get("outcome", "Visitante")

                    if not home_odd or not away_odd:
                        continue

                    # Intentar obtener nombres del team_text si está disponible
                    team_text = item.get("team_text", "")
                    if team_text:
                        parts = re.split(r'\s+-\s+|\s+vs\.?\s+|\s+/\s+', team_text, maxsplit=1, flags=re.IGNORECASE)
                        if len(parts) == 2:
                            home_name = parts[0]
                            away_name = parts[1]

                    # Descartar inmediatamente si los nombres son demasiado genéricos (evita cruces falsos)
                    gen_names = {"local", "home", "1", "visitante", "away", "2", "empate", "draw", "x"}
                    if home_name.lower().strip() in gen_names or away_name.lower().strip() in gen_names:
                        logger.debug(f"[WPLAY] Evento descartado por nombre genérico: {home_name} vs {away_name}")
                        continue

                    # Normalizar — solo si el nombre no es un número puro
                    def safe_norm(name: str, fallback: str) -> str:
                        # Quitar caracteres especiales (★, emojis, etc.)
                        clean_name = re.sub(r'[^\x00-\x7F\u00C0-\u024F]', '', name).strip()
                        # Ignorar si el nombre es numérico, cuota, o hándicap
                        clean = clean_name.lstrip('+').replace(',', '.')
                        if not clean_name or re.match(r'^[\d.\-+]+$', clean) or 'más' in name.lower() or 'menos' in name.lower():
                            return fallback
                        return norm.normalize(clean_name)

                    home = safe_norm(home_name, "Local")
                    away = safe_norm(away_name, "Visitante")

                    events.append(WplayEvent(
                        home_team=home,
                        away_team=away,
                        home_odd=home_odd,
                        draw_odd=draw_odd,
                        away_odd=away_odd,
                        league=league_key,
                        event_id=item["event_id"],
                    ))

                except Exception as e:
                    logger.debug(f"[WPLAY] Error parseando evento: {e}")
                    continue

    except Exception as e:
        logger.error(f"[WPLAY] Error general scraping {url}: {e}")

    logger.success(f"[WPLAY] {len(events)} eventos parseados de {league_key}")
    return events


def wplay_events_to_odds_entries(events: list[WplayEvent]) -> list[tuple[str, OddsEntry]]:
    """
    Convierte WplayEvents en OddsEntry con event_id para fusionar con datos de la API.
    Retorna lista de (event_id_key, OddsEntry).
    """
    entries = []
    for ev in events:
        base_key = f"{ev.home_team}|{ev.away_team}".lower()
        url = f"{BASE_URL}/es/t/"  # URL genérica

        # Home
        entries.append((base_key, OddsEntry(
            bookmaker=BOOKMAKER_NAME,
            outcome="home",
            odd=ev.home_odd,
            url=url,
        )))
        # Away
        entries.append((base_key, OddsEntry(
            bookmaker=BOOKMAKER_NAME,
            outcome="away",
            odd=ev.away_odd,
            url=url,
        )))
        # Draw (si existe)
        if ev.draw_odd:
            entries.append((base_key, OddsEntry(
                bookmaker=BOOKMAKER_NAME,
                outcome="draw",
                odd=ev.draw_odd,
                url=url,
            )))

    return entries


async def scrape_all_wplay() -> list[WplayEvent]:
    """Scrape todas las ligas configuradas en paralelo."""
    tasks = [
        scrape_league(url, key)
        for key, url in LEAGUE_URLS.items()
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    all_events: list[WplayEvent] = []
    for r in results:
        if isinstance(r, Exception):
            logger.error(f"[WPLAY] Error en gather: {r}")
        else:
            all_events.extend(r)
    return all_events


async def test_wplay_scraper():
    """Prueba rápida del scraper — ejecuta una sola liga."""
    logger.info("Probando scraper de Wplay (Copa Libertadores)...")
    url = LEAGUE_URLS["football_libertadores"]
    events = await scrape_league(url, "football_libertadores")

    if not events:
        logger.warning("No se encontraron eventos. El sitio puede haber cambiado su estructura.")
        return

    print(f"\n{'='*60}")
    print(f"  Wplay -- {len(events)} eventos encontrados")
    print(f"{'='*60}")
    for ev in events[:10]:
        print(f"  {ev.home_team} vs {ev.away_team}")
        print(f"    HOME: {ev.home_odd} | DRAW: {ev.draw_odd} | AWAY: {ev.away_odd}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    asyncio.run(test_wplay_scraper())
