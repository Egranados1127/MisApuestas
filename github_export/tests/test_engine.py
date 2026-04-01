import sys
sys.path.insert(0, r'c:\Users\egranados\Desktop\MyApuesta')

from core.processors.normalizer import TeamNormalizer
from core.processors.arbitrage import ArbitrageEngine, Event, OddsEntry

# ===== Test Normalizer =====
norm = TeamNormalizer()
tests = [
    ('Lakers', 'Los Angeles Lakers'),
    ('LA Lakers', 'Los Angeles Lakers'),
    ('Millonarios', 'Millonarios FC'),
    ('Nacional', 'Atletico Nacional'),
    ('76ers', 'Philadelphia 76ers'),
    ('GSW', 'Golden State Warriors'),
    ('Blazers', 'Portland Trail Blazers'),
]

print('=' * 55)
print('  TEST NORMALIZER')
print('=' * 55)
all_pass = True
for raw, expected in tests:
    result = norm.normalize(raw)
    ok = 'PASS' if result == expected else 'FAIL'
    if result != expected:
        all_pass = False
    print(f'  [{ok}] {raw!r} -> {result!r}')
print(f'  Resultado: {"ALL PASS" if all_pass else "HAY FALLOS"}')

# ===== Test ArbitrageEngine =====
print()
print('=' * 55)
print('  TEST ARBITRAGE ENGINE (Surebet)')
print('=' * 55)
engine = ArbitrageEngine(bankroll=1_000_000)
ev = Event(
    sport='nba',
    home_team='Los Angeles Lakers',
    away_team='Golden State Warriors',
    date_str='2024-07-20 22:00',
    market='winner',
    odds=[
        OddsEntry('betplay', 'home', 2.10, 'https://betplay.com.co'),
        OddsEntry('wplay',   'away', 2.20, 'https://wplay.co'),
    ],
)
sb = engine.find_surebet(ev)
if sb:
    print(f'  [PASS] Surebet detectada: {sb.profit_pct:.2f}% profit')
    print(f'         Margin: {sb.margin:.6f}')
    print(f'         Stakes: {sb.stakes}')
else:
    print('  [FAIL] No se detecto surebet')

print()
print('=' * 55)
print('  TEST VALUE BET + KELLY')
print('=' * 55)
entry = OddsEntry('wplay', 'home', 2.45, 'https://wplay.co')
vb = engine.find_value_bet(ev, entry, true_probability=0.55)
if vb:
    print(f'  [PASS] Value bet detectado')
    print(f'         Edge: {vb.edge_pct:.2f}%')
    print(f'         Kelly: {vb.kelly_fraction:.4f} => {vb.kelly_stake:,.0f} COP')
else:
    print('  [FAIL] No se detecto value bet')
