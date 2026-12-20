#!/usr/bin/env python3
"""
А-групп (ag.market / agrupp.com) — адаптер прайсов.

На странице https://ag.market/price/ лежат zip-прайсы по городам сети.

ВАЖНО (выяснено 2026-11-20): подписи ссылок на странице СДВИНУТЫ относительно
содержимого zip — под лейблом «Санкт-Петербург» лежит файл Симферополя и т.п.
Поэтому лейблы игнорируем, а город определяем по СОДЕРЖИМОМУ xls:
строка «АДРЕС СКЛАДА:» (плюс алиасы складских городов: Артём = Владивосток,
Батайск = Ростов-на-Дону). На город может прийтись несколько файлов
(полный прайс + пустышка) — берём файл с максимумом позиций.

Внутри zip — один настоящий OLE2 .xls (лист TDSheet). Верстка: ДВА блока
рядом, левый со сдвигом 1, правый со сдвигом 18. В блоке:
  +0 Наименование | +1 Типоразмер | +5 НТД(ГОСТ) | +6 Доп.характеристика(марка)
  +7 Ценовая категория | +14 ЕИ ('т') | +15 Цена RUB (с НДС)
(у части файлов шапка смещена на колонку — адрес ищем сканированием ячеек.)
Строки-секции (заполнена только колонка +0) запоминаем: если имя позиции
само похоже на размер («35Б1», «d 10»), подставляем секцию впереди.

Цена одна (оптовая) — в «Цена», Ед=тонна. Город — в «ГородСклада».

Запуск (из папки enrich):
  py -3 ag_prices.py                      # все города -> baza/prices/9717093654/ag_price.csv
  py -3 ag_prices.py --city Санкт-Петербург   # один город
"""
import io, re, sys, time, zipfile

import requests
import xlrd

import voronka as V
import parse_prices as PP

INN = "9717093654"            # ООО "А ГРУПП СПБ" (действующее юрлицо сети)
SUPPLIER = "А-групп"
PAGE = "https://ag.market/price/"
OUTDIR = V.BAZA_DIR / "prices" / INN
OUT_CSV = OUTDIR / "ag_price.csv"
CACHE = OUTDIR / "ag_cache"   # скачанные zip (для перепроверок)

UA = {"User-Agent": V.UA, "Accept-Language": "ru"}

# канонические города сети (нормализованы: lower, ё->е) -> отображаемое имя
CITIES = {
    "москва": "Москва", "санкт-петербург": "Санкт-Петербург",
    "барнаул": "Барнаул", "брянск": "Брянск", "владивосток": "Владивосток",
    "екатеринбург": "Екатеринбург", "краснодар": "Краснодар",
    "красноярск": "Красноярск", "нижний новгород": "Нижний Новгород",
    "новокузнецк": "Новокузнецк", "новосибирск": "Новосибирск",
    "орел": "Орёл", "ростов-на-дону": "Ростов-на-Дону",
    "симферополь": "Симферополь", "смоленск": "Смоленск", "уфа": "Уфа",
    "хабаровск": "Хабаровск", "челябинск": "Челябинск",
    "южно-сахалинск": "Южно-Сахалинск", "якутск": "Якутск",
}
# складские города, которых нет в списке площадок
ALIASES = {"артем": "владивосток", "батайск": "ростов-на-дону",
           "подольск": "москва"}

# имя позиции, похожее на чистый размер: «35Б1», «d 10», «10,0 х 1500 х 6000»
SIZE_LIKE = re.compile(r"^(d\s*)?[\d]+([.,]\d+)?(\s*[xх*]\s*[\d.,]+)*"
                       r"(\s*(Б|Ш|К|Э)?\d+[А-Яа-я]?\d*)?$", re.IGNORECASE)


def find_links(html):
    """Уникальные URL zip на странице (лейблы не используем — сдвинуты)."""
    urls, seen = [], set()
    for m in re.finditer(r'href="(/upload/[^"]+\.zip[^"]*)"', html):
        u = "https://ag.market" + m.group(1)
        if u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def norm(s):
    return re.sub(r"\s+", " ", str(s).lower().replace("ё", "е")).strip()


def sniff_city(sh):
    """Город по строке АДРЕС СКЛАДА (скан первых строк, верстка плавает)."""
    addr = ""
    for i in range(min(8, sh.nrows)):
        row = [str(sh.cell_value(i, j)).strip() for j in range(sh.ncols)]
        for j, v in enumerate(row):
            if "АДРЕС" in v.upper() and "СКЛАД" in v.upper():
                nxt = [x for x in row[j + 1:] if len(x) > 10]
                if nxt:
                    addr = nxt[0]
                    break
        if addr:
            break
    if not addr:  # fallback: самая длинная строка шапки с «г.»
        for i in range(min(8, sh.nrows)):
            for j in range(sh.ncols):
                v = str(sh.cell_value(i, j)).strip()
                if len(v) > 25 and re.search(r"\bг\.", v):
                    addr = v
                    break
            if addr:
                break
    a = norm(addr)
    for alias, canon in ALIASES.items():
        if re.search(r"\b" + alias + r"\b", a):
            return CITIES[canon]
    for canon, disp in CITIES.items():
        if canon in a:
            return disp
    return None


