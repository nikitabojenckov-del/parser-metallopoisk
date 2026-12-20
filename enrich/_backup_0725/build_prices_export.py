#!/usr/bin/env python3
"""
Единая выгрузка прайсов для CRM: сливает все источники парсера в ОДИН файл-контракт
baza/prices_export.csv, который умеет читать импортёр CRM.

Источники (что есть, то и берём):
  baza/catalog_items.csv        — общий краулер сайтов (general_catalog.py)
  baza/prices_items.csv         — разбор скачанных pdf/xls/xlsx (parse_prices.py)
  baza/prices/<ИНН>/*.csv       — точечные краулеры (mc_catalog.py и т.п.)

Что делает: приводит колонки к общей схеме, добивает город склада (из строки → из
города поставщика → из мастер-базы по ИНН), нормализует единицы и цены, чистит мусор,
дедуплицирует по (ИНН, наименование, марка, размер, город) с приоритетом свежего сайта.

Контракт колонок описан в mltex/reference/parser/prices-csv-columns.md — при изменении
схемы правим ОБА файла.

Запуск (из папки enrich):
  py -3 build_prices_export.py
  py -3 build_prices_export.py --min-price 500      # жёстче отсечка мусора
"""
import re, csv, io, sys, argparse, datetime
from pathlib import Path
from collections import Counter

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"

OUT_CSV = BAZA / "prices_export.csv"
MASTER = BAZA / "postavshiki_master.csv"
COLS = ["ИНН", "Поставщик", "ГородСклада", "Наименование", "Марка", "Размер",
        "Цена", "Ед", "Валюта", "ВНаличии", "Источник", "URL", "Файл", "ДатаСбора"]

UNITS = {"т": "тонна", "тн": "тонна", "тонна": "тонна", "тонн": "тонна", "тонны": "тонна",
         "кг": "кг", "шт": "шт", "штука": "шт", "штук": "шт",
         "м": "метр", "метр": "метр", "метры": "метр", "пм": "метр", "мп": "метр",
         "м2": "м2", "м²": "м2", "кв.м": "м2", "лист": "лист", "рулон": "рулон"}
NOISE = re.compile(r"^\s*(итого|наименование|марка|цена|прайс|склад|раздел|поставк|отгруз|"
                   r"тел[:.]|адрес|контакт|www|http|₽|руб|корзин|фильтр|очистить)", re.I)


def norm_unit(u):
    u = re.sub(r"[.\s]", "", (u or "").strip().lower())
    return UNITS.get(u, "тонна" if not u else UNITS.get(u[:2], "тонна"))


