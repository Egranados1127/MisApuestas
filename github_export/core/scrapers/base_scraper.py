"""
core/scrapers/base_scraper.py
Clase base abstracta para todos los scrapers de casas de apuestas.
Gestiona user-agents aleatorios, delays humanos y manejo de errores.
"""
from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from typing import Optional

from fake_useragent import UserAgent
from loguru import logger
from playwright.async_api import async_playwright, Browser, BrowserContext, Page

from config.settings import settings
from core.processors.arbitrage import Event


class BaseScraper(ABC):
    """
    Scraper base con:
    - User-agent rotatorio
    - Delays asíncronos aleatorios (simula comportamiento humano)
    - Reintentos automáticos con backoff exponencial
    - Soporte de proxy opcional
    """

    BOOKMAKER_NAME: str = "base"        # Sobrescribir en subclases
    BASE_URL: str = ""                  # URL base de la casa

    def __init__(self):
        self._ua = UserAgent(browsers=["chrome", "firefox", "edge"])
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._max_retries = 3

    # ─── Propiedades ──────────────────────────────────────────────────────────

    @property
    def random_user_agent(self) -> str:
        return self._ua.random

    @property
    def proxy_config(self) -> Optional[dict]:
        if settings.use_proxy and settings.proxy_url:
            return {"server": settings.proxy_url}
        return None

    # ─── Métodos abstractos ───────────────────────────────────────────────────

    @abstractmethod
    async def scrape_football(self) -> list[Event]:
        """Extrae cuotas de fútbol (mercado 1X2)."""
        ...

    @abstractmethod
    async def scrape_nba(self) -> list[Event]:
        """Extrae cuotas de NBA (Ganador / Hándicap)."""
        ...

    # ─── Gestión de navegador ─────────────────────────────────────────────────

    async def _launch_browser(self) -> BrowserContext:
        """Lanza Playwright con configuración anti-detección."""
        playwright = await async_playwright().start()
        self._browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context_args = {
            "user_agent": self.random_user_agent,
            "viewport": {"width": random.randint(1280, 1920), "height": random.randint(720, 1080)},
            "locale": "es-CO",
            "timezone_id": "America/Bogota",
        }
        if self.proxy_config:
            context_args["proxy"] = self.proxy_config

        self._context = await self._browser.new_context(**context_args)

        # Inyecta script para ocultar señales de Playwright
        await self._context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
        """)

        return self._context

    async def _get_page(self) -> Page:
        """Obtiene o crea una página nueva con context activo."""
        if not self._context:
            await self._launch_browser()
        return await self._context.new_page()

    async def _close(self) -> None:
        """Cierra el navegador de forma limpia."""
        if self._browser:
            await self._browser.close()
            self._browser = None
            self._context = None

    # ─── Helpers de scraping ──────────────────────────────────────────────────

    async def _human_delay(self, min_ms: int = 800, max_ms: int = 3000) -> None:
        """Pausa aleatoria para simular comportamiento humano."""
        delay = random.randint(min_ms, max_ms) / 1000
        logger.debug(f"[{self.BOOKMAKER_NAME}] Human delay: {delay:.2f}s")
        await asyncio.sleep(delay)

    async def _navigate_with_retry(self, page: Page, url: str) -> bool:
        """
        Navega a una URL con reintentos y backoff exponencial.
        Retorna True si tuvo éxito.
        """
        for attempt in range(1, self._max_retries + 1):
            try:
                logger.info(f"[{self.BOOKMAKER_NAME}] Navegando a {url} (intento {attempt})")
                await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                await self._human_delay()
                return True
            except Exception as e:
                wait = 2 ** attempt  # Backoff exponencial: 2, 4, 8 segundos
                logger.warning(
                    f"[{self.BOOKMAKER_NAME}] Error en intento {attempt}: {e}. "
                    f"Esperando {wait}s..."
                )
                await asyncio.sleep(wait)

        logger.error(f"[{self.BOOKMAKER_NAME}] Falló la navegación a {url} tras {self._max_retries} intentos.")
        return False

    # ─── Método principal ─────────────────────────────────────────────────────

    async def scrape_all(self) -> list[Event]:
        """Scrapea fútbol y NBA, maneja el ciclo de vida del navegador."""
        events: list[Event] = []
        try:
            logger.info(f"[{self.BOOKMAKER_NAME.upper()}] Iniciando scraping...")
            football = await self.scrape_football()
            nba = await self.scrape_nba()
            events = football + nba
            logger.success(
                f"[{self.BOOKMAKER_NAME.upper()}] Scraping completo: "
                f"{len(football)} eventos fútbol, {len(nba)} eventos NBA"
            )
        except Exception as e:
            logger.error(f"[{self.BOOKMAKER_NAME.upper()}] Error crítico en scraping: {e}")
        finally:
            await self._close()
        return events
