"""Excel-отчёт по результатам прогона.

Структура файла:
    «Сводка»     — по одной строке на позицию: тир, число предложений, цены.
    «Предложения» — все предложения, отсортированы: priced первыми по возрастанию,
                    дальше без цены. Аномально низкие цены подсвечены.
"""
from __future__ import annotations

from pathlib import Path
from statistics import median

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import Offer
from .quality import PRICE_ANOMALY_THRESHOLD_RUB, is_price_anomaly
from .runner import RunResult, SearchResult
from .sections import SECTIONS
from .url_builder import Position


HEADER_FONT = Font(bold=True)
HEADER_FILL = PatternFill("solid", fgColor="DDDDDD")
ANOMALY_FILL = PatternFill("solid", fgColor="FFE0B3")  # светло-оранжевый
NOPRICE_FILL = PatternFill("solid", fgColor="EEEEEE")


_LABEL_TEMPLATES: dict[str, tuple[str, ...]] = {
    # section -> кортеж имён параметров для вывода через "×"
    "kvadrat":           ("size",),
    "shveller":          ("size",),
    "krug":              ("diametr",),
    "prutok":            ("diametr",),
    "katanka":           ("diametr",),
    "pokovka":           ("diametr",),
    "shestigrannik":     ("size",),
    "lenta":             ("thickness", "width"),
    "polosa":            ("thickness", "width"),
    "shina":             ("thickness", "width"),
    "rulon":             ("thickness", "width"),
    "list":              ("thickness", "width", "length"),
    "plita":             ("thickness", "width", "length"),
    "profnastil":        ("thickness", "width", "length"),
    "truba":             ("diametr", "thickness_wall"),
    "truba_profilnaya":  ("height", "width", "thickness_wall"),
    "ugolok":            ("width", "height", "thickness_wall"),
    "profil":            ("height", "width", "thickness_wall"),
    "tavr":              ("osnovanie", "polka", "thickness"),
    "shveller_gnutyy":   ("osnovanie", "polka", "thickness"),
}


_T_TRUBA_MNEMONIC = {1: "эсв", 2: "бесш", 3: "вгп"}


def position_label(pos: Position) -> str:
    """Человеческое имя позиции: «Труба круглая эсв ОЦ Ø76×3 ст3»."""
    info = SECTIONS.get(pos.section)
    label = info.label if info else pos.section
    if not pos.params:
        return label

    p = pos.params

    # Модификаторы перед размером — тип трубы и оцинковка
    modifiers: list[str] = []
    t_truba = p.get("t_truba")
    if t_truba is not None:
        try:
            modifiers.append(_T_TRUBA_MNEMONIC[int(t_truba)])
        except (KeyError, ValueError, TypeError):
            modifiers.append(f"t_truba={t_truba}")
    if p.get("ocink"):
        modifiers.append("ОЦ")

    template = _LABEL_TEMPLATES.get(pos.section)
    if template:
        dims = [str(p[k]) for k in template if p.get(k) not in (None, "")]
        dims_str = "×".join(dims) if dims else ""
    else:
        pairs = ", ".join(f"{k}={v}" for k, v in p.items()
                          if v not in (None, "") and k not in ("t_truba", "ocink", "model", "mark"))
        dims_str = pairs

    parts = [label, *modifiers]
    if dims_str:
        parts.append(dims_str)

    # Марка в URL — model, в заявке может быть и mark
    mark = p.get("model") or p.get("mark")
    if mark:
        parts.append(str(mark))

    return " ".join(parts)


_OFFERS_COLUMNS = [
    ("Позиция",      "position"),
    ("Тир",          "tier"),
    ("Цена, ₽/т",    "price"),
    ("Аномалия",     "anomaly"),
    ("Поставщик",    "supplier_name"),
    ("Город",        "city"),
    ("Регион",       "region"),
    ("Размер",       "size"),
    ("Марка",        "mark"),
    ("Описание",     "description"),
    ("Прайс от",     "price_updated"),
    ("Телефоны",     "phones"),
    ("Email",        "emails"),
    ("URL товара",   "product_url"),
    ("URL поставщика", "supplier_url"),
    ("supplier_id",  "supplier_id"),
    ("zam_id",       "zam_id"),
]


def _offer_row(pos_label: str, tier: str, o: Offer) -> dict[str, object]:
    return {
        "position": pos_label,
        "tier": tier,
        "price": o.price if o.has_price else None,
        "anomaly": "да" if is_price_anomaly(o) else "",
        "supplier_name": o.supplier_name,
        "city": o.city,
        "region": o.region,
        "size": o.size,
        "mark": o.mark,
        "description": o.description,
        "price_updated": o.price_updated,
        "phones": "; ".join(o.phones),
        "emails": "; ".join(o.emails),
        "product_url": o.product_url,
        "supplier_url": o.supplier_url,
        "supplier_id": o.supplier_id,
        "zam_id": o.zam_id,
    }


def _sort_key(row: dict[str, object]) -> tuple:
    # priced (has price) — первыми; внутри — по возрастанию цены
    price = row["price"]
    return (0, price) if price is not None else (1, 0)


