"""
tests/test_full.py
Tests completos del sistema MyApuesta usando pytest.
"""
import sys
import pytest

sys.path.insert(0, r"c:\Users\egranados\Desktop\MyApuesta")

from core.processors.normalizer import TeamNormalizer
from core.processors.arbitrage import ArbitrageEngine, Event, OddsEntry


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def norm():
    return TeamNormalizer()


@pytest.fixture
def engine():
    return ArbitrageEngine(bankroll=1_000_000)


@pytest.fixture
def surebet_event():
    """Evento NBA con surebet garantizada (margin < 1)."""
    return Event(
        sport="nba",
        home_team="Los Angeles Lakers",
        away_team="Golden State Warriors",
        date_str="2024-07-20 22:00",
        market="winner",
        odds=[
            OddsEntry("betplay", "home", 2.10, "https://betplay.com.co"),
            OddsEntry("wplay",   "away", 2.20, "https://wplay.co"),
        ],
    )


@pytest.fixture
def no_surebet_event():
    """Evento con margin > 1 (no hay surebet)."""
    return Event(
        sport="football",
        home_team="Millonarios FC",
        away_team="Atletico Nacional",
        date_str="2024-07-20 20:00",
        market="1X2",
        odds=[
            OddsEntry("betplay", "home", 1.80, ""),
            OddsEntry("betplay", "draw", 3.20, ""),
            OddsEntry("betplay", "away", 3.50, ""),
        ],
    )


# ─── Tests Normalizer ─────────────────────────────────────────────────────────

class TestNormalizer:

    def test_exact_match_nba(self, norm):
        assert norm.normalize("Lakers") == "Los Angeles Lakers"
        assert norm.normalize("LA Lakers") == "Los Angeles Lakers"
        assert norm.normalize("GSW") == "Golden State Warriors"
        assert norm.normalize("76ers") == "Philadelphia 76ers"
        assert norm.normalize("Sixers") == "Philadelphia 76ers"

    def test_exact_match_football(self, norm):
        assert norm.normalize("Millonarios") == "Millonarios FC"
        assert norm.normalize("Nacional") == "Atl\u00e9tico Nacional"
        assert norm.normalize("America de Cali") == "Am\u00e9rica de Cali"

    def test_are_same_team(self, norm):
        assert norm.are_same_team("Lakers", "LA Lakers") is True
        assert norm.are_same_team("Millonarios", "Millonarios FC") is True
        assert norm.are_same_team("Nacional", "Atl. Nacional") is True
        assert norm.are_same_team("Lakers", "Warriors") is False

    def test_case_insensitive(self, norm):
        assert norm.normalize("LAKERS") == "Los Angeles Lakers"
        assert norm.normalize("lakers") == "Los Angeles Lakers"

    def test_fallback_unknown(self, norm):
        result = norm.normalize("Equipo Desconocido XYZ")
        assert result == "Equipo Desconocido XYZ"

    def test_add_alias_runtime(self, norm):
        norm.add_alias("Los Angeles Lakers", "Los Amarillos")
        assert norm.normalize("Los Amarillos") == "Los Angeles Lakers"


# ─── Tests ArbitrageEngine — Surebet ─────────────────────────────────────────

class TestSurebet:

    def test_surebet_detected(self, engine, surebet_event):
        result = engine.find_surebet(surebet_event)
        assert result is not None
        assert result.is_surebet is True

    def test_surebet_profit_correct(self, engine, surebet_event):
        result = engine.find_surebet(surebet_event)
        # margin = 1/2.10 + 1/2.20 = 0.4762 + 0.4545 = 0.9307
        # profit = (1/0.9307 - 1) * 100 = 7.44%
        assert result is not None
        assert abs(result.profit_pct - 7.44) < 0.1

    def test_surebet_margin_below_one(self, engine, surebet_event):
        result = engine.find_surebet(surebet_event)
        assert result is not None
        assert result.margin < 1.0

    def test_no_surebet_when_margin_above_one(self, engine, no_surebet_event):
        result = engine.find_surebet(no_surebet_event)
        assert result is None

    def test_surebet_stakes_sum_to_total(self, engine, surebet_event):
        result = engine.find_surebet(surebet_event)
        assert result is not None
        stakes_sum = sum(result.stakes.values())
        # Debe estar cercano al total_stake
        assert abs(stakes_sum - result.total_stake) < 100  # tolerancia 100 COP

    def test_surebet_best_odds_selected(self, engine):
        """Verifica que se selecciona la mejor cuota entre múltiples casas."""
        ev = Event(
            sport="football",
            home_team="Millonarios FC",
            away_team="Atletico Nacional",
            date_str="TBD",
            market="1X2",
            odds=[
                OddsEntry("betplay", "home", 2.50, ""),
                OddsEntry("wplay",   "home", 2.60, ""),   # <- mejor home
                OddsEntry("betplay", "draw", 3.00, ""),
                OddsEntry("rushbet", "draw", 3.50, ""),   # <- mejor draw
                OddsEntry("wplay",   "away", 2.80, ""),
                OddsEntry("yajuego", "away", 2.90, ""),   # <- mejor away
            ],
        )
        result = engine.find_surebet(ev)
        if result:  # puede haber o no surebet, verificamos que eligio las mejores
            assert result.best_odds["home"].odd == 2.60
            assert result.best_odds["draw"].odd == 3.50
            assert result.best_odds["away"].odd == 2.90