def to_num(v):
    t = re.sub(r"[\s\u00a0]", "", str(v or "")).replace(",", ".")
    try:
        f = float(t)
    except ValueError:
        return None
    return f if f > 0 else None


def parse_xls(data, city):
    """Разбор одного xls (bytes) -> список строк позиций для города."""
    sh = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
    rows = []
    for base in (1, 18):
        section = ""
        for i in range(sh.nrows):
            def cell(j, i=i):
                return (str(sh.cell_value(i, j)).strip()
                        if j < sh.ncols else "")
            name = cell(base)
            size = cell(base + 1)
            ntd = cell(base + 5)
            dop = cell(base + 6)
            unit = cell(base + 14)
            price = to_num(cell(base + 15))
            # строка-секция: заполнено только имя
            if name and not any((size, ntd, dop, unit)) and not price:
                if name != "Наименование" and "Прайс-лист от" not in name:
                    section = name
                continue
            if not name or name == "Наименование" or not price:
                continue
            # имя-размер -> подставляем секцию
            if section and SIZE_LIKE.match(name):
                name = f"{section} {name}"
            raw = " ".join(p for p in (name, size, dop, ntd) if p)
            k = len(rows)
            PP.emit_row(rows, INN, SUPPLIER, "ag_price", raw, price,
                        size=size, unit="тонна")
            if len(rows) > k:
                rows[-1]["ГородСклада"] = city
    return rows


def load_zip(r):
    """bytes ответа -> (sheet, bytes xls)."""
    zf = zipfile.ZipFile(io.BytesIO(r))
    xls_name = next(x for x in zf.namelist() if x.lower().endswith(".xls"))
    data = zf.read(xls_name)
    return xlrd.open_workbook(file_contents=data).sheet_by_index(0), data


def main():
    only_city = None
    if "--city" in sys.argv:
        only_city = norm(sys.argv[sys.argv.index("--city") + 1])
    OUTDIR.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(exist_ok=True)

    # сайт перегенерирует zip каждые несколько минут (хэши в URL протухают
    # прямо во время обхода) — до 4 раундов, каждый раз со СВЕЖЕЙ страницей
    got = {}   # city -> (rows, zip_bytes) лучшего файла
    for rnd in range(1, 5):
        # ag.market нестабилен: connect timeout через раз (2026-12-05) —
        # до 5 попыток с паузой на открытие страницы прайсов
        html = ""
        for attempt in range(5):
            try:
                html = requests.get(PAGE, headers=UA, timeout=60,
                                    verify=False).text
                break
            except requests.RequestException as e:
                print(f"  ! страница прайсов: {str(e)[:60]} — попытка {attempt + 1}/5",
                      flush=True)
                time.sleep(10 + 10 * attempt)
        if not html:
            print("!! страница прайсов недоступна — стоп", flush=True)
            return
        urls = find_links(html)
        if rnd == 1:
            print("страница:", PAGE, f"| ссылок: {len(urls)}")
        progress = False
        for n, url in enumerate(urls, 1):
            try:
                r = requests.get(url, headers=UA, timeout=120, verify=False)
                r.raise_for_status()
                sh, data = load_zip(r.content)
            except Exception:
                continue          # протухший хэш — следующий раунд подхватит
            city = sniff_city(sh)
            if not city:
                continue
            if only_city and norm(city) != only_city:
                continue
            rows = parse_xls(data, city)
            if city not in got or len(rows) > len(got[city][0]):
                got[city] = (rows, r.content)
                (CACHE / f"ag_{city}.zip").write_bytes(r.content)
                progress = True
                print(f"  [раунд {rnd}] {city}: {len(rows)} позиций")
        if not urls or not progress:
            break

    # фолбэк: города, не скачанные сейчас, добираем из кэша прошлых запусков
    for p in sorted(CACHE.glob("ag_*.zip")):
        try:
            sh, data = load_zip(p.read_bytes())
            city = sniff_city(sh)
        except Exception:
            continue
        if not city or city in got:
            continue
        if only_city and norm(city) != only_city:
            continue
        rows = parse_xls(data, city)
        got[city] = (rows, p.read_bytes())
        print(f"  [кэш] {city}: {len(rows)} позиций")

    rows = [r for rows_, _ in got.values() for r in rows_]
    import csv
    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена",
            "Ед", "Цена2", "Ед2", "Вес1м", "Происхождение", "ГородСклада"]
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    cities = Counter(r["ГородСклада"] for r in rows)
    print(f"\nпозиций: {len(rows)} | городов: {len(cities)}")
    print("топ:", cities.most_common(8))
    print("->", OUT_CSV)


if __name__ == "__main__":
    main()
