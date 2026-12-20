#!/usr/bin/env python3
"""
Металлсервис (mc.ru) — краулер каталога через Playwright.

Зачем: XLS-файлы Металлсервиса частичные (чёрный полный, нержавейка/профиль почти
пустые — «по запросу»), а на сайте в каталоге всё расписано с актуальными ценами.
Краулер: переключает регион на Санкт-Петербург → собирает все листовые категории из
меню → рендерит каждую → снимает таблицу цен (Наименование/Размер/Марка/Длина/Цена).

Выход: baza/prices/7810561960/mc_catalog.csv (ИНН;Поставщик;Файл;rawName;Марка;Размер;Цена;Ед)
— формат совпадает с parse_prices, дальше идёт в общий импорт.

Гонять ЛОКАЛЬНО (твой IP), Playwright установлен.
Запуск (из папки enrich):
  py -3 mc_catalog.py --headful --limit 8   # обкатка: окно браузера, 8 категорий
  py -3 mc_catalog.py                        # полный обход (~293 стр, ~12-15 мин)
  py -3 mc_catalog.py --city "Санкт-Петербург"
"""
import re, csv, io, json, time, random, argparse
from pathlib import Path
from playwright.sync_api import sync_playwright
import voronka as V
import parse_prices as PP
from stateio import atomic_json_dump

INN = "7810561960"
SUPPLIER = "Металлсервис-Санкт-Петербург"
BAZA = V.BAZA_DIR
OUTDIR = BAZA / "prices" / INN
OUT_CSV = OUTDIR / "mc_catalog.csv"
BASE = "https://mc.ru"
# Регион зашит в URL: /region/speterburg/metalloprokat/<категория> → цены по СПб.
CITY_SLUG = "speterburg"
RBASE = f"{BASE}/region/{CITY_SLUG}"

PRICE_CELL = re.compile(r"^\s*\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?\s*$|^\s*\d{4,7}(?:[.,]\d{1,2})?\s*$")
# внутри блока цен фильтр по величине уже не нужен — колонка известна из шапки,
# а порог PP.to_price (≥1000) выбрасывал дешёвые метизы: болт 143 ₽/кг просто исчезал
NUM_CELL = re.compile(r"^\s*(\d{1,3}(?:[   ]\d{3})*|\d+)([.,]\d{1,2})?\s*$")


def cell_price(s):
    if not NUM_CELL.match(s or ""):
        return None
    try:
        v = float(re.sub(r"[\s ]", "", s).replace(",", "."))
    except ValueError:
        return None
    return v if 1 <= v <= 5_000_000 else None
HEADER_WORDS = re.compile(r"наименование|марка|размер|длина|цена|остаток|смц|регион", re.I)
# колонка региона/СМЦ: после неё идут цены, до неё — длина/размер (их за цену не считаем)
CITY_CELL = re.compile(r"петербург|москва|наличи|склад|отгруз", re.I)
# «Цена руб./ед.» — шапка блока цен; под ней подшапка порогов «от 1т. | от 5т. | от 10т.»
PRICE_HDR = re.compile(r"цена", re.I)
TIER_CELL = re.compile(r"^\s*от\s*[\d.,]*\s*([а-яё²0-9.]+)", re.I)
# те же пороги, но написанные внутри ячейки шапки: «Цена, руб от 0кг»
TIER_IN_HDR = re.compile(r"от\s*[\d.,]*\s*([а-яё²0-9.]+)", re.I)
ENTERPRISE_HDR = re.compile(r"предприяти|смц\s*/\s*терминал", re.I)
SPB_CELL = re.compile(r"петербург|спб", re.I)
UNIT_WORDS = {"т": "тонна", "тн": "тонна", "тонна": "тонна",
              "кг": "кг", "шт": "шт", "м": "метр", "мп": "метр", "пм": "метр",
              "м2": "м2", "м²": "м2", "лист": "лист", "рулон": "рулон",
              # Крепёж/такелаж: пороги «от 1тыс.шт» — и цена в блоке действительно
              # за ТЫСЯЧУ ШТУК. Проверено на карточке арт.1240283: сайт сам пишет
              # «Цена за кг: 461 ₽ · В упаковке: 20 шт · Цена за 1 шт: 0,49 ₽ ·
              # Цена за тыс.шт: 488 ₽», и в title «по цене от 166 руб за тыс.шт».
              # Сходится точно: 20 шт × 0,488 = 9,76 ₽ за упаковку (колонка рядом).
              # Ни «тонна», ни «шт», ни «упаковка» — только «тыс.шт».
              "тыс.шт": "тыс.шт", "тысшт": "тыс.шт", "тыс": "тыс.шт",
              # «упак», а не «уп.» — как в UNITS (build_prices_export.py):
              # два словаря нормализуют одно слово для одной и той же выгрузки
              # и обязаны совпадать.
              "уп": "упак", "упак": "упак", "упаковка": "упак"}
