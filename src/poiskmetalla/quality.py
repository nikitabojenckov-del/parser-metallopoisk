"""Качество данных в предложениях."""
from .models import Offer


PRICE_ANOMALY_THRESHOLD_RUB = 5000
"""Цена < этого порога — почти наверняка ошибка ввода (поставщик ввёл цену
за кг вместо тонны). Помечаем флагом, но не отбрасываем."""


def is_price_anomaly(offer: Offer) -> bool:
    return offer.has_price and offer.price < PRICE_ANOMALY_THRESHOLD_RUB
