#!/usr/bin/env python3
"""
Сверка пилота: LLM-разбор (prices_items_llm.csv) против эталонного
parse_prices.py (prices_items.csv) по тем же файлам.

Метрики по каждому файлу:
  - позиций у парсера / у LLM;
  - совпадения по (Марка,Размер,Цена,Ед) — полное;
  - совпадения по (Марка,Размер) с другой ценой — расхождения цен;
  - только у парсера / только у LLM (потери/находки).
Плюс дамп 15 строк LLM для глазной проверки.

Запуск (из папки enrich):
  py -3 llm_pilot_compare.py [--file pricelist.pdf]
"""
import argparse, csv, io, re, sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"


def load(name):
    p = BAZA / name
    if not p.exists():
        return []
    return list(csv.DictReader(io.open(p, encoding="utf-8-sig"), delimiter=";"))


def norm(t):
    t = (t or "").lower().replace(",", ".")
    return re.sub(r"\s+", "", t)


def key_ms(r):
    return (norm(r.get("Марка")), norm(r.get("Размер")))


def key_full(r):
    return (norm(r.get("Марка")), norm(r.get("Размер")),
            r.get("Цена") or "", norm(r.get("Ед")))


def price(r):
    try:
        return float(r.get("Цена") or 0)
    except ValueError:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="")
    args = ap.parse_args()

    ref = load("prices_items.csv")
    llm = load("prices_items_llm.csv")
    files = sorted({r["Файл"] for r in llm})
    if args.file:
        files = [f for f in files if f == args.file]
    if not files:
        sys.exit("prices_items_llm.csv пуст — сначала прогони llm_price_extract.py")

    for f in files:
        a = [r for r in ref if r.get("Файл") == f]
        b = [r for r in llm if r.get("Файл") == f]
        ca, cb = Counter(key_full(r) for r in a), Counter(key_full(r) for r in b)
        full = sum((ca & cb).values())
        ma = Counter(key_ms(r) for r in a if ca[key_full(r)] >= 0)
        mb = Counter(key_ms(r) for r in b)
        both = sum((ma & mb).values())
        only_a = [r for r in a if not mb.get(key_ms(r))]
        only_b = [r for r in b if not ma.get(key_ms(r))]
        diff_price = both - full

        pa = [price(r) for r in a if price(r)]
        pb = [price(r) for r in b if price(r)]
        print(f"\n=== {f} (ИНН {b[0]['ИНН'] if b else '?'}) ===")
        print(f"позиций: парсер {len(a)} | LLM {len(b)}")
        print(f"ключ (марка+размер) у обоих: {both} | из них цена совпала: {full} "
              f"| цена разошлась: {max(diff_price, 0)}")
        print(f"только у парсера: {len(only_a)} | только у LLM: {len(pb) and len(only_b)}")
        if pa and pb:
            import statistics
            print(f"медиана цены: парсер {statistics.median(pa):.0f} | "
                  f"LLM {statistics.median(pb):.0f}")
        if only_a[:5]:
            print("  потери LLM (примеры): " + " | ".join(
                (r.get('rawName') or '')[:38] for r in only_a[:5]))
        if only_b[:5]:
            print("  находки LLM (примеры): " + " | ".join(
                (r.get('rawName') or '')[:38] for r in only_b[:5]))

    print("\n--- 15 строк LLM для глазной проверки ---")
    for r in [r for r in llm if not args.file or r["Файл"] == args.file][:15]:
        print(f"  [{r['Файл'][:22]:22}] {r['rawName'][:46]:46} | {r['Марка'][:12]:12} | "
              f"{r['Размер'][:16]:16} | {r['Цена']:>10} {r['Ед']}")


if __name__ == "__main__":
    main()
