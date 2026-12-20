#!/usr/bin/env python3
"""
Аудит полноты сбора цен — финальный шаг любого прогона.

Проверяет три класса потерь:
1. Сироты: файлы на диске (baza/prices/<ИНН>/), не учтённые в манифесте
   → прописывает их в prices_manifest.csv (тип «файл»/«каталог» по расширению).
2. Битые ссылки: файлы из манифеста, которых нет на диске.
3. Недобор: файлы, у которых в prices_items_llm_state.json обработано
   меньше фрагментов, чем есть (прерванный LLM-прогон).

Запуск (из папки enrich):
  py -3 audit_prices.py           # отчёт + авторегистрация сирот в манифесте
  py -3 audit_prices.py --dry     # только отчёт, манифест не трогать
"""
import argparse, csv, io, json, sys
from pathlib import Path
from stateio import atomic_json_dump

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
PRICES = BAZA / "prices"
MANIFEST = BAZA / "prices_manifest.csv"
STATE = BAZA / "prices_items_llm_state.json"

# Служебные файлы, которые не являются источниками позиций.
SKIP_NAMES = {"crawl_state.json", "mc_state.json", "mc_rows.jsonl"}
COLS = ["ИНН", "Поставщик", "Сайт", "Тип", "URL прайса", "Файлы", "Заметка"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    rows = list(csv.DictReader(io.open(MANIFEST, encoding="utf-8-sig"),
                               delimiter=";"))
    man = {r["ИНН"]: r for r in rows}

    state = json.load(open(STATE, encoding="utf-8")) if STATE.exists() else {}

    orphans, broken, partial = [], [], []

    # 1) сироты: на диске есть, в манифесте нет.
    # Не регистрируем:
    #  - *.csv из prices/<ИНН>/ — это структурированные выгрузки точечных
    #    краулеров (mc_catalog.py), их забирает build_prices_export.py;
    #  - catalog.html, если у ИНН уже есть страницы глубокого обхода cat_*.html
    #    (заглавная страница каталога тогда — дубль-заглушка без цен);
    #  - файлы ИНН, которых нет в манифесте вовсе (неизвестная компания).
    for d in sorted(PRICES.iterdir()):
        if not d.is_dir():
            continue
        inn = d.name
        if inn not in man:
            continue
        known = {f.strip().split("/")[-1]
                 for f in (man[inn]["Файлы"] or "").split("|") if f.strip()}
        has_crawl = any(n.startswith("cat_") for n in known)
        for f in sorted(d.iterdir()):
            if f.name in SKIP_NAMES or f.name in known:
                continue
            ext = f.suffix.lower()
            if ext not in (".pdf", ".xls", ".xlsx", ".html"):
                continue
            if f.name == "catalog.html" and has_crawl:
                continue
            orphans.append((inn, f.name))

    # 2) битые ссылки и 3) недобор
    from llm_batch import chunks_of
    # Число фрагментов файла — по кэшу (pdfplumber на больших PDF медленный);
    # ключ — путь+размер+mtime, инвалидация при любом изменении файла.
    cache_path = BAZA / "chunk_counts.json"
    cache = json.load(open(cache_path, encoding="utf-8")) \
        if cache_path.exists() else {}

    def total_chunks(p):
        st = p.stat()
        ck = f"{p}|{st.st_size}|{int(st.st_mtime)}"
        if ck not in cache:
            try:
                cache[ck] = len(chunks_of(p))
            except Exception:
                cache[ck] = -1
        return cache[ck]

    for r in rows:
        inn = r["ИНН"]
        for rel in [f.strip() for f in (r["Файлы"] or "").split("|") if f.strip()]:
            p = BAZA / rel
            if not p.exists():
                broken.append((inn, rel))
                continue
            done = len(state.get(f"{inn}/{p.name}", []))
            total = total_chunks(p)
            if total > 0 and done < total:
                partial.append((inn, p.name, done, total))
    atomic_json_dump(cache, cache_path)

    print("=== Аудит полноты сбора цен ===\n")
    print(f"1) Сироты (на диске, нет в манифесте): {len(orphans)}")
    for inn, fname in orphans:
        sup = (man.get(inn) or {}).get("Поставщик", "?")
        print(f"   {inn} {sup[:35]:35} → {fname}")
    print(f"\n2) Битые ссылки (в манифесте, нет на диске): {len(broken)}")
    for inn, rel in broken:
        print(f"   {inn} → {rel}")
    print(f"\n3) Недобор фрагментов (state < всего): {len(partial)}")
    for inn, name, d, t in partial:
        print(f"   {inn} / {name[:45]:45} {d}/{t}")

    if orphans and not args.dry:
        for inn, fname in orphans:
            rel = f"prices/{inn}/{fname}"
            if inn in man:
                cur = [f.strip() for f in man[inn]["Файлы"].split("|") if f.strip()]
                man[inn]["Файлы"] = " | ".join(cur + [rel])
            else:
                rows.append({"ИНН": inn, "Поставщик": "", "Сайт": "",
                             "Тип": "файл" if fname != "catalog.html" else "каталог",
                             "URL прайса": "", "Файлы": rel,
                             "Заметка": "зарегистрирован аудитом"})
        with io.open(MANIFEST, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=COLS, delimiter=";")
            w.writeheader()
            w.writerows(rows)
        print(f"\nМанифест обновлён: +{len(orphans)} файлов зарегистрировано.")
    elif orphans:
        print("\n(--dry: манифест не тронут)")


if __name__ == "__main__":
    main()
