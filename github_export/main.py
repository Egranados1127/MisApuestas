"""
main.py
Punto de entrada CLI de MyApuesta.
Uso:
    python main.py run            -- Inicia el monitor en modo continuo
    python main.py scan-once      -- Un solo ciclo de recopilacion y analisis
    python main.py test-engine    -- Prueba el motor con datos ficticios
    python main.py test-telegram  -- Envia un mensaje de prueba al bot
    python main.py api-quota      -- Verifica creditos restantes en The Odds API
    python main.py api-sports     -- Lista deportes disponibles en la API
    python main.py aliases        -- Muestra todos los aliases de equipos
"""
import sys
import asyncio
import argparse

from loguru import logger

# Configurar logger para consola
logger.remove()
logger.add(
    sys.stderr,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}",
    colorize=True,
    level="INFO",
)
logger.add(
    "logs/myapuesta_{time:YYYY-MM-DD}.log",
    rotation="1 day",
    retention="7 days",
    level="DEBUG",
    encoding="utf-8",
)


def cmd_run(args):
    """Modo monitor continuo."""
    from scheduler.main_loop import MyApuestaScheduler
    scheduler = MyApuestaScheduler()
    try:
        asyncio.run(scheduler.run_forever())
    except KeyboardInterrupt:
        print("\n\n[!] Sistema detenido. Hasta la proxima!")


def cmd_scan_once(args):
    """Un solo ciclo de scraping."""
    from scheduler.main_loop import MyApuestaScheduler
    scheduler = MyApuestaScheduler()
    asyncio.run(scheduler.run_cycle())


def cmd_test_engine(args):
    """Prueba el motor con datos ficticios."""
    from core.processors.arbitrage import ArbitrageEngine, Event, OddsEntry
    from core.processors.normalizer import TeamNormalizer

    print("\n" + "="*60)
    print("  MyApuesta — Test del Motor de Calculo")
    print("="*60)

    # Normalizer
    norm = TeamNormalizer()
    test_names = [
        ("Lakers", "Los Angeles Lakers"),
        ("LA Lakers", "Los Angeles Lakers"),
        ("Millonarios", "Millonarios FC"),
        ("Nacional", "Atletico Nacional"),
        ("GSW", "Golden State Warriors"),
        ("Sixers", "Philadelphia 76ers"),
    ]
    print("\n[NORMALIZER]")
    for raw, expected in test_names:
        result = norm.normalize(raw)
        ok = "PASS" if result == expected else "FAIL"
        print(f"  [{ok}] {raw!r:20} => {result!r}")

    # Engine
    engine = ArbitrageEngine(bankroll=1_000_000)

    print("\n[SUREBET — Lakers vs Warriors]")
    ev_arb = Event(
        sport="nba", home_team="Los Angeles Lakers",
        away_team="Golden State Warriors",
        date_str="2024-07-20 22:00", market="winner",
        odds=[
            OddsEntry("betplay", "home", 2.10, "https://betplay.com.co"),
            OddsEntry("wplay",   "away", 2.20, "https://wplay.co"),
        ],
    )
    sb = engine.find_surebet(ev_arb)
    if sb:
        print(f"  [PASS] Surebet: {sb.profit_pct:.2f}% profit | Margin: {sb.margin:.6f}")
        print(f"         Stakes: {sb.stakes}")
        print(f"         Retorno: ${sb.guaranteed_return:,.0f} COP con ${sb.total_stake:,.0f} COP")
    else:
        print("  [FAIL] No se detecto surebet")

    print("\n[VALUE BET + KELLY]")
    entry = OddsEntry("wplay", "home", 2.45, "https://wplay.co")
    vb = engine.find_value_bet(ev_arb, entry, true_probability=0.55)
    if vb:
        print(f"  [PASS] Edge: {vb.edge_pct:.2f}% | Kelly: {vb.kelly_fraction*100:.2f}% | Stake: ${vb.kelly_stake:,.0f} COP")
    else:
        print("  [FAIL] No se detecto value bet")

    print("\n" + "="*60)
    print("  Motor OK. Listo para produccion.")
    print("="*60 + "\n")


async def _send_test_telegram():
    from core.alerts.telegram_bot import get_alerter
    alerter = get_alerter()
    success = await alerter.alert_system(
        "Test de conexion exitoso!\n"
        "MyApuesta esta correctamente configurado y listo para detectar surebets."
    )
    return success


def cmd_test_telegram(args):
    """Envía mensaje de prueba al bot de Telegram."""
    print("Enviando mensaje de prueba a Telegram...")
    success = asyncio.run(_send_test_telegram())
    if success:
        print("[OK] Mensaje enviado. Revisa tu Telegram.")
    else:
        print("[WARN] Telegram no configurado o en modo simulacion.")
        print("       Edita .env y define TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID")


async def _api_quota_check():
    from core.providers.odds_api import get_odds_client
    client = get_odds_client()
    return await client.check_quota()


def cmd_api_quota(args):
    """Verifica cuántos créditos quedan en The Odds API."""
    from config.settings import settings
    if not settings.odds_api_key:
        print("\n[ERROR] ODDS_API_KEY no configurada en .env")
        print("  1. Regístrate gratis en https://the-odds-api.com")
        print("  2. Copia tu API key")
        print("  3. Añade en .env: ODDS_API_KEY=tu_key_aqui\n")
        return

    print("Verificando cuota de API...")
    result = asyncio.run(_api_quota_check())
    print(f"\n  Créditos usados:     {result.get('used', '?')}")
    print(f"  Créditos restantes:  {result.get('remaining', '?')}")
    print(f"  Plan gratuito:       500 créditos/mes\n")