CYR = re.compile(r"[А-Яа-яЁё]")
# Реальная цена в HTML страницы (≥3 цифр + руб/₽, не «0 руб.»).
MC_PRICE_RE = re.compile(r"(?<![\d.,])(?!0(?:[.,]0+)?\s*(?:руб|₽))"
                         r"\d{3}[\d\s]{0,8}(?:[.,]\d+)?\s*(?:руб|₽)")


def leaf_name(slug):
    """Имя файла карточки: короткое, но без коллизий — хвост слага
    (марка/длина) защищён хэшем, иначе разные SKU пишутся в один файл."""
    import hashlib
    h = hashlib.md5(slug.encode("utf-8")).hexdigest()[:8]
    return f"mc_leaf_{slug[:60]}_{h}.html"


def leaf_urls(page):
    """Слаги категорий из меню → URL с региональным префиксом (СПб-цены)."""
    page.goto(RBASE + "/metalloprokat/sortovoy", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    hrefs = page.eval_on_selector_all("a[href*='/metalloprokat/']", "els=>els.map(a=>a.href)")
    slugs, seen = [], set()
    for h in hrefs:
        m = re.search(r"/metalloprokat/([a-z0-9_]+)(?:$|[?#])", h, re.I)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            slugs.append(m.group(1))
    return [f"{RBASE}/metalloprokat/{s}" for s in slugs]


def cat_unit(cat, price=0):
    """ЗАПАСНОЙ вариант: единица по категории, если в шапке таблицы её не нашли.

    Основной путь — table_meta(): mc.ru честно пишет пороги «от 1т. | от 5т. | от 10т.»
    (тонна) или «от 0кг | от 50кг | от 500кг» (килограмм) прямо в подшапке блока цен.
    Эвристика ниже — только для страниц без подшапки; она врёт (медь шла «за тонну»
    при цене 1528 ₽/кг), поэтому пусть срабатывает как можно реже."""
    s = cat.lower()
    cheap = bool(price) and price < 20000
    if not cheap:
        return "тонна"
    if re.search(r"profnastil|proflist|metallocherep|shtaket", s):
        return "м2"
    if re.search(r"bolt|gayk|gvozd|samorez|shurup|zaklep|flanec|flanc|otvod|perehod|"
                 r"troynik|zaglushk|krepezh|anker|dyubel|shpilk|shayb|khomut|skoba", s):
        return "шт"
    if re.search(r"elektrod", s):
        return "кг"
    # Дешёвая позиция из незнакомой категории: «тонна» здесь — заведомая ложь
    # (тонна проката стоит от 70 000 ₽). Лучше пусто, чем ошибка в 1000 раз.
    return ""


def child_slugs(page):
    """Слаги категорий, встреченные на текущей странице (для добора подразделов)."""
    hrefs = page.eval_on_selector_all("a[href*='/metalloprokat/']", "els=>els.map(a=>a.href)")
    out = []
    for h in hrefs:
        m = re.search(r"/metalloprokat/([a-z0-9_]+)(?:$|[?#])", h, re.I)
        if m:
            out.append(m.group(1))
    return out


def extract_tables(page):
    """Таблицы страницы целиком: [[ [текст, colspan], ... ] ...] по строкам.

    Раньше брали плоский список «table tr» по всем таблицам сразу — из-за этого
    терялась шапка (а вместе с ней единица измерения и границы блока цен) и
    приплывала мобильная таблица-дубль. Теперь каждая таблица разбирается со своей
    шапкой, а таблицы без шапки «Цена» просто пропускаются."""
    return page.eval_on_selector_all(
        "table",
        "ts=>ts.map(t=>[...t.querySelectorAll('tr')].map(tr=>"
        "[...tr.querySelectorAll('th,td')].map(c=>"
        "[c.innerText.replace(/\\s+/g,' ').trim(), c.colSpan||1])).filter(r=>r.length))")


def page_title_ru(page):
    """Русское название категории из H1 («Круг медный (пруток)») — им подписываем
    позиции, у которых в имени нет русских букв (были строки вида «AISI 201 -»)."""
    try:
        h1 = page.eval_on_selector("h1", "e=>e.innerText") or ""
    except Exception:
        return ""
    h1 = h1.split("\n")[0].strip()
    h1 = re.sub(r"\s+в\s+[А-ЯЁ][а-яё-]+(?:\s|$).*$", "", h1).strip()
    return h1 if CYR.search(h1) else ""


def table_meta(tbl):
    """Шапка таблицы → как её читать.

    У mc.ru две разные таблицы с ценами:

    «cat» — таблица категории («Круг медный»): Наименование | Размер | Марка |
    Длина | СМЦ | Остаток | Цена руб./ед.{3} | хвост, а пороги («от 1т. | от 5т.»)
    стоят ОТДЕЛЬНОЙ подстрокой. Блок цен тут отсчитываем СПРАВА: шапка недосчитывает
    колонку (у «Остаток» две подколонки, а colspan=1), слева границы не сходятся.

    «city» — таблица карточки товара: Предприятие | Цена | Цена, руб от 1т |
    Цена, руб от 5т | … Пороги написаны прямо в шапке, первая колонка — склад сети
    (Карачарово Москва, Предпортовая С.Петербург, Пермь…). Тут наоборот: считаем
    СЛЕВА по индексам колонок-порогов, потому что лишняя пустая ячейка у строк
    данных висит в конце и right-anchor уехал бы на колонку."""
    for i, row in enumerate(tbl[:3]):
        j = next((k for k, c in enumerate(row) if PRICE_HDR.search(c[0])), -1)
        if j < 0:
            continue
        # карточка товара: «Предприятие/СМЦ» слева и пороги прямо в шапке
        tiers = [k for k, c in enumerate(row)
                 if PRICE_HDR.search(c[0]) and TIER_IN_HDR.search(c[0])]
        if tiers and ENTERPRISE_HDR.search(row[0][0]):
            unit = ""
            for k in tiers:
                m = TIER_IN_HDR.search(row[k][0])
                unit = UNIT_WORDS.get(m.group(1).strip(". "), "") if m else ""
                if unit:
                    break
            return {"mode": "city", "start": i + 1, "cols": tiers,
                    "hdr_len": len(row), "unit": unit}
        n_price = row[j][1]
        n_after = sum(c[1] for c in row[j + 1:])
        unit, start = "", i + 1
        # подшапка порогов: «от 1т. | от 5т. | от 10т.» — из неё и берём единицу
        if start < len(tbl):
            sub = tbl[start]
            if sub and all(TIER_CELL.match(c[0]) for c in sub if c[0]):
                for c in sub:
                    m = TIER_CELL.match(c[0])
                    if m:
                        unit = UNIT_WORDS.get(m.group(1).strip(". "), "")
                        if unit:
                            break
                start += 1
        if not unit:                      # запасной путь: «Цена руб./т» прямо в шапке
            m = re.search(r"руб\.?\s*/\s*([а-яё²0-9.]+)", row[j][0], re.I)
            if m:
                unit = UNIT_WORDS.get(m.group(1).strip(". "), "")
        return {"mode": "cat", "start": start, "n_price": n_price,
                "n_after": n_after, "unit": unit}
    return None


def parse_city_table(tbl, meta, rows, cat, cat_ru, url):
    """Карточка товара: строки — склады сети. Берём только петербургские.

    Раньше в базу уезжали все склады подряд, и цены Перми/Челябинска попадали в
    карточку петербургского юрлица (ИНН 7810561960): «Пермь 70 990» лежало рядом с
    «Предпортовая 81 990». Название позиции берём из H1 — в первой колонке склад."""
    name = cat_ru
    if not name:
        return
    cols, hdr_len = meta["cols"], meta["hdr_len"]
    for row in tbl[meta["start"]:]:
        r = [c[0] for c in row]
        if not r or HEADER_WORDS.search(r[0]):
            continue
        if not SPB_CELL.search(r[0]):
            continue
        vals = []
        for off in (0, len(r) - hdr_len):      # строки данных бывают на ячейку длиннее
            vals = [cell_price(r[k + off]) for k in cols if 0 <= k + off < len(r)]
            if len(vals) == len(cols) and all(vals):
                break
            vals = []
        if not vals:
            continue
        n = len(rows)
        PP.emit_row(rows, INN, SUPPLIER, "mc_catalog", name, max(vals),
                    unit=meta["unit"] or cat_unit(cat, max(vals)))
        if len(rows) > n:
            rows[-1]["URL"] = url


def parse_table(tbl, rows, cat, cat_ru, url):
    """Одна таблица страницы → строки прайса.

    Главное отличие от прежней версии: цены берём ИЗ БЛОКА ЦЕН по шапке, а не
    «максимум чисел после колонки СМЦ». Старый способ ловил «Остаток» — у медного
    круга Ø12 в выгрузку уехало 4582 (остаток в кг), хотя цена 1528 ₽/кг."""
    meta = table_meta(tbl)
    if not meta:                  # мобильная таблица-дубль и прочее без шапки «Цена»
        return
    if meta["mode"] == "city":
        return parse_city_table(tbl, meta, rows, cat, cat_ru, url)
    start, n_price, n_after, unit = (meta["start"], meta["n_price"],
                                     meta["n_after"], meta["unit"])
    for row in tbl[start:]:
        r = [c[0] for c in row]
        if not r or HEADER_WORDS.search(" ".join(r[:3])):
            continue
        end = len(r) - n_after
        block = r[max(0, end - n_price):end]
        if len(block) < n_price:
            continue
        prices = [p for p in (cell_price(c) for c in block) if p]
        if not prices:            # весь блок «заказ» → цены нет, позицию не берём
            continue
        price = max(prices)       # первый порог («от 1т» / «от 0кг») — базовая розница
        name = r[0] if r else ""
        size = r[1] if len(r) > 1 else ""
        mark = r[2] if len(r) > 2 else ""
        # имя — как на сайте, без латинского слага категории («mednyj krug круг медный 12 тв»).
        # Русское название категории приклеиваем только если в имени нет кириллицы вовсе.
        raw = name if CYR.search(name) else " ".join(x for x in (cat_ru or cat, name) if x)
        n = len(rows)
        PP.emit_row(rows, INN, SUPPLIER, "mc_catalog", raw, price,
                    mark=mark if PP.MARK_RE.search(mark) else "", size=size,
                    unit=unit or cat_unit(cat, price))
        if len(rows) > n:
            rows[-1]["URL"] = url


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", default="Санкт-Петербург")
    ap.add_argument("--region", default="speterburg",
                    help="региональный слаг URL: /region/<slug>/… — цены и "
                         "остатки этого региона (speterburg, msk, perm …)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=0,
                    help="остановиться по бюджету времени; повторный запуск продолжит")
    ap.add_argument("--fresh", action="store_true",
                    help="начать с нуля (игнорировать checkpoint)")
    ap.add_argument("--urls", default="",   # обкатка на конкретных страницах
                    help="слаги через запятую: --urls mednyj_krug,katanka_6_razmer_6_marka_st3_dlina_motki")
    ap.add_argument("--urls-file", default="",
                    help="файл со слагами через запятую или с новой строки "
                         "(для догонов: командная строка cmd длиннее ~8k символов не живёт)")
    args = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    STATE = OUTDIR / "mc_state.json"
    ROWS_JSONL = OUTDIR / "mc_rows.jsonl"
    t_start = time.time()

    # мультирегион: не-СПб регионы получают свои state/rows/csv с суффиксом,
    # чтобы не перетирать питерский прогон; город склада пишется в строки
    global CITY_SLUG, RBASE, OUT_CSV
    CITY_SLUG = args.region
    RBASE = f"{BASE}/region/{CITY_SLUG}"
    sfx = "" if CITY_SLUG == "speterburg" else f"_{CITY_SLUG}"
    STATE = OUTDIR / f"mc_state{sfx}.json"
    ROWS_JSONL = OUTDIR / f"mc_rows{sfx}.jsonl"
    OUT_CSV = OUTDIR / f"mc_catalog{sfx}.csv"

    # карточки SKU (уже сохранённые с прошлых прогонов) во всех регионах
    # показывают одну и ту же общую таблицу складов — повторно не ходим
    known_leaves = set()
    for lf in OUTDIR.glob("mc_leaf_*.html"):
        m = re.match(r"mc_leaf_(.+)_?[0-9a-f]{8}\.html$", lf.name)
        if m:
            known_leaves.add(m.group(1)[:60])
    t_start = time.time()

    # Checkpoint: очередь/seen/счётчики в mc_state.json, строки — в mc_rows.jsonl
    # (дозапись после каждой страницы). Обрыв/таймаут ничего не теряет.
    resumable = not (args.urls or args.urls_file or args.limit or args.fresh)
    if resumable and STATE.exists():
        ck = json.load(open(STATE, encoding="utf-8"))
        queue, seen = ck["queue"], set(ck["seen"])
        i, empty = ck["i"], ck["empty"]
        print(f"продолжаю с checkpoint: сделано {i}, очередь {len(queue)}")
    else:
        queue, seen, i, empty = [], set(), 0, 0
        if args.fresh:
            ROWS_JSONL.unlink(missing_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        ctx = browser.new_context(user_agent=V.UA, locale="ru-RU",
                                  viewport={"width": 1400, "height": 950})
        page = ctx.new_page()
        print(f"регион в URL: /region/{CITY_SLUG}/ ({args.city})")
        # очередь слагов: стартуем с меню, по ходу добираем подкатегории со страниц
        if not queue and not seen:
            if args.urls:
                srcs = [x.strip() for x in args.urls.split(",") if x.strip()]
            elif args.urls_file:
                raw = io.open(args.urls_file, encoding="utf-8").read()
                srcs = [x.strip() for x in re.split(r"[,\n]+", raw) if x.strip()]
            else:
                srcs = leaf_urls(page)
            for u in srcs:
                s = u.rstrip("/").split("/")[-1]
                if s not in seen:
                    seen.add(s)
                    queue.append(s)
            print(f"Стартовых категорий: {len(queue)} (подкатегории добираются по ходу)\n")
        # Потолок — только защита от бесконечного зацикливания; каталог
        # растёт по ходу (сейчас ~3500 страниц), жёсткие 900 резали прогон.
        max_pages = args.limit or (len(queue) if (args.urls or args.urls_file) else 100000)
        if args.limit:
            queue = queue[:args.limit]
        fh_rows = io.open(ROWS_JSONL, "a", encoding="utf-8")
        retried = set()          # slug уже возвращали в очередь после сбоя
        dropped = []             # slug упал дважды — вернём в checkpoint на выходе
        while queue and i < max_pages:
            if args.max_seconds and time.time() - t_start > args.max_seconds:
                print("  … стоп по таймеру (checkpoint сохранён, запусти ещё раз)")
                break
            s = queue.pop(0)
            i += 1
            if s[:60] in known_leaves:
                # уже сохранённая SKU-карточка: таблица складов общая для всех
                # регионов (проверено спб↔мск), повторный заход не нужен
                if i % 25 == 0:
                    print(f"[{i}] ~ пропуск сохранённых карточек… (очередь {len(queue)})",
                          flush=True)
                continue
            u = f"{RBASE}/metalloprokat/{s}"
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(2800)
                tables = extract_tables(page)
                cat_ru = page_title_ru(page)
                kids = child_slugs(page)
            except Exception as e:
                print(f"[{i}] ! {s[:34]:36} {str(e)[:30]}")
                if s not in retried:
                    retried.add(s)
                    queue.append(s)   # упавшая страница возвращается в хвост,
                    print(f"      ↻ {s[:34]:36} повтор в конце очереди", flush=True)
                else:
                    dropped.append(s)
                continue
            rows = []
            for tbl in tables:
                parse_table(tbl, rows, s.replace("_", " "), cat_ru, u)
            for r in rows:
                r["ГородСклада"] = args.city
                fh_rows.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh_rows.flush()
            got = len(rows)
            # Карточка SKU (слаг вида …_razmer_…_marka_…): таблиц с шапкой
            # «Цена» нет, цена в блоке «Добавить в корзину». Такие страницы
            # сохраняем как HTML — их доберёт LLM-канал (llm_batch).
            if got == 0:
                html = page.content()
                if MC_PRICE_RE.search(html):
                    leaf = OUTDIR / leaf_name(s)
                    leaf.write_text(html, encoding="utf-8")
                    print(f"      карточка -> {leaf.name}", flush=True)
            empty += (got == 0)
            if not (args.limit or args.urls or args.urls_file):  # рекурсивный добор новых подкатегорий
                for k in kids:
                    if k not in seen:
                        seen.add(k)
                        queue.append(k)
            if resumable:
                atomic_json_dump({"queue": queue, "seen": sorted(seen), "i": i,
                                  "empty": empty}, STATE)
            print(f"[{i}] {s[:34]:36} +{got:<4} (очередь {len(queue)})", flush=True)
            time.sleep(random.uniform(0.7, 1.4))
        fh_rows.close()
        browser.close()

    # Страницы, упавшие дважды (обрыв связи, падение браузера): возвращаем
    # в checkpoint и уходим с rc=2 — иначе прогон с потерями отчитывается
    # «ок» (2026-12-05: DNS-обрыв, Челябинск/Самара дали rc=0 при 5% данных;
    # урок в kontrol_polnoty.md).
    if dropped:
        queue = dropped + queue
        if resumable:
            atomic_json_dump({"queue": queue, "seen": sorted(seen), "i": i,
                              "empty": empty}, STATE)
        print(f"\n{len(dropped)} категорий упали дважды — возвращены в очередь.")

    if queue and not (args.limit or args.urls or args.urls_file):
        print(f"\nНе закончено: в очереди ещё {len(queue)} категорий — запусти снова.")
        raise SystemExit(2)   # bat покажет «обрыв, перезапусти», а не «готово»

    # Финальная сборка CSV из накопленного JSONL.
    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена", "Ед", "URL"]
    rows = [json.loads(l) for l in io.open(ROWS_JSONL, encoding="utf-8") if l.strip()]
    for r in rows:
        r.setdefault("URL", "")
        r.setdefault("ГородСклада", args.city)
    # emit_row иногда добавляет колонки (Происхождение, Вес1м, Ед2, Цена2) —
    # не роняем финальную запись, а дописываем их в шапку после базовых
    extra = []
    for r in rows:
        for k in r:
            if k not in cols and k not in extra:
                extra.append(k)
    cols += extra
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nВсего позиций: {len(rows)}  (пустых категорий: {empty})")
    from collections import Counter as _C
    print("Единицы:", dict(_C(r["Ед"] for r in rows).most_common()))
    print("->", OUT_CSV)


if __name__ == "__main__":
    main()
