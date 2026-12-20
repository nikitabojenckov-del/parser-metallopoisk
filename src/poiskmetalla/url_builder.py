"""Построение URL поиска на poiskmetalla.ru.

URL: https://poiskmetalla.ru/search/{section}?{params}&cityes[0]=...&page=N

Модуль намеренно «тупой»: принимает что дали и собирает строку. Логика
маппинга человеческого описания на section+params живёт выше (в голове).
"""
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote_plus

from .sections import SEARCH_PATHS, SECTIONS


BASE_URL = "https://poiskmetalla.ru"
DEFAULT_SEARCH_PATH = SEARCH_PATHS["metall"]


@dataclass
class Position:
    """Одна позиция заявки: что ищем.

    section — имя раздела как в URL (kvadrat, krug, lenta, ...).
    params  — query-параметры фильтра, например {"size": 12}.
              Значения None/"" пропускаются при сборке URL.
    """

    section: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.section:
            raise ValueError("Position.section is required")


def build_search_url(
    position: Position,
    cities: list[str] | None = None,
    page: int = 1,
) -> str:
    """Собрать URL поиска.

    cities — список фильтров географии (города/регионы/город (регион)).
             Идут в cityes[0], cityes[1], ... Сайт фильтрует по OR.
    page   — номер страницы, 1-based. Для page=1 параметр не добавляем.
    """
    if page < 1:
        raise ValueError(f"page must be >= 1, got {page}")

    parts: list[str] = []

    if cities:
        for i, city in enumerate(cities):
            if not city:
                continue
            parts.append(f"cityes[{i}]={quote_plus(city)}")

    for key, value in position.params.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={quote_plus(str(value))}")

    if page > 1:
        parts.append(f"page={page}")

    info = SECTIONS.get(position.section)
    path = SEARCH_PATHS[info.endpoint] if info else DEFAULT_SEARCH_PATH
    url = f"{BASE_URL}{path}/{position.section}"
    if parts:
        url = f"{url}?{'&'.join(parts)}"
    return url


def unknown_params(position: Position) -> list[str]:
    """Вернуть параметры, не зафиксированные в SECTIONS для этого раздела.

    Используется как мягкая валидация: предупреждаем о подозрительных именах.
    Универсальные параметры (model, gost, supplier, ...) считаются известными
    для любого раздела. Для неизвестного раздела возвращает [] (не валидируем).
    """
    info = SECTIONS.get(position.section)
    if info is None:
        return []
    return [k for k in position.params if not info.is_known_param(k)]
