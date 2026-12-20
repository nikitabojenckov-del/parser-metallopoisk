#!/usr/bin/env python3
"""
Выгрузка базы цен в веб-приложение price-base/.

Читает все источники позиций (prices_items, prices_items_llm, prices_export),
нормализует наименования эталонным ключом (normalize_nomen), подтягивает имена
и города поставщиков из мастер-базы и пишет компактный JSON:

  price-base/data.json  = {"keys": [[key, вид, размер, марка, гост], ...],
                           "rows": [[key_idx, поставщик_idx, цена, ед_idx,
                                     имя, источник, длина], ...],
                           "suppliers": [[имя, инн, город], ...],
                           "units": [...]}

Запуск (из папки enrich):  py -3 export_pricebase_web.py
"""
import csv, io, json, re
import sys
from pathlib import Path

csv.field_size_limit(sys.maxsize)  # в прайсах попадаются огромные поля

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "price-base" / "data.json"

from normalize_nomen import parse_name

UNITS = ["", "тонна", "метр", "шт", "кг", "м2", "лист", "упак"]


def supplier_names():
    """ИНН → (имя, город) из мастер-базы."""
    p = BAZA / "postavshiki_master.csv"
    out = {}
    if p.exists():
        for r in csv.DictReader(io.open(p, encoding="utf-8-sig"), delimiter=";"):
            inn = (r.get("ИНН") or "").strip()
            if inn:
                out[inn] = ((r.get("Название") or "").strip(),
                            (r.get("Город") or "").strip())
    return out


def main():
    names = supplier_names()
    sup_idx, sup_rows = {}, []
    key_idx, key_rows = {}, []
    unit_idx = {u: i for i, u in enumerate(UNITS)}
    rows = []

    def sup_id(inn, fallback):
        label = names.get(inn, (fallback or inn, ""))[0] or fallback or inn
        city = names.get(inn, ("", ""))[1]
        sig = inn or label
        if sig not in sup_idx:
            sup_idx[sig] = len(sup_rows)
            sup_rows.append([label, inn, city])
        return sup_idx[sig]

    total = skipped = clones = 0
    # Дедуп двухъярусный, чтобы не путать клонов с разными позициями/городами:
    # 1) export (выгрузка адаптеров, у строк есть «ГородСклада»): клон =
    #    (ключ, ИНН, ГОРОД, цена, ед) — одна позиция в разных городах/складах
    #    с одинаковой ценой клоном НЕ считается, обе строки живут.
    # 2) llm/items (города у строк нет): клон = совпадение (ключ, ИНН, цена, ед)
    #    с любой строкой export или между собой — это та же позиция, дошедшая
    #    по второму каналу (парсер файлов/LLM читали тот же прайс).
    # Разные цены по паре (ключ, поставщик) нигде не схлопываем: это города
    # сети или ценовые пороги, а не дубли. Марка входит в ключ parse_name и
    # канонизируется минимально (регистр/«Ст.3»), поэтому позиции, различающиеся
    # одним символом маркировки, остаются РАЗНЫМИ строками.
    seen_full = set()    # (ключ, инн, город, цена, ед) — для export
    seen_nocity = set()  # (ключ, инн, цена, ед) — export-сигнатуры + строки без города
    for fname, ncol in [("prices_export.csv", "Наименование"),
                        ("prices_items_llm.csv", "rawName"),
                        ("prices_items.csv", "rawName")]:
        p = BAZA / fname
        if not p.exists():
            continue
        src = fname.replace("prices_", "").replace(".csv", "")
        for r in csv.DictReader(io.open(p, encoding="utf-8-sig"), delimiter=";"):
            nm = re.sub(r"\s+", " ", (r.get(ncol) or "")).strip()
            try:
                price = float(r.get("Цена") or 0)
            except ValueError:
                continue
            if len(nm) < 3 or not price:
                continue
            total += 1
            pz = parse_name(nm,
                            size_hint=(r.get("Размер") or "").strip(),
                            mark_hint=(r.get("Марка") or "").strip())
            if not pz["ok"] or not pz["key"]:
                skipped += 1
                continue
            if pz["key"] not in key_idx:
                key_idx[pz["key"]] = len(key_rows)
                key_rows.append([pz["key"], pz["vid"], pz["size_key"],
                                 pz["mark"], pz["gost"]])
            inn = (r.get("ИНН") or "").strip()
            sup = (r.get("Поставщик") or "").strip()
            unit = (r.get("Ед") or "").strip()
            sig_id = inn or sup
            sig_nc = (pz["key"], sig_id, round(price, 2), unit)
            if src == "export":
                city = re.sub(r"\s+", " ", (r.get("ГородСклада") or "")).strip()
                sig_full = (pz["key"], sig_id, city, round(price, 2), unit)
                if sig_full in seen_full:
                    clones += 1
                    continue
                seen_full.add(sig_full)
                seen_nocity.add(sig_nc)
            else:
                if sig_nc in seen_nocity:
                    clones += 1
                    continue
                seen_nocity.add(sig_nc)
            rows.append([key_idx[pz["key"]], sup_id(inn, sup), round(price, 2),
                         unit_idx.get(unit, 0), nm[:90], src, pz["length"]])

    OUT.parent.mkdir(exist_ok=True)
    json.dump({"keys": key_rows, "suppliers": sup_rows, "units": UNITS,
               "rows": rows}, io.open(OUT, "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))
    print(f"позиций: {len(rows)} (клонов отсечено {clones}, "
          f"вне номенклатуры {skipped}) | "
          f"ключей: {len(key_rows)} | поставщиков: {len(sup_rows)}")
    print(f"→ {OUT} ({OUT.stat().st_size // 1024} КБ)")


if __name__ == "__main__":
    main()
