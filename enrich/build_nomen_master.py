#!/usr/bin/env python3
"""
Эталонная номенклатура из реальных данных: нормализуем все собранные позиции
(prices_items + prices_items_llm + prices_export) и собираем черновик
мастер-номенклатуры baza/nomenklatura_master.csv.

Ключ: Сортамент|Размер|Марка|ГОСТ (длина — атрибут, не ключ).
По каждому ключу: число поставщиков (ИНН), позиций, мин/медиана/макс цены
(только за тонну — смешивать единицы в одной вилке нельзя).

Запуск (из папки enrich):  py -3 build_nomen_master.py
"""
import csv, io, re, statistics
from collections import defaultdict
from pathlib import Path

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"

from normalize_nomen import parse_name


def rows_all():
    """(источник, ИНН, поставщик, rawName, цена, ед) из всех трёх выгрузок."""
    specs = [("prices_items.csv", "rawName"),
             ("prices_items_llm.csv", "rawName"),
             ("prices_export.csv", "Наименование")]
    for fname, ncol in specs:
        p = BAZA / fname
        if not p.exists():
            continue
        for r in csv.DictReader(io.open(p, encoding="utf-8-sig"), delimiter=";"):
            nm = (r.get(ncol) or "").strip()
            try:
                price = float(r.get("Цена") or 0)
            except ValueError:
                price = 0.0
            if nm and price:
                yield (fname, (r.get("ИНН") or "").strip(),
                       (r.get("Поставщик") or "").strip(), nm, price,
                       (r.get("Ед") or "").strip())


def main():
    keys = defaultdict(list)          # key -> [(цена, ед, инн, поставщик, raw)]
    shown = {}                        # key -> представитель (вид|размер|марка|гост)
    noise = []
    total = 0
    for src, inn, sup, nm, price, unit in rows_all():
        total += 1
        p = parse_name(nm)
        if not p["ok"]:
            noise.append(nm)
            continue
        if not p["key"] in shown:
            shown[p["key"]] = "|".join(x for x in (p["vid"], p["size"], p["mark"],
                                                   p["gost"]) if x)
        keys[p["key"]].append((price, unit, inn, sup, nm))

    ok_rows = sum(len(v) for v in keys.values())
    multi = {k: v for k, v in keys.items()
             if len({x[2] for x in v if x[2]}) >= 2}

    print(f"строк на входе: {total} | классифицировано: {ok_rows} "
          f"({100*ok_rows/total:.0f}%) | вне номенклатуры: {len(noise)}")
    print(f"уникальных ключей: {len(keys)} | из них у ≥2 поставщиков: {len(multi)}")

    out = BAZA / "nomenklatura_master.csv"
    cols = ["Ключ", "Вид", "Размер", "Марка", "ГОСТ", "Поставщиков", "Позиций",
            "Мин₽/т", "Медиана₽/т", "Макс₽/т", "Примеры имён"]
    with io.open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(cols)
        for key, items in sorted(keys.items(),
                                 key=lambda kv: -len({x[2] for x in kv[1]})):
            inns = {x[2] for x in items if x[2]}
            t_prices = sorted(x[0] for x in items if x[1] == "тонна")
            vid, size, mark, gost = (shown[key].split("|") + ["", "", "", ""])[:4]
            w.writerow([key, vid, size, mark, gost, len(inns), len(items),
                        f"{t_prices[0]:.0f}" if t_prices else "",
                        f"{statistics.median(t_prices):.0f}" if t_prices else "",
                        f"{t_prices[-1]:.0f}" if t_prices else "",
                        " /// ".join(dict.fromkeys(x[4] for x in items[:3]))[:200]])
    print(f"черновик мастер-номенклатуры: {out}")

    # наглядные кластеры: один товар — несколько поставщиков — вилка цен
    print("\n=== Примеры склейки (один товар у разных поставщиков) ===")
    shown_n = 0
    for key, items in sorted(multi.items(),
                             key=lambda kv: -len({x[2] for x in kv[1]})):
        t = [(x[0], x[3] or x[2]) for x in items if x[1] == "тонна"]
        if len({x[1] for x in t}) < 2:
            continue
        by_sup = {}
        for pr, sup in t:
            by_sup.setdefault(sup, []).append(pr)
        line = "  ".join(f"{s}: {min(ps):.0f}" for s, ps in sorted(by_sup.items()))
        print(f"[{shown[key]}]\n    {line}")
        shown_n += 1
        if shown_n >= 8:
            break

    print("\n=== Топ-10 «вне номенклатуры» (глазами: не теряем ли товар?) ===")
    from collections import Counter
    for nm, n in Counter(noise).most_common(10):
        print(f"  {n:4}  {nm[:80]}")


if __name__ == "__main__":
    main()