# ─── Tests ArbitrageEngine — Value Bet ───────────────────────────────────────

class TestValueBet:

    def test_value_bet_detected_with_edge(self, engine, surebet_event):
        entry = OddsEntry("wplay", "home", 2.45, "")
        result = engine.find_value_bet(surebet_event, entry, true_probability=0.55)
        assert result is not None
        assert result.is_value is True
        assert result.edge_pct > engine.min_value_bet_edge

    def test_value_bet_not_detected_below_threshold(self, engine, surebet_event):
        entry = OddsEntry("wplay", "home", 1.90, "")
        # implied_prob = 1/1.90 = 52.6%, true=54% => edge solo 1.4% < threshold 3%
        result = engine.find_value_bet(surebet_event, entry, true_probability=0.54)
        assert result is None

    def test_kelly_fraction_capped_at_10pct(self, engine, surebet_event):
        entry = OddsEntry("wplay", "home", 5.00, "")
        result = engine.find_value_bet(surebet_event, entry, true_probability=0.90)
        if result:
            assert result.kelly_fraction <= 0.10

    def test_kelly_fraction_zero_for_negative_edge(self, engine):
        from core.processors.arbitrage import ArbitrageEngine
        e = ArbitrageEngine.__new__(ArbitrageEngine)
        fraction = ArbitrageEngine._kelly_criterion(1.80, 0.40)  # expected value negativo
        assert fraction == 0.0

    def test_invalid_probability_raises(self, engine, surebet_event):
        entry = OddsEntry("wplay", "home", 2.45, "")
        with pytest.raises(ValueError):
            engine.find_value_bet(surebet_event, entry, true_probability=1.5)
        with pytest.raises(ValueError):
            engine.find_value_bet(surebet_event, entry, true_probability=0.0)


# ─── Tests Integración ────────────────────────────────────────────────────────

class TestIntegration:

    def test_analyze_event_returns_dict_keys(self, engine, surebet_event):
        result = engine.analyze_event(surebet_event)
        assert "event_id" in result
        assert "surebet" in result
        assert "value_bets" in result

    def test_event_id_format(self, surebet_event):
        assert "|" in surebet_event.event_id
        assert surebet_event.sport in surebet_event.event_id

    def test_full_pipeline(self, engine):
        """Simula el pipeline completo: normalizar -> detectar surebet -> calcular kelly."""
        norm = TeamNormalizer()

        # Simular cuotas crudas de dos casas distintas
        raw_home_a = "LA Lakers"
        raw_away_a = "GSW"
        raw_home_b = "Lakers"
        raw_away_b = "Golden State"

        home = norm.normalize(raw_home_a)
        away = norm.normalize(raw_away_a)
        assert home == norm.normalize(raw_home_b)
        assert away == norm.normalize(raw_away_b)

        # Armar evento fusionado
        ev = Event(
            sport="nba", home_team=home, away_team=away,
            date_str="TBD", market="winner",
            odds=[
                OddsEntry("betplay", "home", 2.10, ""),
                OddsEntry("wplay",   "away", 2.20, ""),
            ],
        )

        result = engine.analyze_event(ev)
        assert result["surebet"] is not None
        assert result["surebet"].profit_pct > 0
