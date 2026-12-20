"""Структуры данных для парсера poiskmetalla.ru"""
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Offer:
    """Одно предложение от поставщика."""

    # Товар
    product_name: str          # "Квадрат"
    size: str                  # "12"
    mark: str                  # "ст3" или "" если не указана
    description: str           # "Квадрат 12"

    # Цена
    price: int                 # 54990 или 0 если поставщик не указал
    currency: str              # "RUB"
    has_price: bool            # True если price > 0

    # Поставщик
    supplier_name: str         # "Стройоптторгсервис (СОТОС)"
    supplier_url: str          # https://poiskmetalla.ru/supplier/805-...
    supplier_id: Optional[int] # 805
    zam_id: Optional[int]      # 1080500307 (для модалки)
    price_updated: str         # "18.05.2026"
    product_url: str           # https://poiskmetalla.ru/product/...

    # География
    city: str                  # "Самара"
    region: str                # "Самарская область" (если есть в скобках)

    # Контакты
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