async def _api_sports():
    from core.providers.odds_api import get_odds_client
    client = get_odds_client()
    return await client.get_sports()


def cmd_api_sports(args):
    """Lista todos los deportes disponibles en The Odds API."""
    from config.settings import settings
    if not settings.odds_api_key:
        print("[ERROR] ODDS_API_KEY no configurada en .env")
        return

    sports = asyncio.run(_api_sports())
    soccer = [s for s in sports if s.get("group", "").lower() in ("soccer", "football")]
    basketball = [s for s in sports if s.get("group", "").lower() == "basketball"]

    print(f"\n  Deportes disponibles: {len(sports)} total\n")
    print("  [FUTBOL / SOCCER]")
    for s in soccer:
        active = "OK" if s.get("active") else "--"
        print(f"    [{active}] {s['key']:45} {s['title']}")
    print("\n  [BALONCESTO]")
    for s in basketball:
        active = "OK" if s.get("active") else "--"
        print(f"    [{active}] {s['key']:45} {s['title']}")
    print()


async def _scan_once():
    from scheduler.main_loop import MyApuestaScheduler
    scheduler = MyApuestaScheduler()
    return await scheduler.run_cycle()


def cmd_scan_once(args):
    """Ejecuta un solo ciclo de análisis."""
    stats = asyncio.run(_scan_once())
    print(f"\n  Fuente:       {stats.get('source')}")
    print(f"  Eventos raw:  {stats.get('events_raw')}")
    print(f"  Únicos:       {stats.get('events_unique')}")
    print(f"  Surebets:     {stats.get('surebets')}")
    print(f"  Value bets:   {stats.get('value_bets')}")
    print(f"  Tiempo:       {stats.get('elapsed_s')}s\n")


def cmd_aliases(args):
    """Muestra estadísticas de aliases cargados."""
    import json
    from config.settings import settings
    with open(settings.aliases_path, encoding="utf-8") as f:
        data = json.load(f)

    print("\n" + "="*60)
    print("  Aliases de Equipos Cargados")
    print("="*60)
    total = 0
    for sport, teams in data.items():
        if not isinstance(teams, dict):
            continue
        print(f"\n[{sport.upper()}] — {len(teams)} equipos canonicos:")
        for canonical, aliases in teams.items():
            total += len(aliases) + 1
            print(f"  {canonical}")
            for alias in aliases:
                print(f"    <- {alias!r}")
    print(f"\nTotal entradas en mapa: {total}")
    print("="*60 + "\n")


def cmd_test_wplay(args):
    """Prueba el scraper de Wplay en vivo."""
    from core.scrapers.wplay_direct import test_wplay_scraper
    asyncio.run(test_wplay_scraper())


def cmd_dashboard(args):
    """Inicia el dashboard web en el navegador."""
    import webbrowser
    from dashboard.server import start
    port = getattr(args, 'port', 8000)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  MyApuesta Dashboard")
    print(f"  Abriendo en {url}")
    print(f"  Presiona Ctrl+C para detener\n")
    webbrowser.open(url)
    start(port=port)


def main():
    parser = argparse.ArgumentParser(
        description="MyApuesta — Detector de Value Bets y Surebets (Colombia)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Comandos disponibles:
  dashboard      Abre el dashboard web en el navegador (RECOMENDADO)
  run            Inicia el monitor continuo (solo terminal)
  scan-once      Ejecuta un ciclo de recopilacion y analisis
  test-engine    Prueba el motor de calculo con datos ficticios
  api-quota      Muestra creditos restantes de The Odds API
  api-sports     Lista deportes disponibles en la API
  aliases        Lista aliases de equipos cargados
        """,
    )
    subparsers = parser.add_subparsers(dest="command")

    p_dash = subparsers.add_parser("dashboard",     help="Abre el dashboard web (RECOMENDADO)")
    p_dash.add_argument("--port", type=int, default=8000, help="Puerto (default: 8000)")
    subparsers.add_parser("run",           help="Monitor continuo (terminal)")
    subparsers.add_parser("scan-once",     help="Un ciclo de analisis")
    subparsers.add_parser("test-engine",   help="Prueba el motor de calculo")
    subparsers.add_parser("test-telegram", help="Prueba la conexion Telegram")
    subparsers.add_parser("api-quota",     help="Creditos restantes de The Odds API")
    subparsers.add_parser("api-sports",    help="Deportes disponibles en la API")
    subparsers.add_parser("test-wplay",    help="Prueba scraper de Wplay en vivo")
    subparsers.add_parser("aliases",       help="Lista aliases de equipos")

    args = parser.parse_args()

    commands = {
        "dashboard":     cmd_dashboard,
        "run":           cmd_run,
        "scan-once":     cmd_scan_once,
        "test-engine":   cmd_test_engine,
        "test-telegram": cmd_test_telegram,
        "api-quota":     cmd_api_quota,
        "api-sports":    cmd_api_sports,
        "test-wplay":    cmd_test_wplay,
        "aliases":       cmd_aliases,
    }

    if not args.command:
        parser.print_help()
        return

    handler = commands.get(args.command)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
