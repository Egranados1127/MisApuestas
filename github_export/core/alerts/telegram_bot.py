"""
core/alerts/telegram_bot.py
Módulo de alertas vía Telegram.
Envía mensajes formateados cuando se detecta una surebet o value bet.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx
from loguru import logger

from config.settings import settings

if TYPE_CHECKING:
    from core.processors.arbitrage import SurebetResult, ValueBetResult


# ─── Formateadores de mensajes ────────────────────────────────────────────────

def _format_surebet(result: "SurebetResult") -> str:
    """Construye el mensaje Markdown para una surebet."""
    ev = result.event
    lines = [
        "🎯 *SUREBET DETECTADA*",
        "",
        f"⚽ *{ev.home_team}* vs *{ev.away_team}*",
        f"🗓 {ev.date_str}  |  🏷 Mercado: `{ev.market}`",
        f"📈 Ganancia garantizada: *{result.profit_pct:.2f}%*",
        f"📐 Margin: `{result.margin:.6f}`",
        "",
        "*Cuotas y Casas:*",
    ]

    for outcome, entry in result.best_odds.items():
        stake = result.stakes.get(outcome, 0)
        lines.append(
            f"  • `{outcome.upper()}` → {entry.odd} @ *{entry.bookmaker.upper()}* "
            f"| Apostar: `${stake:,.0f} COP`"
        )
        if entry.url:
            lines.append(f"    🔗 [Ver apuesta]({entry.url})")

    lines += [
        "",
        f"💰 Inversión total: `${result.total_stake:,.0f} COP`",
        f"💵 Retorno garantizado: `${result.guaranteed_return:,.0f} COP`",
        "",
        f"⚡ _Alerta generada por MyApuesta_",
    ]
    return "\n".join(lines)


def _format_value_bet(result: "ValueBetResult") -> str:
    """Construye el mensaje Markdown para un value bet."""
    ev = result.event
    entry = result.odds_entry
    lines = [
        "💡 *VALUE BET DETECTADO*",
        "",
        f"⚽ *{ev.home_team}* vs *{ev.away_team}*",
        f"🗓 {ev.date_str}  |  🏷 Mercado: `{ev.market}`",
        "",
        f"🏦 Casa: *{entry.bookmaker.upper()}*",
        f"🎲 Outcome: `{entry.outcome.upper()}`",
        f"📊 Cuota: *{entry.odd}*",
        "",
        f"📉 Prob. implícita: `{result.implied_prob:.2%}`",
        f"📈 Prob. estimada real: `{result.true_prob:.2%}`",
        f"⚡ Ventaja (Edge): *{result.edge_pct:.2f}%*",
        "",
        f"🧮 Kelly fraction: `{result.kelly_fraction:.4f}` ({result.kelly_fraction*100:.2f}%)",
        f"💰 Stake sugerido: *${result.kelly_stake:,.0f} COP*",
    ]
    if entry.url:
        lines += ["", f"🔗 [Ver apuesta]({entry.url})"]

    lines.append("\n⚡ _Alerta generada por MyApuesta_")
    return "\n".join(lines)


# ─── Cliente Telegram ─────────────────────────────────────────────────────────

class TelegramAlerter:
    """
    Envía alertas al bot de Telegram de forma asíncrona.
    Usa httpx directamente para no depender del polling de python-telegram-bot.
    """

    BASE_URL = "https://api.telegram.org/bot{token}/sendMessage"

    def __init__(self):
        self.token = settings.telegram_bot_token
        self.chat_id = settings.telegram_chat_id
        self._enabled = bool(self.token and self.chat_id)
        if not self._enabled:
            logger.warning(
                "Telegram no configurado. Define TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en .env"
            )

    async def _send_raw(self, text: str) -> bool:
        """Envía un mensaje crudo. Retorna True si fue exitoso."""
        if not self._enabled:
            logger.info(f"[TELEGRAM SIMULADO]\n{text}")
            return False

        url = self.BASE_URL.format(token=self.token)
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": False,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                logger.info(f"✅ Alerta Telegram enviada. Status: {resp.status_code}")
                return True
        except httpx.HTTPStatusError as e:
            logger.error(f"Error HTTP Telegram: {e.response.status_code} — {e.response.text}")
        except Exception as e:
            logger.error(f"Error enviando Telegram: {e}")
        return False

    async def alert_surebet(self, result: "SurebetResult") -> bool:
        """Envía alerta de surebet."""
        message = _format_surebet(result)
        logger.info(
            f"Enviando alerta surebet: {result.event.home_team} vs {result.event.away_team}"
        )
        return await self._send_raw(message)

    async def alert_value_bet(self, result: "ValueBetResult") -> bool:
        """Envía alerta de value bet."""
        message = _format_value_bet(result)
        logger.info(
            f"Enviando alerta value bet: {result.event.home_team} vs {result.event.away_team}"
        )
        return await self._send_raw(message)

    async def alert_system(self, msg: str) -> bool:
        """Envía un mensaje de sistema (inicio, error crítico, etc.)."""
        text = f"🤖 *MyApuesta Sistema*\n\n{msg}"
        return await self._send_raw(text)

    def alert_surebet_sync(self, result: "SurebetResult") -> bool:
        """Versión sincrónica (para usar fuera de contextos async)."""
        return asyncio.run(self.alert_surebet(result))


# ─── Instancia global ─────────────────────────────────────────────────────────
_alerter: TelegramAlerter | None = None


def get_alerter() -> TelegramAlerter:
    global _alerter
    if _alerter is None:
        _alerter = TelegramAlerter()
    return _alerter
