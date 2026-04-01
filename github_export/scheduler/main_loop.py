"""
scheduler/main_loop.py
Orquestador principal del sistema MyApuesta.
Soporta dos modos de fuente de datos:
  - MODO API (recomendado): usa The Odds API — sin scraping, sin bloqueos
  - MODO SCRAPING (avanzado): usa Playwright directamente en cada casa
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime

from loguru import logger

from config.settings import settings
from core.alerts.telegram_bot import get_alerter
from core.processors.arbitrage import ArbitrageEngine, Event
from core.providers.odds_api import get_odds_client
from core.scrapers.wplay import WplayScraper
from core.scrapers.betplay import BetplayScraper
from core.scrapers.rushbet import RushbetScraper
from core.scrapers.yajuego import YajuegoScraper


class MyApuestaScheduler:
    """
    Orquestador del ciclo de datos-análisis-alerta.

    Flujo por ciclo:
    1. Obtiene eventos (via API o scrapers según configuración)
    2. Agrupa eventos por event_id entre todas las fuentes/casas
    3. Pasa cada grupo al ArbitrageEngine
    4. Envía alertas de surebets y value bets detectados
    5. Duerme hasta el siguiente ciclo
    """

    def __init__(self):
        self.engine  = ArbitrageEngine()
        self.alerter = get_alerter()
        self._alerted_events: set[str] = set()

    # ─── Fuente de datos ──────────────────────────────────────────────────────

    async def _fetch_via_api(self) -> list[Event]:
        """Obtiene cuotas desde The Odds API (modo recomendado)."""
        client = get_odds_client()
        if not client.api_key:
            logger.error(
                "[SCHEDULER] ODDS_API_KEY no configurada. "
                "Añádela en .env o cambia USE_ODDS_API=false para usar scrapers."
            )
            return []
        events = await client.get_all()
        logger.info(f"[API] {len(events)} eventos obtenidos desde The Odds API")
        return events

    async def _fetch_via_scrapers(self) -> list[Event]:
        """Obtiene cuotas scrapeando cada casa directamente."""
        scrapers = []
        if settings.enable_wplay:
            scrapers.append(WplayScraper())
        if settings.enable_betplay:
            scrapers.append(BetplayScraper())
        if settings.enable_rushbet:
            scrapers.append(RushbetScraper())
        if settings.enable_yajuego:
            scrapers.append(YajuegoScraper())

        if not scrapers:
            logger.warning("[SCHEDULER] No hay scrapers activos.")
            return []

        logger.info(f"[SCRAPERS] Lanzando {len(scrapers)} scrapers en paralelo...")
        tasks = [scraper.scrape_all() for scraper in scrapers]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        all_events: list[Event] = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.error(f"[SCRAPER {i}] Error: {result}")
            else:
                all_events.extend(result)
        return all_events

    async def _get_events(self) -> list[Event]:
        """Decide la fuente de datos y aplica estrategia híbrida."""
        events = []
        
        # 1. Fuente principal
        if settings.use_odds_api:
            events.extend(await self._fetch_via_api())
        else:
            events.extend(await self._fetch_via_scrapers())

        # 2. Estrategia híbrida: Agregar Wplay a los datos de la API
        if settings.use_odds_api and settings.enable_wplay:
            logger.info("[HYBRID] Inyectando cuotas locales de Wplay...")
            from core.scrapers.wplay_direct import scrape_all_wplay
            from core.processors.arbitrage import OddsEntry
            from core.processors.normalizer import get_normalizer
            
            wplay_raw = await scrape_all_wplay()
            
            for w_ev in wplay_raw:
                sport = "nba" if "nba" in w_ev.league else "football"
                market = "h2h" if sport == "nba" else "1X2"
                
                event = Event(
                    sport=sport,
                    home_team=w_ev.home_team,
                    away_team=w_ev.away_team,
                    date_str="Live/Próximo",
                    market=market,
                    odds=[]
                )
                
                url = "https://apuestas.wplay.co/"
                event.odds.append(OddsEntry("wplay", "home", w_ev.home_odd, url))
                event.odds.append(OddsEntry("wplay", "away", w_ev.away_odd, url))
                if w_ev.draw_odd:
                    event.odds.append(OddsEntry("wplay", "draw", w_ev.draw_odd, url))
                    
                events.append(event)
                
        return events

    # ─── Procesamiento ────────────────────────────────────────────────────────

    def _group_events_by_match(self, events: list[Event]) -> dict[str, list[Event]]:
        """Agrupa eventos del mismo partido entre distintas casas/fuentes."""
        groups: dict[str, list[Event]] = defaultdict(list)
        for event in events:
            groups[event.event_id].append(event)
        return groups

    def _merge_event_odds(self, events: list[Event]) -> Event:
        """Fusiona todas las OddsEntry de múltiples eventos en uno solo."""
        base = events[0]
        best_date = next((e.date_str for e in events if e.date_str and e.date_str != "Live/Próximo"), base.date_str)
        all_odds = [odd for ev in events for odd in ev.odds]
        return Event(
            sport=base.sport,
            home_team=base.home_team,
            away_team=base.away_team,
            date_str=best_date,
            market=base.market,
            odds=all_odds,
        )

    async def _process_and_alert(self, merged_event: Event) -> None:
        """Analiza un evento y envía alertas si hay oportunidades."""
        result = self.engine.analyze_event(merged_event)
        event_id = result["event_id"]

        surebet = result.get("surebet")
        if surebet:
            alert_key = f"surebet|{event_id}|{surebet.profit_pct:.2f}"
            if alert_key not in self._alerted_events:
                await self.alerter.alert_surebet(surebet)
                self._alerted_events.add(alert_key)

        for vb in result.get("value_bets", []):
            alert_key = (
                f"vb|{event_id}|{vb.odds_entry.bookmaker}|{vb.odds_entry.outcome}"
            )
            if alert_key not in self._alerted_events:
                await self.alerter.alert_value_bet(vb)
                self._alerted_events.add(alert_key)

    # ─── Ciclo principal ──────────────────────────────────────────────────────

    async def run_cycle(self) -> dict:
        """Ejecuta un ciclo completo. Retorna stats del ciclo."""
        start = datetime.now()
        source = "API" if settings.use_odds_api else "SCRAPERS"

        logger.info(f"\n{'='*60}")
        logger.info(f"  CICLO MYAPUESTA [{source}] — {start.strftime('%H:%M:%S')}")
        logger.info(f"{'='*60}")

        events = await self._get_events()
        stats = {
            "source": source,
            "events_raw": len(events),
            "events_unique": 0,
            "surebets": 0,
            "value_bets": 0,
            "elapsed_s": 0,
        }

        if not events:
            logger.warning("[SCHEDULER] Ciclo sin datos.")
            return stats

        groups = self._group_events_by_match(events)
        stats["events_unique"] = len(groups)
        logger.info(f"Partidos únicos: {len(groups)}")

        for event_id, event_list in groups.items():
            merged = self._merge_event_odds(event_list)
            result = self.engine.analyze_event(merged)

            if result.get("surebet"):
                stats["surebets"] += 1
            stats["value_bets"] += len(result.get("value_bets", []))

            await self._process_and_alert(merged)

        elapsed = (datetime.now() - start).total_seconds()
        stats["elapsed_s"] = round(elapsed, 1)

        logger.success(
            f"[CICLO OK] {stats['events_unique']} partidos | "
            f"{stats['surebets']} surebets | "
            f"{stats['value_bets']} value bets | "
            f"{elapsed:.1f}s"
        )
        return stats

    async def run_forever(self) -> None:
        """Ejecuta ciclos indefinidamente."""
        interval = settings.scrape_interval_seconds
        source   = "The Odds API" if settings.use_odds_api else "Scrapers"

        logger.info(f"MyApuesta iniciado | Fuente: {source} | Intervalo: {interval}s")
        await self.alerter.alert_system(
            f"Iniciado\nFuente: {source}\nIntervalo: {interval}s"
        )

        while True:
            try:
                await self.run_cycle()
            except KeyboardInterrupt:
                break
            except Exception as e:
                logger.error(f"[SCHEDULER] Error inesperado: {e}")

            logger.info(f"Próximo ciclo en {interval}s...")
            await asyncio.sleep(interval)


if __name__ == "__main__":
    scheduler = MyApuestaScheduler()
    asyncio.run(scheduler.run_forever())
