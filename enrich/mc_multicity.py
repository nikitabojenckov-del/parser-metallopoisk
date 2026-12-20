#!/usr/bin/env python3
"""Металлсервис — мультигородская выгрузка из СОХРАНЁННЫХ карточек (офлайн).

Карточка товара mc.ru содержит таблицу «Предприятие | Цена | от 1т | от 5т…»
со строками по ВСЕМ складам сети. Краулер (parse_city_table) брал только
петербургские строки. Здесь разбираем все склады, город — в «ГородСклада»,
ИНН — головной петербургский (подход Феррума: одна запись сети в мастере).

Сайт не дёргаем: читаем baza/prices/7810561960/mc_leaf_*.html (301 МБ).
Выход: baza/prices/7810561960/mc_cities.csv — подхватывается общей сборкой.

Запуск (из папки enrich):  py -3 mc_multicity.py
"""
import csv, io, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import mc_catalog as M
import parse_prices as PP
import voronka as V
from bs4 import BeautifulSoup

INN = "7810561960"
SUPPLIER = "Металлсервис"
OUT = M.OUTDIR / "mc_cities.csv"

# склад → город: спец-правила первыми (длинные строки), дальше — вхождение
# канонического имени города
WH_SPECIAL = [
    (r"софийская|предпортовая|петербург", "Санкт-Петербург"),
    (r"балашиха|коровино|подольск|электроугли|лобня|электросталь|москва", "Москва"),
    (r"батайск", "Ростов-на-Дону"),
    (r"нижний новгород", "Нижний Новгород"),
]
KNOWN_CITIES = ["Ростов-на-Дону", "Пермь", "Челябинск", "Новосибирск", "Екатеринбург", "Брянск",
                "Самара", "Краснодар", "Барнаул", "Хабаровск", "Курск",
                "Красноярск", "Ижевск", "Таганрог", "Кемерово", "Пенза",
                "Омск", "Чебоксары", "Уфа", "Ставрополь", "Балаково", "Белгород"]


def wh_city(wh):
    w = wh.lower()
    for pat, city in WH_SPECIAL:
        if re.search(pat, w):
            return city
    for c in KNOWN_CITIES:
        if c.lower() in w:
            return c
    return ""                      # неизвестный склад — строку пропускаем и считаем


def tables_of(html):
    soup = BeautifulSoup(html, "lxml")
    out = []
    for t in soup.find_all("table"):
        tbl = []
        for tr in t.find_all("tr"):
            row = []
            for c in tr.find_all(["td", "th"]):
                txt = re.sub(r"\s+", " ", c.get_text(" ", strip=True))
                try:
                    span = int(c.get("colspan") or 1)
                except ValueError:
                    span = 1
                row.append((txt, span))
            if row:
                tbl.append(row)
        if tbl:
            out.append(tbl)
    return out


def h1_of(html):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip()


def main():
    files = sorted(M.OUTDIR.glob("mc_leaf_*.html"))
    print(f"карточек: {len(files)}", flush=True)
    rows, unknown = [], {}
    for i, f in enumerate(files):
        if i % 300 == 0:
            print(f"  ...{i}/{len(files)} (строк {len(rows)})", flush=True)
        try:
            html = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if "Предприятие" not in html:
            continue
        name = h1_of(html)
        if not name:
            continue
        for tbl in tables_of(html):
            meta = M.table_meta(tbl)
            if not meta or meta.get("mode") != "city":
                continue
            cols, hdr_len = meta["cols"], meta["hdr_len"]
            for row in tbl[meta["start"]:]:
                r = [c[0] for c in row]
                if not r or M.HEADER_WORDS.search(r[0]):
                    continue
                wh = re.sub(r"\s+", " ", r[0]).strip()
                city = wh_city(wh)
                if not city:
                    unknown[wh] = unknown.get(wh, 0) + 1
                    continue
                vals = []
                for off in (0, len(r) - hdr_len):
                    vals = [M.cell_price(r[k + off])
                            for k in cols if 0 <= k + off < len(r)]
                    if len(vals) == len(cols) and all(vals):
                        break
                    vals = []
                if not vals:
                    continue
                n = len(rows)
                PP.emit_row(rows, INN, SUPPLIER, "mc_cities", name, max(vals),
                            unit=meta["unit"] or M.cat_unit("", max(vals)))
                if len(rows) > n:
                    rows[-1]["ГородСклада"] = city
                    rows[-1]["URL"] = f"https://mc.ru/.../{f.name}"

    cols = list(rows[0].keys()) if rows else []
    with io.open(OUT, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", restval="")
        w.writeheader()
        w.writerows(rows)
    import collections
    by_city = collections.Counter(r["ГородСклада"] for r in rows)
    print(f"\nпозиций: {len(rows)} | городов: {len(by_city)}")
    for c, n in by_city.most_common():
        print(f"  {n:6}  {c}")
    if unknown:
        print("неопознанные склады (строки пропущены):", unknown)
    print("->", OUT)


if __name__ == "__main__":
    main()
