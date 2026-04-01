"""
dashboard/server.py
Servidor web de MyApuesta — Dashboard en tiempo real con WebSockets.
Inicia con: python main.py dashboard
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
from loguru import logger

from config.settings import settings
from core.processors.arbitrage import ArbitrageEngine, SurebetResult, ValueBetResult
from core.providers.odds_api import get_odds_client
from scheduler.main_loop import MyApuestaScheduler


# ─── App ──────────────────────────────────────────────────────────────────────
app = FastAPI(title="MyApuesta Dashboard", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Estado global en memoria ─────────────────────────────────────────────────
class AppState:
    def __init__(self):
        self.surebets: list[dict] = []
        self.value_bets: list[dict] = []
        self.alerts_history: list[dict] = []
        self.last_scan: Optional[str] = None
        self.credits_remaining: int = -1
        self.is_scanning: bool = False
        self.scan_stats: dict = {}
        self.connections: set[WebSocket] = set()

state = AppState()
scheduler = MyApuestaScheduler()


# ─── WebSocket broadcast ──────────────────────────────────────────────────────
async def broadcast(event_type: str, data: dict):
    """Envía un evento a todos los clientes conectados."""
    message = json.dumps({"type": event_type, "data": data, "ts": datetime.now().isoformat()})
    dead = set()
    for ws in state.connections:
        try:
            await ws.send_text(message)
        except Exception:
            dead.add(ws)
    state.connections -= dead


# ─── Serialización de resultados ──────────────────────────────────────────────
def surebet_to_dict(sb: SurebetResult) -> dict:
    return {
        "id": sb.event.event_id,
        "home": sb.event.home_team,
        "away": sb.event.away_team,
        "sport": sb.event.sport,
        "date": sb.event.date_str,
        "market": sb.event.market,
        "profit_pct": sb.profit_pct,
        "margin": sb.margin,
        "total_stake": sb.total_stake,
        "guaranteed_return": sb.guaranteed_return,
        "best_odds": {
            k: {"bookmaker": v.bookmaker, "odd": v.odd, "url": v.url}
            for k, v in sb.best_odds.items()
        },
        "stakes": sb.stakes,
        "detected_at": datetime.now().strftime("%H:%M:%S"),
    }


def valuebet_to_dict(vb: ValueBetResult) -> dict:
    return {
        "id": f"{vb.event.event_id}|{vb.odds_entry.bookmaker}|{vb.odds_entry.outcome}",
        "home": vb.event.home_team,
        "away": vb.event.away_team,
        "sport": vb.event.sport,
        "date": vb.event.date_str,
        "bookmaker": vb.odds_entry.bookmaker,
        "outcome": vb.odds_entry.outcome,
        "odd": vb.odds_entry.odd,
        "edge_pct": vb.edge_pct,
        "kelly_fraction": vb.kelly_fraction,
        "kelly_stake": vb.kelly_stake,
        "url": vb.odds_entry.url,
        "detected_at": datetime.now().strftime("%H:%M:%S"),
    }


# ─── Scan con broadcast ───────────────────────────────────────────────────────
async def run_scan_with_broadcast():
    """Ejecuta un ciclo de análisis y envía resultados vía WebSocket."""
    if state.is_scanning:
        await broadcast("scan_error", {"message": "Un escaneo ya está en progreso (Wplay Scraper)..."})
        return {"error": "Scan en progreso"}

    state.is_scanning = True
    await broadcast("scan_start", {"message": "Iniciando escaneo..."})

    try:
        # Fetch events (Híbrido)
        events = await scheduler._get_events()
        
        # Intentar obtener la cuota de la API
        client = get_odds_client()
        if hasattr(client, 'quota') and client.quota:
            state.credits_remaining = client.quota.remaining
        else:
            state.credits_remaining = -1

        # Analyze
        engine = ArbitrageEngine()
        new_surebets = []
        new_valuebets = []

        from collections import defaultdict
        groups = defaultdict(list)
        for ev in events:
            groups[ev.event_id].append(ev)

        for event_id, evlist in groups.items():
            # Merge odds
            base = evlist[0]
            best_date = next((e.date_str for e in evlist if e.date_str and e.date_str != "Live/Próximo"), base.date_str)
            from core.processors.arbitrage import Event
            merged = Event(
                sport=base.sport,
                home_team=base.home_team,
                away_team=base.away_team,
                date_str=best_date,
                market=base.market,
                odds=[o for e in evlist for o in e.odds],
            )
            result = engine.analyze_event(merged)

            if result.get("surebet"):
                sb_dict = surebet_to_dict(result["surebet"])
                new_surebets.append(sb_dict)
                state.alerts_history.insert(0, {"type": "surebet", **sb_dict})
                await broadcast("surebet", sb_dict)

            for vb in result.get("value_bets", []):
                vb_dict = valuebet_to_dict(vb)
                new_valuebets.append(vb_dict)
                state.alerts_history.insert(0, {"type": "valuebet", **vb_dict})
                await broadcast("valuebet", vb_dict)

        # Update state
        state.surebets = new_surebets
        state.value_bets = new_valuebets
        state.last_scan = datetime.now().strftime("%H:%M:%S")
        state.alerts_history = state.alerts_history[:100]  # max 100

        stats = {
            "events": len(events),
            "surebets": len(new_surebets),
            "value_bets": len(new_valuebets),
            "credits": state.credits_remaining,
            "last_scan": state.last_scan,
        }
        state.scan_stats = stats
        await broadcast("scan_complete", stats)
        return stats

    except Exception as e:
        logger.error(f"[DASHBOARD] Error en scan: {e}")
        await broadcast("scan_error", {"message": str(e)})
        return {"error": str(e)}
    finally:
        state.is_scanning = False


# ─── Background auto-scan ─────────────────────────────────────────────────────
async def auto_scan_loop():
    """Ciclo automático de escaneo en background."""
    await asyncio.sleep(3)  # Espera inicial
    while True:
        await run_scan_with_broadcast()
        await asyncio.sleep(settings.scrape_interval_seconds)


@app.on_event("startup")
async def startup():
    asyncio.create_task(auto_scan_loop())
    logger.info("[DASHBOARD] Servidor iniciado. Auto-scan activo.")


# ─── API Endpoints ────────────────────────────────────────────────────────────

@app.get("/api/status")
async def get_status():
    return {
        "last_scan": state.last_scan,
        "credits_remaining": state.credits_remaining,
        "is_scanning": state.is_scanning,
        "surebets_count": len(state.surebets),
        "value_bets_count": len(state.value_bets),
        "stats": state.scan_stats,
    }

@app.get("/api/surebets")
async def get_surebets():
    return {"surebets": state.surebets}

@app.get("/api/valuebets")
async def get_valuebets():
    return {"value_bets": state.value_bets}

@app.get("/api/history")
async def get_history():
    return {"history": state.alerts_history}

@app.post("/api/scan")
async def manual_scan():
    """Dispara un scan manual desde el dashboard."""
    asyncio.create_task(run_scan_with_broadcast())
    return {"message": "Scan iniciado"}

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    state.connections.add(ws)
    logger.info(f"[WS] Cliente conectado. Total: {len(state.connections)}")
    # Enviar estado actual al conectarse
    await ws.send_text(json.dumps({
        "type": "init",
        "data": {
            "surebets": state.surebets,
            "value_bets": state.value_bets,
            "history": state.alerts_history[:20],
            "stats": state.scan_stats,
            "credits": state.credits_remaining,
            "last_scan": state.last_scan,
            "is_scanning": state.is_scanning,
        }
    }))
    try:
        while True:
            await ws.receive_text()  # Keep-alive
    except WebSocketDisconnect:
        state.connections.discard(ws)
        logger.info(f"[WS] Cliente desconectado. Total: {len(state.connections)}")


@app.get("/", response_class=HTMLResponse)
async def root():
    with open("dashboard/static/index.html", encoding="utf-8") as f:
        return f.read()


def start(host: str = "127.0.0.1", port: int = 8000):
    uvicorn.run(app, host=host, port=port, log_level="warning")
