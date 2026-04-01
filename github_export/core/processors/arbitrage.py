"""
core/processors/arbitrage.py
Motor matemático de detección de Surebets y Value Bets.
Incluye el Criterio de Kelly para cálculo de stake óptimo.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
from loguru import logger

from config.settings import settings


# ─── Modelos de datos ─────────────────────────────────────────────────────────

@dataclass
class OddsEntry:
    """Cuota de un resultado específico en una casa de apuestas."""
    bookmaker: str          # Nombre de la casa: "betplay", "wplay", etc.
    outcome: str            # "home", "draw", "away" / "team_a", "team_b"
    odd: float              # La cuota decimal (ej: 2.10)
    url: str = ""           # URL directa a la apuesta


@dataclass
class Event:
    """Partido o evento deportivo con cuotas de múltiples casas."""
    sport: str              # "football", "nba"
    home_team: str          # Nombre canónico equipo local
    away_team: str          # Nombre canónico equipo visitante
    date_str: str           # Fecha como string (ej: "2024-06-15 20:00")
    market: str             # "1X2", "handicap", "winner"
    odds: list[OddsEntry] = field(default_factory=list)

    @property
    def event_id(self) -> str:
        """ID único del evento para deduplicación."""
        return f"{self.sport}|{self.home_team}|{self.away_team}|{self.market}"


@dataclass
class SurebetResult:
    """Resultado de un análisis de surebet."""
    event: Event
    profit_pct: float               # % de ganancia garantizada
    margin: float                   # Suma de inversos de cuotas (< 1 = surebet)
    best_odds: dict[str, OddsEntry] # outcome -> mejor cuota por outcome
    stakes: dict[str, float]        # outcome -> monto a apostar (COP)
    total_stake: float              # Inversión total
    guaranteed_return: float        # Retorno garantizado
    is_surebet: bool = True


@dataclass
class ValueBetResult:
    """Resultado de análisis de un value bet individual."""
    event: Event
    odds_entry: OddsEntry           # La cuota con valor
    implied_prob: float             # Probabilidad implícita de la cuota
    true_prob: float                # Tu estimación de probabilidad real
    edge_pct: float                 # Ventaja en %
    kelly_fraction: float           # Fracción de bankroll sugerida (Kelly)
    kelly_stake: float              # Monto a apostar (COP)
    is_value: bool = True


# ─── Motor de Cálculo ─────────────────────────────────────────────────────────

class ArbitrageEngine:
    """
    Motor principal de detección de discrepancias de cuotas.

    Detecta:
    - Surebets: cuando la suma de inversos de las MEJORES cuotas entre casas < 1
    - Value Bets: cuando una cuota implica una prob. menor a la "real" estimada
    """

    def __init__(self, bankroll: Optional[float] = None):
        self.bankroll = bankroll or settings.bankroll
        self.min_surebet_profit = settings.min_surebet_profit
        self.min_value_bet_edge = settings.min_value_bet_edge

    # ─── Surebet ──────────────────────────────────────────────────────────────

    def find_surebet(self, event: Event) -> Optional[SurebetResult]:
        """
        Analiza un evento y detecta si existe una surebet.

        Algoritmo:
        1. Agrupa cuotas por outcome
        2. Selecciona la mejor cuota (máxima) de cada outcome entre todas las casas
        3. Calcula la suma de los inversos: margin = Σ(1/odd_i)
        4. Si margin < 1, hay surebet. Profit = (1/margin - 1) * 100
        5. Calcula stakes proporcionales para garantizar el mismo retorno
        """
        if not event.odds:
            return None

        # Agrupa por outcome
        odds_by_outcome: dict[str, list[OddsEntry]] = {}
        for entry in event.odds:
            odds_by_outcome.setdefault(entry.outcome, []).append(entry)

        if len(odds_by_outcome) < 2:
            logger.debug(f"Evento {event.event_id}: < 2 outcomes, skip surebet.")
            return None

        # Mejor cuota por outcome
        best_odds: dict[str, OddsEntry] = {
            outcome: max(entries, key=lambda e: e.odd)
            for outcome, entries in odds_by_outcome.items()
        }

        # Margin = suma de inversos
        margin = sum(1.0 / entry.odd for entry in best_odds.values())

        profit_pct = (1.0 / margin - 1.0) * 100.0

        # Filtro de Sanidad: Un Arbitraje DEBE ocurrir entre al menos 2 casas distintas.
        bookies_used = set(entry.bookmaker for entry in best_odds.values())
        if len(bookies_used) == 1:
            logger.debug(f"[SUREBET RECHAZADA] Misma casa ({list(bookies_used)[0]}) en todas las opciones (bug de datos).")
            return None

        logger.debug(
            f"[SUREBET CHECK] {event.event_id} | margin={margin:.4f} | profit={profit_pct:.2f}%"
        )

        if margin >= 1.0 or profit_pct < self.min_surebet_profit:
            return None

        # ── Cálculo de stakes ─────────────────────────────────────────────────
        # Stake_i = (Total_stake / (odd_i * margin))
        total_stake = self.bankroll * 0.10  # Usa 10% del bankroll por defecto
        stakes = {
            outcome: (total_stake / (entry.odd * margin))
            for outcome, entry in best_odds.items()
        }
        guaranteed_return = total_stake / margin

        logger.success(
            f"🎯 SUREBET DETECTADA: {event.home_team} vs {event.away_team} | "
            f"Profit: {profit_pct:.2f}% | Margin: {margin:.4f}"
        )

        return SurebetResult(
            event=event,
            profit_pct=round(profit_pct, 3),
            margin=round(margin, 6),
            best_odds=best_odds,
            stakes={k: round(v, 0) for k, v in stakes.items()},
            total_stake=round(total_stake, 0),
            guaranteed_return=round(guaranteed_return, 0),
        )

    # ─── Value Bet ────────────────────────────────────────────────────────────

    def find_value_bet(
        self,
        event: Event,
        odds_entry: OddsEntry,
        true_probability: float,
    ) -> Optional[ValueBetResult]:
        """
        Detecta si una cuota individual tiene valor (value bet).

        Args:
            event: El evento deportivo.
            odds_entry: La cuota a evaluar.
            true_probability: Tu estimación de la probabilidad real (0.0 - 1.0).

        Returns:
            ValueBetResult si hay valor, None en caso contrario.
        """
        if not (0.0 < true_probability < 1.0):
            raise ValueError("true_probability debe estar entre 0 y 1 (exclusivo)")

        implied_prob = 1.0 / odds_entry.odd
        edge_pct = (true_probability - implied_prob) * 100.0

        logger.debug(
            f"[VALUE CHECK] {odds_entry.bookmaker}/{odds_entry.outcome} "
            f"odd={odds_entry.odd} implied={implied_prob:.2%} "
            f"true={true_probability:.2%} edge={edge_pct:.2f}%"
        )

        if edge_pct < self.min_value_bet_edge:
            return None

        kelly_fraction = self._kelly_criterion(odds_entry.odd, true_probability)
        kelly_stake = self.bankroll * kelly_fraction

        logger.success(
            f"💡 VALUE BET DETECTADO: {event.home_team} vs {event.away_team} | "
            f"{odds_entry.bookmaker} | odd={odds_entry.odd} | "
            f"Edge: {edge_pct:.2f}% | Kelly stake: ${kelly_stake:,.0f} COP"
        )

        return ValueBetResult(
            event=event,
            odds_entry=odds_entry,
            implied_prob=round(implied_prob, 4),
            true_prob=round(true_probability, 4),
            edge_pct=round(edge_pct, 3),
            kelly_fraction=round(kelly_fraction, 4),
            kelly_stake=round(kelly_stake, 0),
        )

    # ─── Criterio de Kelly ────────────────────────────────────────────────────

    @staticmethod
    def _kelly_criterion(decimal_odd: float, true_prob: float) -> float:
        """
        Calcula la fracción óptima de bankroll según el Criterio de Kelly.

        Fórmula: f* = (b*p - q) / b
        Donde:
            b = cuota neta (decimal_odd - 1)
            p = probabilidad de ganar (true_prob)
            q = probabilidad de perder (1 - true_prob)

        Aplica "Half Kelly" (fracción / 2) para reducir varianza.
        """
        b = decimal_odd - 1.0  # cuotas netas (ganancia por 1 unidad apostada)
        p = true_prob
        q = 1.0 - true_prob

        full_kelly = (b * p - q) / b

        # Protecciones
        if full_kelly <= 0:
            return 0.0

        half_kelly = full_kelly / 2.0  # Más conservador, reduce varianza
        capped_kelly = min(half_kelly, 0.10)  # Nunca más del 10% del bankroll

        return round(capped_kelly, 4)

    # ─── Análisis completo de un evento ──────────────────────────────────────

    def analyze_event(
        self,
        event: Event,
        true_probs: Optional[dict[str, float]] = None,
    ) -> dict:
        """
        Análisis completo: detecta surebets y value bets en un evento.

        Args:
            event: El evento con todas las cuotas cargadas.
            true_probs: Dict outcome -> probabilidad estimada (para value bets).
                        Ej: {"home": 0.55, "draw": 0.25, "away": 0.20}

        Returns:
            Dict con claves "surebet" y "value_bets".
        """
        result = {
            "event_id": event.event_id,
            "surebet": None,
            "value_bets": [],
        }

        # Surebet
        result["surebet"] = self.find_surebet(event)

        # Value bets (requiere probabilidades estimadas)
        if true_probs:
            for entry in event.odds:
                if entry.outcome in true_probs:
                    vb = self.find_value_bet(event, entry, true_probs[entry.outcome])
                    if vb:
                        result["value_bets"].append(vb)

        return result


# ─── Demo / Test rápido ──────────────────────────────────────────────────────
if __name__ == "__main__":
    engine = ArbitrageEngine(bankroll=1_000_000)  # 1M COP

    # Evento de prueba: Millonarios vs Nacional
    event = Event(
        sport="football",
        home_team="Millonarios FC",
        away_team="Atlético Nacional",
        date_str="2024-07-20 20:00",
        market="1X2",
        odds=[
            OddsEntry("betplay",  "home", 2.45, "https://betplay.com.co/..."),
            OddsEntry("wplay",    "home", 2.30, "https://wplay.co/..."),
            OddsEntry("betplay",  "draw", 3.10, "https://betplay.com.co/..."),
            OddsEntry("rushbet",  "draw", 3.40, "https://rushbet.co/..."),   # ← Mejor draw
            OddsEntry("wplay",    "away", 2.90, "https://wplay.co/..."),
            OddsEntry("yajuego",  "away", 3.05, "https://yajuego.co/..."),  # ← Mejor away
        ],
    )

    print("\n" + "=" * 65)
    print("  TEST: ArbitrageEngine")
    print("=" * 65)

    # Verificar si hay surebet
    # margin = 1/2.45 + 1/3.40 + 1/3.05 ≈ 0.408 + 0.294 + 0.328 = 1.030 → NO surebet
    # Pero probemos con cuotas que SÍ den surebet:
    event_arb = Event(
        sport="nba",
        home_team="Los Angeles Lakers",
        away_team="Golden State Warriors",
        date_str="2024-07-20 22:00",
        market="winner",
        odds=[
            OddsEntry("betplay", "home", 2.10, "https://betplay.com.co/nba/..."),
            OddsEntry("wplay",   "away", 2.20, "https://wplay.co/nba/..."),
        ],
    )
    # margin = 1/2.10 + 1/2.20 ≈ 0.4762 + 0.4545 = 0.9307 → SUREBET con 7.4% profit

    result = engine.find_surebet(event_arb)
    if result:
        print(f"\n✅ SUREBET ENCONTRADA:")
        print(f"   Evento : {result.event.home_team} vs {result.event.away_team}")
        print(f"   Profit : {result.profit_pct:.2f}%")
        print(f"   Margin : {result.margin:.6f}")
        print(f"   Stakes : {result.stakes}")
        print(f"   Retorno: ${result.guaranteed_return:,.0f} COP")
    else:
        print("\n❌ No hay surebet en este evento.")

    # Value Bet test
    print("\n" + "-" * 65)
    entry = OddsEntry("wplay", "home", 2.45, "https://wplay.co/...")
    vb = engine.find_value_bet(event, entry, true_probability=0.55)
    if vb:
        print(f"\n💡 VALUE BET:")
        print(f"   Casa   : {vb.odds_entry.bookmaker}")
        print(f"   Cuota  : {vb.odds_entry.odd}")
        print(f"   Edge   : {vb.edge_pct:.2f}%")
        print(f"   Kelly  : {vb.kelly_fraction:.4f} ({vb.kelly_fraction*100:.2f}%)")
        print(f"   Stake  : ${vb.kelly_stake:,.0f} COP")
    else:
        print("\n❌ No hay value bet con esa probabilidad.")

    print("=" * 65 + "\n")