def _write_summary(wb: Workbook, result: RunResult) -> None:
    ws = wb.active
    ws.title = "Сводка"
    headers = [
        "Позиция", "Тир", "Тиры пробованы", "Города в фильтре",
        "Всего предложений", "С ценой", "Без цены", "Аномалии",
        "Мин цена, ₽/т", "Медиана, ₽/т", "Макс цена, ₽/т",
        "Страниц скачано",
    ]
    ws.append(headers)
    for col_idx, _ in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL

    for r in result.results:
        priced = [o.price for o in r.offers if o.has_price]
        anomalies = sum(1 for o in r.offers if is_price_anomaly(o))
        ws.append([
            position_label(r.position),
            r.tier,
            " → ".join(r.tiers_tried),
            ", ".join(r.cities_used) if r.cities_used else "(вся РФ)",
            len(r.offers),
            len(priced),
            len(r.offers) - len(priced),
            anomalies,
            min(priced) if priced else None,
            int(median(priced)) if priced else None,
            max(priced) if priced else None,
            r.pages_fetched,
        ])

    _auto_width(ws, headers)


def _write_offers(wb: Workbook, result: RunResult) -> None:
    ws = wb.create_sheet("Предложения")
    headers = [h for h, _ in _OFFERS_COLUMNS]
    keys = [k for _, k in _OFFERS_COLUMNS]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL

    for r in result.results:
        label = position_label(r.position)
        rows = [_offer_row(label, r.tier, o) for o in r.offers]
        rows.sort(key=_sort_key)
        for row in rows:
            ws.append([row[k] for k in keys])
            excel_row = ws.max_row
            # Подсветка строк
            if row["price"] is None:
                fill = NOPRICE_FILL
            elif row["anomaly"]:
                fill = ANOMALY_FILL
            else:
                fill = None
            if fill is not None:
                for col_idx in range(1, len(headers) + 1):
                    ws.cell(row=excel_row, column=col_idx).fill = fill

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = (
        f"A1:{get_column_letter(len(headers))}{ws.max_row}"
        if ws.max_row >= 2
        else f"A1:{get_column_letter(len(headers))}1"
    )
    _auto_width(ws, headers)


def _auto_width(ws, headers: list[str]) -> None:
    """Подгоняем ширину колонок под содержимое (приближённо)."""
    for col_idx, _ in enumerate(headers, 1):
        letter = get_column_letter(col_idx)
        max_len = len(str(ws.cell(row=1, column=col_idx).value or ""))
        for row_idx in range(2, ws.max_row + 1):
            v = ws.cell(row=row_idx, column=col_idx).value
            if v is None:
                continue
            n = len(str(v))
            if n > max_len:
                max_len = n
        ws.column_dimensions[letter].width = min(max_len + 2, 60)


def _write_suppliers(wb: Workbook, result: RunResult) -> None:
    """Лист «Поставщики»: уникальные поставщики с агрегированной статистикой.

    Использование: копировать колонку Email в mail merge.
    """
    ws = wb.create_sheet("Поставщики")
    headers = [
        "Поставщик", "Город", "Регион", "Email", "Телефоны",
        "Позиций уникальных", "Всего предложений",
        "Мин ₽/т", "Макс ₽/т",
        "supplier_id", "URL поставщика", "Прайс обновлён",
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL

    # Агрегация: ключ — supplier_id (если нет, fallback по имени)
    suppliers: dict[object, dict] = {}
    for sr in result.results:
        pos_label = position_label(sr.position)
        for o in sr.offers:
            key = o.supplier_id if o.supplier_id is not None else f"name:{o.supplier_name}"
            s = suppliers.setdefault(key, {
                "name": o.supplier_name,
                "city": o.city,
                "region": o.region,
                "supplier_id": o.supplier_id,
                "supplier_url": o.supplier_url,
                "positions": set(),
                "offers": 0,
                "emails": set(),
                "phones": set(),
                "prices": [],
                "last_updated": "",
            })
            s["positions"].add(pos_label)
            s["offers"] += 1
            s["emails"].update(o.emails)
            s["phones"].update(o.phones)
            if o.has_price:
                s["prices"].append(o.price)
            if o.price_updated and o.price_updated > s["last_updated"]:
                s["last_updated"] = o.price_updated

    rows = sorted(suppliers.values(),
                  key=lambda s: (-len(s["positions"]), -s["offers"], s["name"]))
    for s in rows:
        prices = s["prices"]
        ws.append([
            s["name"],
            s["city"],
            s["region"],
            "; ".join(sorted(s["emails"])),
            "; ".join(sorted(s["phones"])),
            len(s["positions"]),
            s["offers"],
            min(prices) if prices else None,
            max(prices) if prices else None,
            s["supplier_id"],
            s["supplier_url"],
            s["last_updated"],
        ])

    ws.freeze_panes = "A2"
    if ws.max_row >= 2:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"
    _auto_width(ws, headers)


def write_report(result: RunResult, path: str | Path) -> Path:
    """Сохранить XLSX с тремя листами. Возвращает путь к файлу."""
    path = Path(path)
    wb = Workbook()
    _write_summary(wb, result)
    _write_offers(wb, result)
    _write_suppliers(wb, result)

    # Лёгкая шапка для пользователя — закрепить и подравнять
    for ws in wb.worksheets:
        ws.freeze_panes = "A2"
        for cell in ws[1]:
            cell.alignment = Alignment(vertical="center")

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


__all__ = ["write_report", "position_label", "PRICE_ANOMALY_THRESHOLD_RUB"]
