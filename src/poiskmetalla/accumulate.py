"""Накопление мастер-базы поставщиков из ежедневных прогонов.

Читает результат прогона (offers.json — список result-объектов с .offers[])
и обновляет в каталоге <store>:

  suppliers.json        — дедуп поставщиков (first/last seen, контакты, счётчики)
  offers_history.jsonl  — история офферов/цен по дням (append, дедуп по день+zam_id)
  suppliers.xlsx        — читаемый отчёт по поставщикам (+ пометка новых)

Печатает сводку: всего поставщиков / новых за прогон / офферов добавлено.

Запуск:
    python -m poiskmetalla.accumulate --offers output/offers.json --store output/master
Модуль самодостаточен (stdlib + openpyxl), не импортирует другие модули пакета.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Iterable


def _flatten_offers(raw: Any) -> list[dict]:
    """offers.json → плоский список офферов с добавленным полем section.

    Поддерживает два формата:
      * старый: raw — список result-объектов;
      * новый (умный обход): raw — dict со ключом "results" (+ "summary").
    """
    out: list[dict] = []
    if isinstance(raw, dict):
        raw = raw.get("results", [])
    if not isinstance(raw, list):
        return out
    for res in raw:
        if not isinstance(res, dict):
            continue
        section = (res.get("position") or {}).get("section")
        for o in res.get("offers", []) or []:
            oo = dict(o)
            oo.setdefault("section", section)
            out.append(oo)
    return out


def _norm(v: Any) -> str:
    return "" if v is None else str(v)


# Юрформы и префиксы, которые не относятся к «телу» названия компании.
_LEGAL_FORMS = (
    "ооо", "оао", "зао", "пао", "ао", "ип", "нпо", "нпф", "пкф", "птф",
    "тпк", "тк", "тд", "гк", "пк", "чп", "зао", "завод", "торговый дом",
    "производственная компания", "группа компаний",
)


def _company_group(name: Any, city: Any = None) -> str:
    """Базовое имя компании для группировки филиалов.

    Филиал на сайте = отдельный аккаунт, а город/точка зашиты в название:
    «ТД "УралСибТрейд" Новокузнецк», «Глобус-Сталь (Жуковский)».
    Убираем: содержимое скобок, город записи (если он в хвосте названия),
    юрформы/префиксы, кавычки и лишние пробелы. Так филиалы одной компании
    получают ОДИНАКОВОЕ значение и группируются, оставаясь отдельными строками.

    Эвристика (не по ИНН) — возможны редкие ложные слияния/разделения; точную
    группировку по ИНН добавим на этапе обогащения.
    """
    s = _norm(name).strip()
    if not s:
        return ""

    # 1. Убрать скобочные пометки: «(Жуковский)», «(Кдр)».
    s = re.sub(r"\s*\([^)]*\)", " ", s)
    # 2. Убрать кавычки разных видов.
    s = re.sub(r"[\"'«»“”]", " ", s)
    # 3. Срезать город записи, если он в конце названия (или где-то в нём).
    c = _norm(city).strip()
    if c:
        s = re.sub(rf"\b{re.escape(c)}\b", " ", s, flags=re.IGNORECASE)
    # 4. Схлопнуть пробелы/пунктуацию по краям токенов.
    s = re.sub(r"\s+", " ", s).strip(" -–—.,")

    # 5. Убрать юрформы/префиксы (как отдельные слова, в любом месте).
    tokens = [t for t in re.split(r"\s+", s) if t]
    kept = [t for t in tokens if t.lower().strip(".") not in _LEGAL_FORMS]
    s = " ".join(kept) if kept else s

    s = re.sub(r"\s+", " ", s).strip(" -–—.,")
    return s or _norm(name).strip()


def accumulate(offers_path: str | Path, store_dir: str | Path, today: str | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    store = Path(store_dir)
    store.mkdir(parents=True, exist_ok=True)
    sup_path = store / "suppliers.json"
    hist_path = store / "offers_history.jsonl"

    raw = json.loads(Path(offers_path).read_text(encoding="utf-8"))
    offers = _flatten_offers(raw)

    # ── загрузить существующих поставщиков ──
    suppliers: dict[str, dict] = {}
    if sup_path.exists():
        for s in json.loads(sup_path.read_text(encoding="utf-8")):
            suppliers[_norm(s.get("supplier_id"))] = s

    # ── ключи истории за сегодня (дедуп повторного запуска в тот же день) ──
    seen_today: set[tuple] = set()
    if hist_path.exists():
        for line in hist_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("date") == today:
                seen_today.add((today, _norm(rec.get("zam_id")), _norm(rec.get("supplier_id"))))

    new_suppliers: list[dict] = []
    hist_lines: list[str] = []
    offers_added = 0
    today_counts: dict[str, int] = {}

    for o in offers:
        sid_raw = o.get("supplier_id")
        if sid_raw is None:
            continue
        sid = _norm(sid_raw)
        today_counts[sid] = today_counts.get(sid, 0) + 1

        s = suppliers.get(sid)
        if s is None:
            s = {
                "supplier_id": sid_raw,
                "name": o.get("supplier_name"),
                "company": _company_group(o.get("supplier_name"), o.get("city")),
                "url": o.get("supplier_url"),
                "city": o.get("city"),
                "region": o.get("region"),
                "phones": [],
                "emails": [],
                "first_seen": today,
                "last_seen": today,
                "days_seen": 0,
                "offer_count": 0,
            }
            suppliers[sid] = s
            new_suppliers.append(s)

        s["last_seen"] = today
        if o.get("supplier_name"):
            s["name"] = o["supplier_name"]
        if o.get("city"):
            s["city"] = o["city"]
        if o.get("region"):
            s["region"] = o["region"]
        # Пересчитать группу компании (имя/город могли обновиться; поле могло
        # отсутствовать в старых записях базы).
        s["company"] = _company_group(s.get("name"), s.get("city"))
        for ph in o.get("phones") or []:
            if ph and ph not in s["phones"]:
                s["phones"].append(ph)
        for em in o.get("emails") or []:
            if em and em not in s["emails"]:
                s["emails"].append(em)

        # история (дедуп по день+zam_id+supplier)
        key = (today, _norm(o.get("zam_id")), sid)
        if key not in seen_today:
            seen_today.add(key)
            rec = {
                "date": today,
                "supplier_id": sid_raw,
                "section": o.get("section"),
                "product_name": o.get("product_name"),
                "size": o.get("size"),
                "mark": o.get("mark"),
                "description": o.get("description"),
                "price": o.get("price"),
                "has_price": o.get("has_price"),
                "price_updated": o.get("price_updated"),
                "zam_id": o.get("zam_id"),
                "product_url": o.get("product_url"),
                "city": o.get("city"),
                "region": o.get("region"),
            }
            hist_lines.append(json.dumps(rec, ensure_ascii=False))
            offers_added += 1

    # days_seen: +1 за поставщика, увиденного сегодня (защита от двойного счёта в тот же день)
    for s in suppliers.values():
        if s.get("last_seen") == today and s.get("last_counted_date") != today:
            s["days_seen"] = s.get("days_seen", 0) + 1
            s["last_counted_date"] = today

    # offer_count = число офферов поставщика в свежем срезе
    for sid, cnt in today_counts.items():
        if sid in suppliers:
            suppliers[sid]["offer_count"] = cnt

    # ── запись ──
    sup_path.write_text(
        json.dumps(list(suppliers.values()), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if hist_lines:
        with hist_path.open("a", encoding="utf-8") as f:
            f.write("\n".join(hist_lines) + "\n")

    new_ids = {_norm(s.get("supplier_id")) for s in new_suppliers}
    _write_suppliers_xlsx(store / "suppliers.xlsx", suppliers.values(), new_ids)

    return {
        "total_suppliers": len(suppliers),
        "new_suppliers": len(new_suppliers),
        "offers_added": offers_added,
        "offers_in_run": len(offers),
        "date": today,
    }


def _write_suppliers_xlsx(path: Path, suppliers: Iterable[dict], new_ids: set[str]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    rows = sorted(suppliers, key=lambda s: (s.get("last_seen") or "", s.get("name") or ""), reverse=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "Поставщики"
    headers = ["Поставщик", "Компания", "Город", "Регион", "Телефоны", "E-mail",
               "Первый раз", "Последний раз", "Дней в базе", "Офферов", "Новый", "URL"]
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="1F4E78")
    for c, h in enumerate(headers, 1):
        cell = ws.cell(1, c, h)
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 22
    new_fill = PatternFill("solid", fgColor="E7F5E9")

    r = 2
    for s in rows:
        is_new = _norm(s.get("supplier_id")) in new_ids
        vals = [
            s.get("name"), s.get("company"), s.get("city"), s.get("region"),
            ", ".join(s.get("phones") or []),
            ", ".join(s.get("emails") or []),
            s.get("first_seen"), s.get("last_seen"),
            s.get("days_seen"), s.get("offer_count"),
            "да" if is_new else "",
            s.get("url"),
        ]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(r, c, v)
            cell.font = Font(name="Arial", size=10)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = border
            if is_new:
                cell.fill = new_fill
        r += 1

    widths = [26, 22, 16, 18, 22, 24, 12, 13, 11, 9, 7, 26]
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = "A2"
    if r > 2:
        ws.auto_filter.ref = f"A1:L{r - 1}"
    wb.save(path)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="poiskmetalla-accumulate",
        description="Накопление мастер-базы поставщиков из offers.json",
    )
    p.add_argument("--offers", default=Path("output/offers.json"), type=Path,
                   help="JSON результата прогона (offers.json)")
    p.add_argument("--store", default=Path("output/master"), type=Path,
                   help="Каталог мастер-базы")
    args = p.parse_args(argv)

    if not args.offers.exists():
        print(f"Не найден файл офферов: {args.offers}")
        return 2

    summary = accumulate(args.offers, args.store)
    print(
        f"[accumulate {summary['date']}] всего поставщиков: {summary['total_suppliers']}, "
        f"новых за прогон: {summary['new_suppliers']}, "
        f"офферов добавлено в историю: {summary['offers_added']} "
        f"(в срезе: {summary['offers_in_run']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
