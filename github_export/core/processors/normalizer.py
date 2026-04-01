"""
core/processors/normalizer.py
Normalizador de nombres de equipos usando rapidfuzz.
Resuelve el problema más crítico del proyecto: que "Lakers" y "LA Lakers"
sean reconocidos como el mismo equipo sin importar la casa de apuestas.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz, process
from loguru import logger

from config.settings import settings


class TeamNormalizer:
    """
    Normaliza nombres de equipos a un nombre canónico único.

    Estrategia en 3 capas:
    1. Lookup exacto en diccionario de aliases (O(1))
    2. Búsqueda fuzzy contra todos los aliases conocidos (O(n))
    3. Fallback: devuelve el nombre limpiado sin modificar
    """

    def __init__(self, aliases_path: Optional[Path] = None):
        path = aliases_path or settings.aliases_path
        self._canonical_map: dict[str, str] = {}   # alias -> nombre canónico
        self._all_aliases: list[str] = []
        self._threshold = settings.fuzzy_match_threshold
        self._load_aliases(path)

    def _load_aliases(self, path: Path) -> None:
        """Carga el JSON de aliases y construye el mapa invertido."""
        if not path.exists():
            logger.warning(f"Archivo de aliases no encontrado: {path}")
            return

        with open(path, encoding="utf-8") as f:
            data: dict[str, dict[str, list[str]]] = json.load(f)

        for sport_aliases in data.values():
            # Omitir valores que no sean diccionarios (ej: _comment)
            if not isinstance(sport_aliases, dict):
                continue
            for canonical, aliases in sport_aliases.items():
                # El nombre canónico también se mapea a sí mismo
                all_names = [canonical] + (aliases if isinstance(aliases, list) else [])
                for alias in all_names:
                    normalized_alias = self._clean(alias)
                    self._canonical_map[normalized_alias] = canonical

        self._all_aliases = list(self._canonical_map.keys())
        logger.info(f"Aliases cargados: {len(self._canonical_map)} entradas")

    @staticmethod
    def _clean(name: str) -> str:
        """Limpia el nombre para comparación: minúsculas, sin acentos básicos, sin puntuación extra."""
        name = name.lower().strip()
        # Normalización de caracteres comunes en español
        replacements = {
            "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
            "ü": "u", "ñ": "n", "à": "a", "è": "e", "ì": "i",
            "ò": "o", "ù": "u",
        }
        for src, dst in replacements.items():
            name = name.replace(src, dst)
        # Elimina puntuación extra pero conserva espacios
        name = re.sub(r"[^\w\s]", " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        return name

    @lru_cache(maxsize=512)
    def normalize(self, raw_name: str) -> str:
        """
        Devuelve el nombre canónico para un nombre crudo de equipo.

        Args:
            raw_name: Nombre como aparece en la casa de apuestas.

        Returns:
            Nombre canónico del equipo, o el nombre limpiado si no se encuentra match.
        """
        cleaned = self._clean(raw_name)

        # ── Capa 1: Lookup exacto ─────────────────────────────
        if cleaned in self._canonical_map:
            canonical = self._canonical_map[cleaned]
            logger.debug(f"[EXACT] '{raw_name}' → '{canonical}'")
            return canonical

        # ── Capa 2: Fuzzy matching ────────────────────────────
        if self._all_aliases:
            match, score, _ = process.extractOne(
                cleaned,
                self._all_aliases,
                scorer=fuzz.token_sort_ratio,  # robusto ante reordenamiento de palabras
            )
            if score >= self._threshold:
                canonical = self._canonical_map[match]
                logger.debug(
                    f"[FUZZY score={score}] '{raw_name}' → '{canonical}' (via '{match}')"
                )
                return canonical
            else:
                logger.warning(
                    f"[NO MATCH score={score}] '{raw_name}' — mejor candidato: '{match}'"
                )

        # ── Capa 3: Fallback ──────────────────────────────────
        logger.warning(f"[FALLBACK] '{raw_name}' sin match, se usa tal cual.")
        return raw_name.strip()

    def are_same_team(self, name_a: str, name_b: str) -> bool:
        """Devuelve True si dos nombres refieren al mismo equipo."""
        return self.normalize(name_a) == self.normalize(name_b)

    def add_alias(self, canonical: str, alias: str) -> None:
        """Añade un alias en tiempo de ejecución (útil para correcciones on-the-fly)."""
        cleaned = self._clean(alias)
        self._canonical_map[cleaned] = canonical
        if cleaned not in self._all_aliases:
            self._all_aliases.append(cleaned)
        self.normalize.cache_clear()
        logger.info(f"Alias añadido: '{alias}' → '{canonical}'")


# ─── Instancia global ────────────────────────────────────────────────────────
_normalizer: Optional[TeamNormalizer] = None


def get_normalizer() -> TeamNormalizer:
    """Factory singleton del normalizador."""
    global _normalizer
    if _normalizer is None:
        _normalizer = TeamNormalizer()
    return _normalizer


# ─── Demo / Test rápido ──────────────────────────────────────────────────────
if __name__ == "__main__":
    norm = TeamNormalizer()

    test_cases = [
        # (nombre_crudo, resultado_esperado)
        ("Lakers", "Los Angeles Lakers"),
        ("LA Lakers", "Los Angeles Lakers"),
        ("Millonarios", "Millonarios FC"),
        ("Millonarios FC", "Millonarios FC"),
        ("Nacional", "Atlético Nacional"),
        ("Atl. Nacional", "Atlético Nacional"),
        ("America de Cali", "América de Cali"),
        ("76ers", "Philadelphia 76ers"),
        ("Sixers", "Philadelphia 76ers"),
        ("GSW", "Golden State Warriors"),
    ]

    print("\n" + "=" * 60)
    print("  TEST: TeamNormalizer")
    print("=" * 60)
    all_pass = True
    for raw, expected in test_cases:
        result = norm.normalize(raw)
        status = "✅" if result == expected else "❌"
        if result != expected:
            all_pass = False
        print(f" {status} '{raw}' → '{result}'  (esperado: '{expected}')")

    print("=" * 60)
    print(f"  {'TODOS LOS TESTS PASARON ✅' if all_pass else 'HAY FALLOS ❌'}")
    print("=" * 60 + "\n")

    # Test cross-casa
    print("Cross-check casas:")
    pairs = [
        ("Lakers", "LA Lakers"),
        ("Millonarios", "Millonarios FC"),
        ("Nacional", "Atl. Nacional"),
    ]
    for a, b in pairs:
        same = norm.are_same_team(a, b)
        print(f"  {'✅' if same else '❌'} '{a}' == '{b}' → {same}")