def norm_price(s):
    s = str(s or "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    s = re.sub(r"[^\d.]", "", s)
    try:
        v = float(s)
    except ValueError:
        return None
    return v if 1 <= v <= 5_000_000 else None


def nrm(s):
    """Ключ сравнения: нижний регистр, ё→е, схлопнутые пробелы/пунктуация."""
    s = (s or "").lower().replace("ё", "е")
    return re.sub(r"[^\wа-я0-9]+", " ", s).strip()


# Ключи — в форме nrm() (нижний регистр, без пунктуации, ё→е).
CITY_ALIASES = {
    "Санкт-Петербург": ["спб", "с пб", "санкт петербург", "петербург", "питер", "ленинград"],
    "Москва": ["мск", "москва"],
    "Екатеринбург": ["екб", "екатеринбург"],
    "Новосибирск": ["нск", "новосибирск"],
    "Красноярск": ["крск", "красноярск"],
    "Нижний Новгород": ["нижний новгород", "н новгород"],
    "Ростов-на-Дону": ["ростов на дону", "ростов"],
    "Тюмень": ["тюмень"], "Краснодар": ["краснодар"], "Ижевск": ["ижевск"],
    "Самара": ["самара"], "Казань": ["казань"], "Челябинск": ["челябинск"],
    "Иркутск": ["иркутск"], "Пермь": ["пермь"], "Уфа": ["уфа"], "Омск": ["омск"],
    "Волгоград": ["волгоград"], "Воронеж": ["воронеж"], "Саратов": ["саратов"],
    "Тольятти": ["тольятти"], "Барнаул": ["барнаул"], "Кемерово": ["кемерово"],
    "Томск": ["томск"], "Тула": ["тула"], "Брянск": ["брянск"], "Калуга": ["калуга"],
    "Оренбург": ["оренбург"], "Хабаровск": ["хабаровск"], "Владивосток": ["владивосток"],
    "Ярославль": ["ярославль"], "Рязань": ["рязань"], "Липецк": ["липецк"],
    "Череповец": ["череповец"], "Магнитогорск": ["магнитогорск"],
}
CITY_MAP = {a: canon for canon, al in CITY_ALIASES.items() for a in al}


def cities_of(s):
    """Строка города → список канонических городов.

    В сыром виде туда попадает всякое: «СПБ», «ЕКБ, ТЮМЕНЬ», «ГОСТ 9940-81 СПБ»,
    «РОССИЯ». Разбираем по токенам, оставляем только узнаваемые города; несколько
    городов = несколько строк выгрузки (позиция реально лежит на разных складах)."""
    s = (s or "").strip()
    if not s:
        return []
    whole = CITY_MAP.get(nrm(s))
    if whole:
        return [whole]
    out = []
    for tok in re.split(r"[,;/|]|\s+", s):
        c = CITY_MAP.get(nrm(tok))
        if c and c not in out:
            out.append(c)
    return out


def master_map():
    """ИНН → (город, название) по действующим ПОСТАВЩИКАМ мастер-базы.

    Заодно это фильтр: позиции ИНН, который в мастере не значится поставщиком
    (перекуп, «не то» вроде сантехники), в CRM не поедут — их там просто нет."""
    out = {}
    if not MASTER.exists():
        print("⚠ мастер-база не найдена — выгружаю без фильтра по вердикту")
        return out
    for r in csv.DictReader(io.open(MASTER, encoding="utf-8-sig"), delimiter=";"):
        inn = (r.get("ИНН") or "").strip()
        if not inn or (r.get("Вердикт") or "").strip().lower() != "поставщик":
            continue
        c = (r.get("Город") or "").strip()
        if not c:
            m = re.search(r"ГОРОД\s+([А-ЯЁ][А-ЯЁ\- ]*?),", r.get("Адреса") or "")
            c = m.group(1).strip().title() if m else ""
        out[inn] = (c, (r.get("Название") or "").strip())
    return out


def read_csv(path):
    try:
        return list(csv.DictReader(io.open(path, encoding="utf-8-sig"), delimiter=";"))
    except Exception as e:
        print(f"  ! {path.name}: {str(e)[:60]}", file=sys.stderr)
        return []


def mtime(path):
    try:
        return datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except Exception:
        return ""


def sources():
    """(файл, приоритет, вид). Меньше приоритет — важнее при дедупе."""
    out = []
    if (BAZA / "catalog_items.csv").exists():
        out.append((BAZA / "catalog_items.csv", 0, "каталог"))
    pdir = BAZA / "prices"
    if pdir.exists():
        for f in sorted(pdir.glob("*/*.csv")):
            out.append((f, 1, "каталог"))
    if (BAZA / "prices_items.csv").exists():
        out.append((BAZA / "prices_items.csv", 2, "файл"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-price", type=float, default=1.0)
    args = ap.parse_args()

    master = master_map()
    best, stat, skipped = {}, Counter(), Counter()
    for path, prio, kind in sources():
        rows = read_csv(path)
        day = mtime(path)
        added = 0
        for r in rows:
            inn = (r.get("ИНН") or "").strip()
            name = (r.get("Наименование") or r.get("rawName") or "").strip()
            price = norm_price(r.get("Цена"))
            if not inn or len(name) < 3 or NOISE.match(name) or not price or price < args.min_price:
                continue
            if master and inn not in master:
                skipped[inn] += 1          # не поставщик по мастер-базе — в CRM не везём
                continue
            mcity, mname = master.get(inn, ("", ""))
            # имя поставщика — единое, как в мастер-базе (в источниках оно разное:
            # «Металлсервис-Санкт-Петербург» и «ООО "МЕТАЛЛСЕРВИС-САНКТ-ПЕТЕРБУРГ"»)
            sup = mname or (r.get("Поставщик") or "").strip()
            if not sup or sup.isdigit():
                sup = inn
            # позиция может лежать в нескольких городах («СПБ, ЕКБ, ТЮМЕНЬ») —
            # для CRM это отдельные строки: поиск идёт по конкретному городу
            clist = cities_of(r.get("ГородСклада") or r.get("ГородПоставщика")) \
                or cities_of(mcity) or [""]
            for city in clist:
                row = {
                    "ИНН": inn,
                    "Поставщик": sup,
                    "ГородСклада": city,
                    "Наименование": name[:200],
                    "Марка": (r.get("Марка") or "").strip()[:60],
                    "Размер": (r.get("Размер") or "").strip()[:60],
                    "Цена": f"{price:.2f}",
                    "Ед": norm_unit(r.get("Ед")),
                    "Валюта": "RUB",
                    "ВНаличии": "да" if kind == "каталог" else "",
                    "Источник": kind,
                    "URL": (r.get("URL") or "").strip()[:300],
                    "Файл": (r.get("Файл") or path.name).strip()[:120],
                    "ДатаСбора": day,
                }
                key = (inn, nrm(row["Наименование"]), nrm(row["Марка"]),
                       nrm(row["Размер"]), nrm(city))
                old = best.get(key)
                if old is None or prio < old[0]:
                    best[key] = (prio, row)
                    added += 1
        stat[path.name] = len(rows)
        print(f"{path.name[:40]:42} строк {len(rows):<7} уникальных +{added}")

    rows = [v[1] for v in best.values()]
    rows.sort(key=lambda r: (r["Поставщик"], r["Наименование"]))
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS, delimiter=";")
        w.writeheader()
        w.writerows(rows)

    print(f"\nИтого позиций: {len(rows)}  →  {OUT_CSV}")
    by_sup = Counter(r["Поставщик"] for r in rows)
    print("Поставщиков:", len(by_sup))
    for name, n in by_sup.most_common(12):
        print(f"  {name[:44]:46} {n}")
    no_city = sum(1 for r in rows if not r["ГородСклада"])
    if no_city:
        print(f"\n⚠ без города склада: {no_city} (импортёр возьмёт город поставщика из CRM)")
    if skipped:
        total = sum(skipped.values())
        print(f"\nОтсеяно строк (ИНН не «поставщик» в мастер-базе): {total}")
        for inn, n in skipped.most_common(10):
            print(f"  {inn:14} {n}")


if __name__ == "__main__":
    main()
