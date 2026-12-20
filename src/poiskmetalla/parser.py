"""Парсер HTML-страниц poiskmetalla.ru.

Из HTML страницы /search/{раздел}?... извлекает список Offer.
"""
import re
from typing import Optional
from bs4 import BeautifulSoup, Tag

from .models import Offer


# Регулярки для извлечения значений
RE_SUPPLIER_ID_FROM_URL = re.compile(r"/supplier/(\d+)-")
RE_SUPPLIER_ZAM_SHOW = re.compile(r"supplier_zam_show\((\d+),\s*(\d+)\)")
RE_PRICE_UPDATED = re.compile(r"Прайс обновлён:\s*([\d.]+)")
RE_CITY_REGION = re.compile(r"^(.+?)\s*\((.+?)\)\s*$", re.DOTALL)


def _text(node: Optional[Tag], strip: bool = True) -> str:
    """Безопасно получить текст из узла."""
    if node is None:
        return ""
    text = node.get_text(separator=" ", strip=strip)
    return re.sub(r"\s+", " ", text).strip() if strip else text


def _parse_row(row: Tag) -> Optional[Offer]:
    """Распарсить одну строку таблицы (ul.row) в Offer.

    Возвращает None если строка некорректна.
    """
    # 10 li верхнего уровня
    lis = row.find_all("li", recursive=False)
    if len(lis) < 9:
        return None

    # 1. Наименование товара
    name_link = lis[0].find("a")
    product_name = _text(name_link) if name_link else _text(lis[0])
    product_url = name_link["href"] if name_link and name_link.has_attr("href") else ""

    # 2. Размер: "Размер:12" → "12"
    size_raw = _text(lis[1])
    size = size_raw.replace("Размер:", "").strip()

    # 3. Марка: "Марка:" → ""  или  "Марка:ст3" → "ст3"
    mark_raw = _text(lis[2])
    mark = mark_raw.replace("Марка:", "").strip()

    # 4. Цена + валюта (schema.org микроразметка)
    price_node = lis[3].find("span", attrs={"itemprop": "price"})
    currency_node = lis[3].find("span", attrs={"itemprop": "priceCurrency"})

    price_str = _text(price_node) if price_node else "0"
    # Убираем неразрывные пробелы и обычные
    price_str = re.sub(r"\s+", "", price_str)
    try:
        price = int(price_str)
    except ValueError:
        price = 0
    currency = _text(currency_node) or "RUB"

    # 5. Описание
    description = _text(lis[4])

    # 6. Поставщик
    supplier_link = lis[5].find("a", class_="supplier_zam_")
    supplier_name = _text(supplier_link) if supplier_link else ""
    supplier_url = (
        supplier_link["href"]
        if supplier_link and supplier_link.has_attr("href")
        else ""
    )

    # ID поставщика из URL
    supplier_id = None
    if supplier_url:
        m = RE_SUPPLIER_ID_FROM_URL.search(supplier_url)
        if m:
            supplier_id = int(m.group(1))

    # zam_id из onclick="supplier_zam_show(805, 1080500307)"
    zam_id = None
    notes_link = lis[5].find("a", attrs={"onclick": RE_SUPPLIER_ZAM_SHOW})
    if notes_link:
        m = RE_SUPPLIER_ZAM_SHOW.search(notes_link.get("onclick", ""))
        if m:
            # supplier_id из onclick должен совпадать с тем что из URL
            if supplier_id is None:
                supplier_id = int(m.group(1))
            zam_id = int(m.group(2))

    # Дата обновления прайса
    price_updated_text = _text(lis[5])
    m = RE_PRICE_UPDATED.search(price_updated_text)
    price_updated = m.group(1) if m else ""

    # 7. Город (Регион)
    city_text = _text(lis[6])
    city, region = _split_city_region(city_text)

    # 8. Телефоны - все ссылки callto:
    phones: list[str] = []
    for a in lis[7].find_all("a", href=True):
        href = a["href"]
        if href.startswith("callto:") or href.startswith("tel:"):
            phone = _text(a)
            if phone and phone not in phones:
                phones.append(phone)

    # 9. Email - все ссылки mailto:
    emails: list[str] = []
    if len(lis) > 8:
        for a in lis[8].find_all("a", href=True):
            href = a["href"]
            if href.startswith("mailto:"):
                email = _text(a) or href.replace("mailto:", "").strip()
                if email and email not in emails:
                    emails.append(email)

    return Offer(
        product_name=product_name,
        size=size,
        mark=mark,
        description=description,
        price=price,
        currency=currency,
        has_price=price > 0,
        supplier_name=supplier_name,
        supplier_url=supplier_url,
        supplier_id=supplier_id,
        zam_id=zam_id,
        price_updated=price_updated,
        product_url=product_url,
        city=city,
        region=region,
        phones=phones,
        emails=emails,
    )


def _split_city_region(text: str) -> tuple[str, str]:
    """Разобрать строку 'Самара (Самарская область)' → ('Самара', 'Самарская область').

    Если скобок нет — возвращаем (text, "").
    """
    text = text.strip()
    if not text:
        return "", ""
    m = RE_CITY_REGION.match(text)
    if m:
        city = m.group(1).strip()
        region = m.group(2).strip()
        return city, region
    return text, ""


def parse_offers(html: str) -> list[Offer]:
    """Извлечь все Offer из HTML-страницы poiskmetalla.ru.

    Возвращает пустой список, если на странице нет предложений
    (например, фильтр ничего не нашёл, или последняя страница пагинации).
    """
    soup = BeautifulSoup(html, "html.parser")

    table = soup.find("div", class_="table_metall")
    if table is None:
        # Возможно, страница без результатов или невалидный HTML
        return []

    offers: list[Offer] = []
    for row in table.find_all("ul", class_="row", recursive=False):
        offer = _parse_row(row)
        if offer is not None:
            offers.append(offer)

    return offers


def has_more_pages(html: str, current_count: int, page_size: int = 50) -> bool:
    """Эвристика: есть ли следующая страница пагинации.

    Простое правило: если на текущей странице ровно page_size предложений,
    скорее всего есть следующая. Если меньше — последняя.
    """
    return current_count >= page_size
