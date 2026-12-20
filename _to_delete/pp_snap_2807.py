#!/usr/bin/env python3
"""
Разбор скачанных прайсов (pdf/xls/xlsx) в позиции для CRM.

Универсальный извлекатель: берёт строки, где есть наименование + цена-число (≥1000 —
цена за тонну/штуку проката). Наименование = текст до цены; марка/размер/ед. вытягиваем
регэкспами из наименования. Тонкая настройка под конкретных поставщиков — поверх (пока
общий проход).

Читает baza/prices/<ИНН>/* по манифесту baza/prices_manifest.csv.
Выход: baza/prices_items.csv  (ИНН;Поставщик;Файл;rawName;Марка;Размер;Цена;Ед;Цена2;Ед2).
Цена2/Ед2 — та же позиция в другой единице (цена за метр рядом с ценой за тонну);
поле необязательное, пусто — обычный случай.

Запуск (где лежат файлы — локально или в облаке):
  py -3 parse_prices.py                 # все из манифеста
  py -3 parse_prices.py --inn 5402057207
"""
import re, csv, io, sys, argparse, statistics, datetime
from collections import Counter
from pathlib import Path

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
OUT_CSV = BAZA / "prices_items.csv"
PRICES = BAZA / "prices"
MANIFEST = BAZA / "prices_manifest.csv"

# цена: 73990 | 47 547,50 | 1 860,1 — число ≥4 цифр (с пробел-разделителями тысяч)
PRICE_RE = re.compile(r"(?<!\d)(\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?|\d{4,7}(?:[.,]\d{1,2})?)(?!\d)")
MARK_RE = re.compile(r"\b(А\d{1,3}С?|A1|A3|В500С|Ст\.?\s?[0-9]+[а-я]*|"
                     r"3сп|09Г2С|10ХСНД|17Г1С|40Х|30ХГСА|"
                     r"AISI\s?\d{3}|08Х18Н10Т?|12Х18Н10Т|35ГС|25Г2С|"
                     # цветной металл: алюминий, латунь, бронза
                     r"АД\d{1,2}[А-Я]?|АМг\d{1,2}[А-Я]?|АМц[А-Я]?|АК\d{1,2}|"
                     r"Д16[А-Я]?|В95[А-Я]?|Л63[А-Я]?|Л68|ЛС59-?1|"
                     r"Бр[А-Я]{1,4}\d+(?:-\d+)*[А-Я]?)\b", re.I)
GOST_TAIL = re.compile(r"(ГОСТ|ТУ|DIN|EN)\s*[\d.\-]*$", re.I)  # «…ГОСТ 3262» — не цена
YEARISH = re.compile(r"^(19|20)\d\d$")
# Размер ищем по очереди, а не одной регуляркой с «или»: поиск берёт самое
# левое совпадение, и у «Уголок140х40х3,0 дл.6,0м» в Размер попадала длина.
# Сечение важнее: по нему подбирают позицию, длина — уже уточнение.
# Начало сечения не требует границы слова — поставщик пишет «Уголок140х40».
SIZE_SECT = re.compile(r"(?<!\d)(?<![\d][.,])\d+[.,]?\d*(?:\s?[xх]\s?\d+[.,]?\d*){1,4}", re.I)
SIZE_MM = re.compile(r"\b[dD⌀Ø]?\s?\d+[.,]?\d*\s?мм\b", re.I)
SIZE_LEN = re.compile(r"\b\d+[.,]?\d*\s?м\b", re.I)
SIZE_RE = SIZE_SECT


def find_size(raw):
    for rx in (SIZE_SECT, SIZE_MM, SIZE_LEN):
        m = rx.search(raw)
        if m:
            return re.sub(r"\s+", " ", m.group(0)).strip()
    return ""
UNIT_RE = re.compile(r"\b(тонн\w*|т\b|шт\b|метр\w*|пог\.?\s?м|м\.?п\.?|кг\b|лист\b)", re.I)
NOISE = re.compile(r"^\s*(итого|наименование|марка|цена|прайс|склад|раздел|"
                   r"поставка|отгрузка|тел[:.]|адрес|контакт|www|http|₽|руб)", re.I)


def to_price(s):
    s = s.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        v = float(s)
        return v if 1000 <= v <= 5_000_000 else None
    except ValueError:
        return None


def guess_unit(text):
    m = UNIT_RE.search(text)
    if not m:
        return "тонна"
    u = m.group(1).lower()
    if u.startswith(("тонн", "т")):
        return "тонна"
    if u.startswith(("метр", "пог", "м.")) or u in ("м",):
        return "метр"
    if u.startswith("шт"):
        return "шт"
    if u.startswith("кг"):
        return "кг"
    if u.startswith("лист"):
        return "лист"
    return "тонна"


def emit(rows, inn, supplier, fname, raw, price, unit_hint="", strict=False,
         mark_hint="", price2=None, unit2=""):
    raw = re.sub(r"\s+", " ", raw).strip(" |;·-")
    if len(raw) < 3 or NOISE.match(raw):
        return
    # mark_hint — марка из своей колонки листа. Она надёжнее угадывания по
    # названию: в названии её может не быть вовсе.
    m = MARK_RE.search(raw)
    mark = mark_hint or (m.group(1) if m else "")
    size = find_size(raw)
    # strict: единицу берём только ту, что реально нашлась в шапке колонки.
    # Пустая единица честнее выдуманной «тонны» — на ней стоит карантин в выгрузке.
    unit = unit_hint if (unit_hint or strict) else guess_unit(raw)
    # Вторая цена без своей единицы бессмысленна: пара цена/единица либо есть
    # целиком, либо обе ячейки пустые — ни «0», ни «—».
    if price2 is None or not unit2:
        price2, unit2 = None, ""
    rows.append({"ИНН": inn, "Поставщик": supplier, "Файл": fname, "rawName": raw[:120],
                 "Марка": (mark or "").strip(), "Размер": (size or "").strip(),
                 "Цена": f"{price:.2f}", "Ед": unit,
                 "Цена2": f"{price2:.2f}" if price2 is not None else "",
                 "Ед2": unit2})


# ── разбор PDF по координатам слов ───────────────────────────────────────────
# Построчный разбор (page.extract_text) склеивал соседние колонки в одну строку:
# имя обрывалось на первом числе, единица бралась с потолка, а правая таблица
# двухколоночного прайса пропадала целиком. Здесь колонки восстанавливаются по
# координатам слов, поэтому видно, где кончается название и начинается цена.

LETTER = re.compile(r"[A-Za-zА-Яа-яЁё]")
# «660 руб/кг» — в xlsx цену пишут прямо в ячейке вместе с единицей. Без этого
# хвоста колонка перестаёт быть числовой, полоса не находится, товар теряется.
UNITTAIL = re.compile(r"\s*[/\\]\s*(?:кг|тн?|тонн\w*|м\s*2|м²|кв\.?\s*м|м\.?\s*кв|"
                      r"шт\.?|пог\.?\s*м|м\.?\s*п\.?|м|лист\w*)\.?$", re.I)
# Хвост «₽» / «руб.» прилипает к числу вплотную («47 547,50 ₽») — иначе вся
# ценовая колонка перестаёт быть числовой и полоса не находится вовсе.
NUMCELL = re.compile(r"^[(]?\s*(?:от|до|~)?\s*\d[\d\s  ]*(?:[.,]\d+)?\s*[)]?"
                     r"\s*(?:₽|руб\.?|р\.)?"
                     r"\s*(?:[/\\]\s*(?:кг|тн?|тонн\w*|м\s*2|м²|кв\.?\s*м|м\.?\s*кв|"
                     r"шт\.?|пог\.?\s*м|м\.?\s*п\.?|м|лист\w*)\.?)?$", re.I)
JUNKHDR = re.compile(r"(инн|огрн|кпп|тел[:.]|время\s+работы|www|http|@|факс|адрес|"
                     r"ул\.|прайс[- ]?лист|многоканальн|доб\.|\+7)", re.I)
# \b обязателен: в «Трубы» сидит «руб», и без границы слова каждый заголовок
# «Трубы стальные сварные» притворяется шапкой с ценой.
MONEY = re.compile(r"(\bруб|\bцен|\bстоимост|₽)", re.I)
# Проза в прайсе: «При покупке… цена увеличивается на 100 р/т». Это не раздел.
PROSE = re.compile(r"(при\s+покупк|увеличива|уменьша|скидк|надбавк|услови|оплат|"
                   r"доставк|самовывоз|ндс\s+включ|действител|уточня|отпускаетс|"
                   r"обращ|внимани|просьб|резерв|оферт|имеющ|согласов|менеджер|"
                   r"сервис|погрузк|бесплатн)", re.I)
WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{3,}")
# Три колонки цены по объёму заказа: «цена от 1300кг», «от 1000кг», «от 20 кг».
# Для расчёта КП нужна цена мелкого опта — с ней смета не уедет вниз.
TIER = re.compile(r"\b(от|до)\s*(\d+)\s*(кг|тн?|тонн\w*)\b", re.I)
RETAIL = re.compile(r"\bрозниц\w*", re.I)


def tier_qty(t):
    """Порог объёма в кг: «от 5 т» — это 5000 кг, а не 5, иначе оптовая
    колонка притворится самой мелкой. «до 500 кг» и «розница» — мелкий опт."""
    if RETAIL.search(t):
        return -1
    m = TIER.search(t)
    if not m:
        return None
    if m.group(1).lower() == "до":
        return 0
    n = int(m.group(2))
    return n * 1000 if m.group(3).lower().startswith("т") else n
# Колонка марки/сплава. Подпись стоит отдельной ячейкой, а значение внутри
# заполнено только в первой строке блока — дальше поставщик подразумевает
# «то же самое сверху». Поэтому марку протягиваем вниз.
MARKHDR = re.compile(r"^\s*(сплав|марк[аи](\s+стали)?|сталь|материал)\s*[:.,]?\s*$", re.I)
# «АМг6 алюм.» — марка это АМг6, слово «алюм.» лишнее.
MARKJUNK = re.compile(r"\b(алюм\w*|нерж\w*|медь|латун\w*|бронз\w*|сталь)\b\.?", re.I)

# Колонка «ед.» — единица прописана у каждой строки своим значением («м»,
# «тн», «шт»). Это надёжнее шапки: у Санесты в шапке стоит «цена, руб.» без
# единицы, а рядом отдельной колонкой — сама единица.
UNITHDR = re.compile(r"^\s*(ед\.?|ед[.\s]*изм\.?|единиц[аы]([\s.]*измерения)?)\s*[:.,]?\s*$", re.I)
# Единица, объявленная на весь лист: «Цена указана за 1 кг с НДС».
PAGEUNIT = re.compile(r"цен[аы][^.!?]{0,40}?за\s*1?\s*"
                      r"(кг|тонн\w*|тн\b|шт\w*|лист\w*|хлыст\w*|пог\.?\s*м|м\.?\s*п\b"
                      r"|м2|кв\.?\s*м|метр|м\b)", re.I)
# Единица, которой в файле нет ни в шапке, ни в строках, но она известна от
# поставщика. Ставится последней — только там, где разбор не нашёл ничего.
# Ключ — имя файла в baza/prices/<ИНН>/.
#
# nerzzelezaria.xls (Севзапметалл): шапка — просто «Оптовая цена, с НДС».
# Цена за штуку, а не за килограмм, и это видно по самому прайсу: лист
# 1,0х1250х500 стоит 2 800 руб., а лист 1,0х1250х2500 — 11 370 руб.
# (в 5 раз длиннее — в 4 раза дороже); труба 30х1,5 дл.2 м — 1 271 руб.,
# она же дл.6 м — 2 593 руб. При цене за килограмм оба варианта стоили бы
# одинаково. Подтверждено Никитой 27.07.2026.
FILEUNIT = {"nerzzelezaria.xls": "шт"}

# Файлы, где разрешено достанавливать единицу по порядку цен на листе
# (см. flush_page). Правило единицу выводит, а не читает, поэтому включается
# пофайлово и только после того, как файл просмотрен глазами.
#
# sanesta.xlsx: на листе 8734 три таблицы в ряд, у левой («Трубы
# тонкостенные», 6х1.0…25х2.0) подписи нет нигде. Её цены 117-815 руб.
# совпадают по порядку с соседней таблицей «Цена руб/м с НДС» (265-1224),
# а не с правой «Цена руб/тн с НДС» (199 000-299 000). Проверено вручную
# по всем 122 строкам, которые правило заполняет. Подтверждено Никитой
# 27.07.2026.
GUESSUNIT = {"sanesta.xlsx"}


def clean_mark(t):
    t = re.sub(r"\s+", " ", t or "").strip(" .,:;")
    if not (2 <= len(t) <= 24) or not re.search(r"[А-Яа-яA-Za-z]", t):
        return ""
    if PROSE.search(t) or MONEY.search(t) or HDRWORD.search(t):
        return ""
    # В колонке марки попадается ответ про цену («договорная») и прочие слова.
    # Настоящая марка почти всегда с цифрой: Ст3, 09Г2С, АД31Т, AISI 304.
    if not re.search(r"\d", t) and len(t) > 5:
        return ""
    return MARKJUNK.sub("", t).strip(" .,:;")[:24]


# Колонка-категория дублирует первое слово наименования: «Двутавр» +
# «Двутавр 18х13х18х1,5». Схлопываем только повтор целого слова из букв —
# «ВР 1 1/4"» это размер резьбы, а не повтор.
DUPWORD = re.compile(r"(?<!\S)([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9.-]{2,})(?:\s+\1)+(?!\S)", re.I)
# Подписи колонок. «Цена» сюда не нужна — она в MONEY.
HDRWORD = re.compile(r"\b(размер|толщин\w*|ширин\w*|длин[аы]|наименован\w*|артикул\w*|"
                     r"вес|ед\.?\s*изм|кол-во|количест\w*|диаметр|позиц\w*|стенк\w*|"
                     r"кг/м|р/м2?|шт,\s*руб|ячейк\w*)\b", re.I)
# Хвост подписи колонок, приклеившийся к заголовку раздела: «Трубы профильные
# ГОСТ 8645-82, толщина Цена за» — режем справа, слева остаётся товар.
SECTAIL = re.compile(r"(?:\b(?:толщин\w*|ширин\w*|длин[аы;]?|размер\w*|стенк\w*|диаметр\w*|"
                     r"артикул\w*|вес|цена|цены|за|ячейк\w*|мм|шт|м2|кг|руб\.?|т)\b[,.;:]?\s*)+$",
                     re.I)
# Единица в самом названии: «…в размер м2», «Отвод 90-2-530х9,0 Ст.20 ГОСТ 17375, шт»
NAMEUNIT = re.compile(r"[\s,;(]\s*(м2|м²|шт|кг|пог\.?\s*м|м[.,]?\s*п[.,]?|тонн\w*|т)\s*[).,]?\s*$", re.I)
# Колонки, которые нельзя тащить в название: вес соседней ячейкой приклеивался
# к товару («…СТО 00186217-477-2024 2,820») и ломал склейку дублей с PDF того же
# поставщика — один и тот же товар считался двумя разными позициями.
DROPHDR = re.compile(r"\b(вес|масс[аы]|остат\w*|наличи\w*|кол-?во|количест\w*)\b", re.I)
# Шапка листа xlsx: реквизиты фирмы стоят отдельной строкой во всю ширину и
# иначе становятся «разделом», приклеиваясь к каждому товару на листе.
GRIDJUNK = re.compile(r"(\bооо\b|\bзао\b|\bоао\b|\bпао\b|\bао\b|\bип\b|«|»|\"|"
                      r"прайс|скидк|отгрузк|доставк|наличн|телефон|отдел|союз|"
                      r"участник|клиент|\(\d{3,4}\)|факс|e-?mail)", re.I)
# «УГОЛОК НЕРЖАВЕЮЩИЙ > 0,50 т до 0,50 т» — справа приклеилась шапка двух
# ценовых колонок («партия больше/меньше полутонны»), товар слева.
SECNUM = re.compile(r"\s*[<>]\s*[\d.,]+\s*т?\s*(?:до\s*[\d.,]+\s*т?)?\s*$", re.I)
# «Цены на ТРУБУ электросварную профильную ASTM A554 от 13.09.2022» — в названии
# товара ни «цены на», ни дата прайса не нужны: это подпись самой таблицы.
SECLEAD = re.compile(r"^\s*цен[аы]?\s+на\s+", re.I)
SECDATE = re.compile(r"\s+от\s+\d{1,2}\.\d{1,2}\.\d{2,4}\s*$")


def sec_norm(t):
    """Приводит заголовок раздела к виду, годному для названия товара."""
    t = SECNUM.sub("", t)
    t = SECDATE.sub("", t)
    t = SECLEAD.sub("", t)
    return SECTAIL.sub("", t).strip(" ,;.:-")[:120]


def unit_from(text):
    t = text.lower()
    # «м.кв» пишут в обе стороны — ловим обе до правила метра, иначе «цена/м.кв»
    # отдаст «метр» и карта сетки уедет в погонные метры.
    if re.search(r"/\s*м\s*2|м²|кв\.?\s*м|м\.?\s*кв", t):
        return "м2"
    # «шт,руб.» проверяем раньше тонны: иначе «т,руб» внутри «шт,руб» выдаст тонну.
    # «цена,шт» и «цена за 1 лист» — та же штука, только подпись короче.
    # Лист и хлыст здесь единица счёта: лист 1,0х1200х3000 продают целиком.
    if re.search(r"/\s*шт|за\s*\d*\s*шт|шт\s*[,.]\s*руб|руб\.?\s*/?\s*шт"
                 r"|цен\w*\s*[,.]\s*шт\b|за\s*1?\s*(лист|хлыст)\b", t):
        return "шт"
    if re.search(r"/\s*тн?\b|за\s*т\b|\bт\s*,\s*руб|руб\.?\s*/\s*тн?\b|р/т\b|тонн", t):
        return "тонна"
    if re.search(r"/\s*м\b|/\s*метр|пог\.?\s*м|м\.?\s*п\.|\bм\s*,\s*руб", t):
        return "метр"
    if re.search(r"/\s*кг|за\s*кг|\bкг\s*,\s*руб|цен\w*\s*[,.]\s*кг\b", t):
        return "кг"
    return ""


def to_num(s):
    s = UNITTAIL.sub("", s)
    s = re.sub(r"[()₽]|от|до|~|руб\.?|р\.|\s| | ", "", s.lower()).replace(",", ".")
    if s.count(".") > 1:
        s = s.replace(".", "", s.count(".") - 1)
    try:
        return float(s)
    except ValueError:
        return None


def rows_of(page):
    ws = [w for w in page.extract_words(x_tolerance=1.5, y_tolerance=1) if w["text"].strip()]
    ws.sort(key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    rows, cur, c0 = [], [], None
    for w in ws:
        c = (w["top"] + w["bottom"]) / 2
        wh = max(4.0, w["bottom"] - w["top"])
        if cur and abs(c - c0) > wh * 0.6:
            rows.append(cur); cur = []
        if not cur:
            c0 = c
        cur.append(w)
    if cur:
        rows.append(cur)
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def cells_of(row, gap=6.0):
    out = []
    for w in row:
        if out and w["x0"] - out[-1]["x1"] <= gap:
            out[-1]["text"] += " " + w["text"]
            out[-1]["x1"] = max(out[-1]["x1"], w["x1"])
        else:
            out.append({"text": w["text"], "x0": w["x0"], "x1": w["x1"]})
    return out


def is_header_row(cs):
    """Шапка колонок: есть «цена/руб» или подписи колонок, вокруг буквы, не проза."""
    if any(len(c["text"]) > 60 for c in cs):       # сноска «…скидка 3000 руб/тн»
        return False
    # В шапке не бывает цен: если в строке есть большое число, это уже данные
    # (в прайсе Феррума подпись колонок и первая позиция стоят на одной высоте).
    for c in cs:
        if NUMCELL.match(c["text"]):
            v = to_num(c["text"])
            if v is not None and v >= 1000:
                return False
    # «660 руб/кг» в ячейке — это цена, а не подпись колонки: иначе каждая
    # строка прайса на алюминий объявляется шапкой и весь лист пропадает.
    money = any(MONEY.search(c["text"]) and not NUMCELL.match(c["text"]) for c in cs)
    # Подписи вроде «толщина, мм | ширина, мм | длина, мм» тоже шапка, хотя цены
    # в них нет: без этого они уезжают в название раздела и липнут к каждой строке.
    # Считаем слова, а не ячейки: подписи трёх колонок часто слипаются в одну.
    if not money and len(HDRWORD.findall(" ".join(c["text"] for c in cs))) < 2:
        return False
    letters = sum(1 for c in cs if LETTER.search(c["text"]))
    return letters / len(cs) >= 0.6


def numeric_bands(rows, page_w):
    """Колонки чисел. Только числа: у текста края гуляют и склеивают всю страницу."""
    iv = []
    for cs in rows:
        for c in cs:
            if NUMCELL.match(c["text"]) and (c["x1"] - c["x0"]) <= page_w * 0.25:
                iv.append((c["x0"], c["x1"]))
    iv.sort()
    bands = []
    for a, b in iv:
        if bands and a <= bands[-1][1]:
            bands[-1][1] = max(bands[-1][1], b)
        else:
            bands.append([a, b])
    return [b for b in bands if b[1] - b[0] > 1]


def band_at(bands, cell):
    mid = (cell["x0"] + cell["x1"]) / 2
    for i, (a, b) in enumerate(bands):
        if a - 1 <= mid <= b + 1:
            return i
    return None


def price_bands(bands, anchors, rows):
    """Полоса — ценовая, если её накрывает шапка «Цена…руб». Без шапки — по величине."""
    if anchors:
        out = []
        for a, b in bands:
            ok = any(b >= hx0 - 12 and a <= hx1 + 25 for hx0, hx1, _ in anchors)
            out.append(ok)
        if any(out):
            return out
    vals = [[] for _ in bands]
    for cs in rows:
        for c in cs:
            i = band_at(bands, c)
            if i is not None and NUMCELL.match(c["text"]):
                v = to_num(c["text"])
                if v is not None:
                    vals[i].append(v)
    return [len(v) >= 2 and statistics.median(v) >= 20 for v in vals]


def blocks_of(bands, is_price, page_w):
    """[имя…][цена…] и снова [имя…][цена…] — вторая таблица в том же ряду."""
    groups, cur = [], []
    for i, p in enumerate(bands):
        cur.append(i)
        if is_price[i] and (i + 1 == len(bands) or not is_price[i + 1]):
            groups.append(cur); cur = []
    if cur and groups:
        groups[-1] += cur
    elif cur:
        return []
    blocks = []
    for k, g in enumerate(groups):
        pb = [i for i in g if is_price[i]]
        left = 0.0 if k == 0 else (bands[groups[k - 1][-1]][1] + bands[g[0]][0]) / 2
        right = page_w if k + 1 == len(groups) else (bands[g[-1]][1] + bands[groups[k + 1][0]][0]) / 2
        blocks.append({"price": pb, "x0": left, "x1": right})
    return blocks


def apply_header(anchors, cs, page_w, drops=None):
    """Шапка колонок → якоря «здесь цена, единица такая»."""
    if drops is not None:
        for c in cs:
            if DROPHDR.search(c["text"]) and not MONEY.search(c["text"]):
                drops.append((c["x0"], c["x1"]))
    for c in cs:
        # Узкая подпись, а не пол-строки: широкая «шапка» цепляет соседние колонки
        # и на следующей странице объявляет ценой колонку диаметров.
        if not MONEY.search(c["text"]) or c["x1"] - c["x0"] > page_w * 0.15:
            continue
        u = unit_from(" ".join(x["text"] for x in cs
                               if x["x0"] > c["x0"] - 60 and x["x1"] < c["x1"] + 90))
        keep, drop = [], ""
        for a in anchors:
            if a[1] < c["x0"] - 12 or a[0] > c["x1"] + 25:
                keep.append(a)
            else:
                drop = drop or a[2]
        # Шапка часто разложена по строкам: «Цена» отдельно, «руб/т» отдельно.
        # Новая надпись над той же колонкой не должна стирать уже найденную
        # единицу — иначе «Цена» затрёт «руб/т» и мы снова без единицы.
        # Своя подпись важнее соседской: рядом с «Цена/метр погонный»
        # стоит «Хлыстов/тонна», и по соседям метр превратился бы в тонну.
        anchors = keep + [(c["x0"], c["x1"], unit_from(c["text"]) or u or drop)]
    return anchors


def prune_blocks(blocks, bands, rows):
    """Блок без своей колонки названий — не вторая таблица, а лишняя числовая
    колонка той же таблицы («Хлыстов/тонна» между ценой за тонну и ценой за метр).
    Приклеиваем его к соседу слева, иначе его сосед-число станет названием."""
    if len(blocks) < 2:
        return blocks
    stat = [[0, 0] for _ in blocks]
    for cs in rows:
        if is_header_row(cs):
            continue
        for k, b in enumerate(blocks):
            pbx0 = min(bands[i][0] for i in b["price"])
            inb = [c for c in cs if b["x0"] <= (c["x0"] + c["x1"]) / 2 <= b["x1"]]
            if not any(band_at(bands, c) in b["price"] and NUMCELL.match(c["text"])
                       for c in inb):
                continue
            stat[k][1] += 1
            if any(LETTER.search(c["text"]) and c["x1"] <= pbx0 + 1 for c in inb):
                stat[k][0] += 1
    named = [bool(s[1]) and s[0] / s[1] >= 0.3 for s in stat]
    # Ни в одном блоке нет буквенной колонки названий — это не «лишняя числовая
    # колонка», а несколько одинаковых таблиц в ряд (Феррум: имя товара живёт
    # только в заголовке раздела, в строках одни размеры). Не склеиваем.
    if not any(named):
        return blocks
    nb = [sum(1 for a, b_ in bands if blocks[k]["x0"] <= (a + b_) / 2 <= blocks[k]["x1"])
          for k in range(len(blocks))]
    ref = max(nb[k] for k in range(len(blocks)) if named[k])
    out = []
    for k, b in enumerate(blocks):
        # Буквенный вердикт запоминаем до правила «столько же колонок»: блок без
        # своей колонки названий — единственный, откуда можно взять вторую цену
        # той же позиции, и правило ниже этот признак затирает.
        lit = named[k]
        # Колонок столько же, сколько у нормальной таблицы, — это её копия рядом,
        # а не приблудная колонка чисел.
        if nb[k] >= ref:
            named[k] = True
        if not named[k] and out:
            out[-1]["x1"] = b["x1"]
            out[-1]["price"] = out[-1]["price"] + b["price"]
            out[-1]["sat"] += b["price"]
        else:
            out.append(dict(b, named=lit, sat=[]))
    return out


def sec_slot(secs, x):
    """Раздел живёт по своей координате, а не по номеру блока: разметка блоков
    пересчитывается посреди страницы (шапка её перерисовывает), и заголовок,
    пойманный до шапки, иначе теряется вместе со старой нумерацией."""
    for s in secs:
        if abs(s["x"] - x) <= 40:
            return s
    s = {"x": x, "lines": [], "text": "", "fresh": False, "seq": 0}
    secs.append(s)
    return s


def block_sec(secs, b):
    ins = [s for s in secs if b["x0"] <= s["x"] <= b["x1"] and s["text"]]
    return max(ins, key=lambda s: s["seq"]) if ins else None


def parse_grid(pages, on_row, guess=False):
    """Общий разбор таблицы по координатам ячеек — и PDF, и лист xlsx.
    page = {no, width, rows: [[ячейка…]…], bands?, grid?}.
    on_row(name, price, unit, ctx) — на каждую распознанную позицию.
    guess — разрешить достановку единицы по порядку цен, см. flush_page."""
    anchors, secs, seq = [], [], 0
    wide = {"lines": [], "text": "", "fresh": False, "seq": 0, "row": -9}
    for page in pages:
        rows, page_w, pno = page["rows"], page["width"], page["no"]
        grid = page.get("grid", False)
        if not rows:
            continue
        # Геометрия колонок — по всей странице сразу, так больше выборка.
        # У листа xlsx колонки известны точно, гадать по числам не нужно.
        bands = page.get("bands") or numeric_bands(rows, page_w)
        if not bands:
            continue
        drops = list(page.get("drops") or ()) if grid else None
        tiers, mcols, marks = [], [], {}
        ucols, punit = [], ""
        blocks, own_hdr = None, False
        pageout = []

        def which(x):
            for k, b in enumerate(blocks):
                if b["x0"] <= x <= b["x1"]:
                    return k
            return None

        def sat_cells(k, pcells, pick):
            """Ценовые ячейки блока-спутника — того, у кого нет своей колонки
            названий. Только оттуда можно взять вторую цену той же позиции:
            там, где у соседней таблицы названия свои (три таблицы в ряд у
            Санесты), в одной визуальной строке лежат цены разных товаров.

            Спутник либо уже приклеен к блоку k (prune_blocks склеивает
            «Хлыстов/тонна») — тогда его ячейки лежат в pcells, — либо стоит
            отдельным блоком правее, до первого блока со своими названиями."""
            sat = blocks[k].get("sat") or []
            out = [c for c in pcells if c is not pick and band_at(bands, c) in sat]
            for k2 in range(k + 1, len(blocks)):
                if blocks[k2].get("named", True):
                    break
                out += [c for c in per.get(k2, ())
                        if band_at(bands, c) in blocks[k2]["price"]
                        and NUMCELL.match(c["text"]) and to_num(c["text"]) is not None]
            return sorted(out, key=lambda c: c["x0"])

        for rno, cs in enumerate(rows):
            if is_header_row(cs):
                # Шапка перерисовывает разметку с этой строки и ниже. Считать её
                # заранее на всю страницу нельзя: на стр. 49 «Цена…руб/метр» стоит
                # внизу и относится к следующей таблице, а не к квадрату над ней.
                # Есть своя шапка — старые якоря с прошлых страниц выбрасываем:
                # там была другая таблица, и её «цена» объявляла ценой колонку
                # толщин. Переносим якоря только на страницы совсем без шапки.
                anchors = apply_header([] if not own_hdr else anchors, cs, page_w, drops)
                if grid:
                    t2 = [(c["x0"], c["x1"], q)
                          for c in cs for q in [tier_qty(c["text"])] if q is not None]
                    if t2 or any(MONEY.search(c["text"]) for c in cs):
                        tiers = t2
                    # Шапка повторяется перед каждым разделом, но подпись
                    # «сплав» стоит только в самой первой. Пустая шапка не
                    # должна отменять колонку марки, иначе она видна лишь
                    # до первого раздела.
                    mc2 = [(c["x0"], c["x1"]) for c in cs if MARKHDR.match(c["text"])]
                    if mc2:
                        mcols, marks = mc2, {}
                    uc2 = [(c["x0"], c["x1"]) for c in cs if UNITHDR.match(c["text"])]
                    if uc2:
                        ucols = uc2
                # Строка-шапка из одной ячейки, отцентрованная по листу, —
                # это ещё и заголовок раздела: «Цены на ТРУБУ электросварную
                # AISI 304 EN 10217-7» на стр. 55 у Волхонки. is_header_row
                # забирает её себе, потому что в ней есть слово «цены», и без
                # этого раздел со стр. 52 тянулся на следующие две страницы.
                if len(cs) == 1:
                    t = re.sub(r"\s+", " ", cs[0]["text"]).strip()
                    mid = (cs[0]["x0"] + cs[0]["x1"]) / 2
                    if (page_w and abs(mid - page_w / 2) <= 8
                            and WORD.search(t) and 4 <= len(t) <= 110
                            and len(t.split()) <= 12 and not JUNKHDR.search(t)
                            and not PROSE.search(t)):
                        sh = sec_slot(secs, cs[0]["x0"])
                        sh["lines"], sh["fresh"] = [t], False
                        sh["text"] = sec_norm(t)
                        seq += 1
                        sh["seq"] = seq
                blocks, own_hdr = None, True
                continue
            # Подпись, переписанная посреди листа. Когда таблицы стоят в ряд,
            # одна строка бывает шапкой для левой и данными для правой: у
            # Санесты на листе 8734 средняя таблица со строки 56 переходит на
            # «Цена руб/тн с НДС», но в этой же строке лежит цена 228000 из
            # правой таблицы, и вся строка отбраковывается как данные. Из-за
            # этого тонны ниже переключения оставались «метром» — 220 000 руб.
            # за метр трубы. Берём из такой строки только ячейки, где единица
            # написана словами; свою колонку они переобъявляют, чужие не трогают.
            if grid and own_hdr:
                cap = [c for c in cs
                       if MONEY.search(c["text"]) and not NUMCELL.match(c["text"])
                       and unit_from(c["text"])
                       and c["x1"] - c["x0"] <= page_w * 0.15]
                if cap:
                    anchors = apply_header(anchors, cap, page_w)
            # Единица, объявленная на весь лист: «Цена указана за 1 кг с НДС».
            # Ищем до шапки и до разбора заголовков — эта строка лежит среди
            # реквизитов и иначе была бы принята за название раздела.
            if grid and not own_hdr and not punit:
                for c in cs:
                    m = PAGEUNIT.search(c["text"])
                    if m:
                        punit = unit_from("за " + m.group(1).replace(",", ".")) \
                            or unit_from("/" + m.group(1).replace(",", "."))
                        break
            # Заголовок во всю ширину листа («ТРУБЫ БЕСШОВНЫЕ холоднодеформированные»
            # над тремя таблицами в ряд). В xlsx он лежит в одной объединённой
            # ячейке и относится ко всем блокам сразу, а не к своей колонке.
            if grid and len(cs) == 1 and WORD.search(cs[0]["text"]):
                t = re.sub(r"\s+", " ", cs[0]["text"]).strip()
                if (4 <= len(t) <= 110 and len(t.split()) <= 12
                        and not JUNKHDR.search(t) and not GRIDJUNK.search(t)
                        and not PROSE.search(t)):
                    # Заголовок бывает в две строки подряд («ТРУБЫ БЕСШОВНЫЕ…» /
                    # «по ГОСТ 8734-75 из Ст 20»). Строка через промежуток —
                    # это уже другой заголовок, а не продолжение: иначе шапка
                    # листа с реквизитами навсегда занимает оба места.
                    if wide["fresh"] or rno != wide["row"] + 1:
                        wide["lines"], wide["fresh"] = [], False
                    if t not in wide["lines"]:
                        wide["lines"] = (wide["lines"] + [t])[:2]
                    wide["row"] = rno
                    wide["text"] = sec_norm(" ".join(wide["lines"]))
                    seq += 1
                    wide["seq"] = seq
                continue
            # До шапки на листе цен нет — есть реквизиты и пояснения. Разбирать
            # их «по медиане чисел» значит выдумать товар из номера телефона.
            if grid and not own_hdr:
                continue
            if blocks is None:
                isp = price_bands(bands, anchors, rows)
                blocks = prune_blocks(blocks_of(bands, isp, page_w), bands, rows)
            if not blocks:
                continue
            for a0, a1 in mcols:
                for c in cs:
                    if c["x1"] > a0 and c["x0"] < a1:
                        v = clean_mark(c["text"])
                        if v:
                            marks[(a0, a1)] = v
            per = {}
            for c in cs:
                k = which((c["x0"] + c["x1"]) / 2)
                if k is not None:
                    per.setdefault(k, []).append(c)
            for k, lst in per.items():
                pb = blocks[k]["price"]
                pbx0 = min(bands[i][0] for i in pb) if pb else blocks[k]["x1"]
                pcells = [c for c in lst
                          if band_at(bands, c) in pb and NUMCELL.match(c["text"])
                          and to_num(c["text"]) is not None]
                if not pcells:
                    # Заголовок раздела. Он бывает в две-три строки («Трубы стальные
                    # сварные» / «водогазопроводные ГОСТ 3262-75») — копим, пока не
                    # пойдут позиции, и сбрасываем, когда начнётся следующий раздел.
                    # …и он начинается у левого края блока. Подпись «Включает НДС»
                    # висит над колонкой цены — это часть шапки, а не раздел.
                    t = re.sub(r"\s+", " ", " ".join(c["text"] for c in lst)).strip()
                    x0min = min(c["x0"] for c in lst)
                    # Строка из одной-единственной ячейки — кандидат в заголовок
                    # раздела: у него нет соседей по строке. Такой заголовок
                    # либо прижат к левому краю таблицы, либо отцентрован по
                    # листу («СОРТ НЕРЖАВЕЮЩИЙ», «Доска», «Гибкие связи»).
                    # Подпись колонки («Включает НДС» над ценой, «под сварку»
                    # над своим столбцом) не делает ни того, ни другого.
                    solo = len(cs) == 1
                    frac = 0.5 if solo else 0.35
                    left = x0min <= blocks[k]["x0"] + frac * (pbx0 - blocks[k]["x0"])
                    mid = (x0min + max(c["x1"] for c in lst)) / 2
                    center = solo and page_w and abs(mid - page_w / 2) <= 8
                    if not left and not center:
                        continue
                    # В ценовой колонке вместо числа стоит слово («договорная»,
                    # «под заказ»), а слева заполнены другие колонки — это
                    # строка товара без цены, а не заголовок раздела. Смотрим
                    # на левый край ячейки, а не на середину: объединённый
                    # заголовок растянут на всю таблицу и серединой попадает
                    # как раз в цену. Одинокая ячейка в ценовой колонке —
                    # наоборот, заголовок: «Трубы по ASTM» у Санесты стоит
                    # именно там.
                    if grid and len(lst) > 1 and any(
                            band_at(bands, {"x0": c["x0"], "x1": c["x0"]}) in pb
                            for c in lst):
                        continue
                    words = t.split()
                    # Одинокая строка-заголовок бывает длиннее обычной подписи:
                    # «Труба бесшовная холоднодеформированная ст. 08Х18Н10Т /
                    # 12Х18Н10Т, ГОСТ 9941-81» — 11 слов.
                    lim, wlim = (110, 12) if solo else (90, 8)
                    if (WORD.search(t) and 4 <= len(t) <= lim
                            and len(words) <= wlim and not JUNKHDR.search(t)
                            and not PROSE.search(t)
                            and not (t.endswith(".") and len(words) >= 4)):
                        s = sec_slot(secs, min(c["x0"] for c in lst))
                        if s["fresh"]:
                            s["lines"], s["fresh"] = [], False
                        # Не больше двух строк: заголовок раздела бывает в две
                        # («Трубы стальные сварные» / «водогазопроводные ГОСТ…»),
                        # дальше начинается уже содержимое соседней таблицы.
                        if t not in s["lines"]:      # шапка продублирована в две строки
                            s["lines"] = (s["lines"] + [t])[:2]
                        s["text"] = sec_norm(" ".join(s["lines"]))
                        seq += 1
                        s["seq"] = seq
                    continue
                for s in secs:
                    if blocks[k]["x0"] <= s["x"] <= blocks[k]["x1"]:
                        s["fresh"] = True
                wide["fresh"] = True
                pcells.sort(key=lambda c: c["x0"])
                pick = pcells[0]
                # Из нескольких ценовых колонок берём ту, у которой порог объёма
                # самый низкий: розница. Оптовая занижает расчёт коммерческого.
                if grid and tiers and len(pcells) > 1:
                    qs = []
                    for c in pcells:
                        m = [n for a0, a1, n in tiers
                             if a1 > c["x0"] and a0 < c["x1"]]
                        qs.append(min(m) if m else None)
                    if all(q is not None for q in qs):
                        pick = pcells[qs.index(min(qs))]
                price = to_num(pick["text"])
                px0 = pick["x0"]
                nmc = [c for c in lst if c["x1"] <= px0 + 1]
                # Колонка веса/остатка стоит слева от цены и иначе прилипает к
                # названию — один и тот же товар из PDF и XLS переставал
                # склеиваться в одну позицию.
                if drops:
                    nmc = [c for c in nmc if not (NUMCELL.match(c["text"]) and any(
                        d0 - 12 <= (c["x0"] + c["x1"]) / 2 <= d1 + 25 for d0, d1 in drops))]
                # В ценовой колонке вместо числа пишут «договорная» — это ответ
                # про цену, а не часть названия. У листа xlsx колонки известны
                # точно, так что выкидываем без риска задеть само наименование.
                if grid:
                    nmc = [c for c in nmc if band_at(bands, c) not in pb]
                un = ""
                if ucols:
                    for c in lst:
                        if any(c["x1"] > a0 and c["x0"] < a1 for a0, a1 in ucols):
                            un = un or unit_from("/" + c["text"].strip().lower())
                    nmc = [c for c in nmc if not any(
                        c["x1"] > a0 and c["x0"] < a1 for a0, a1 in ucols)]
                mk = ""
                if mcols:
                    nmc = [c for c in nmc if not any(
                        c["x1"] > a0 and c["x0"] < a1 for a0, a1 in mcols)]
                    for (a0, a1), v in marks.items():
                        if blocks[k]["x0"] <= (a0 + a1) / 2 <= blocks[k]["x1"]:
                            mk = v
                nm = " ".join(c["text"] for c in nmc).strip()
                unit = un or next((u for a0, a1, u in anchors
                                   if a1 >= px0 - 40 and a0 <= px0 + 40 and u), "")
                # Единицу пишут и в самой ячейке цены: «660 руб/кг».
                if not unit:
                    unit = unit_from(pick["text"])
                ss = block_sec(secs, blocks[k])
                cand = [s for s in (ss, wide) if s and s["text"]]
                ss = max(cand, key=lambda s: s["seq"]) if cand else None
                sec = ss["text"] if ss else ""
                # Раздел приклеиваем только к безымянной строке («15 2,5» —
                # это размер, товар назван лишь в заголовке). Там, где имя
                # уже есть, приставка только портит: «Швеллер 10П 12м
                # Профнастил оцинк. Н-114».
                if sec and not WORD.search(nm):
                    nm = (sec + " " + nm).strip()
                nm = re.sub(r"\s+", " ", nm)
                if grid:
                    nm = DUPWORD.sub(r"\1", nm)
                if not unit:
                    m = NAMEUNIT.search(nm)
                    if m:
                        unit = unit_from("/" + m.group(1).replace(",", "."))
                unit = unit or punit
                # Ни имени, ни раздела — это обломок таблицы, а не товар.
                if nm and not WORD.search(nm):
                    continue
                # В имя затесалась чужая цена — строка разобрана неверно,
                # лучше потерять её, чем выдать выдуманную цену.
                if "₽" in nm or re.search(r"\bруб", nm, re.I):
                    continue
                # Вторая цена той же позиции: у Волхонки рядом с ценой за тонну
                # стоит цена за метр погонный (балку и швеллер считают в метрах,
                # лист — в квадратах). Отдельной строкой её заводить нельзя —
                # это тот же товар.
                p2, u2 = None, ""
                for c in sat_cells(k, pcells, pick):
                    if c["x0"] <= px0:
                        continue
                    v = to_num(c["text"])
                    # Верхняя рамка та же, что у основной цены, нижняя ниже:
                    # 0,74 ₽ за метр вязальной проволоки — настоящая цена
                    # (83 600 ₽/т ÷ 112 636 м/т), а не обломок разбора.
                    if v is None or not (0 < v <= 5_000_000):
                        continue
                    # Единица — только из своего якоря шапки. Не подписана —
                    # цену не берём: «1 444,59» без подписи неотличимо от веса
                    # или остатка, а совпадающая с основной значит, что якорь
                    # взят не тот.
                    uu = next((x for a0, a1, x in anchors
                               if a1 >= c["x0"] - 40 and a0 <= c["x0"] + 40 and x), "")
                    if not uu or uu == unit:
                        continue
                    p2, u2 = v, uu
                    break
                if nm:
                    pageout.append((nm, price, unit,
                                    {"page": pno, "block": k, "section": sec,
                                     "mark": mk, "price2": p2, "unit2": u2}))
        flush_page(pageout, on_row, guess)


def flush_page(pageout, on_row, guess):
    """Достановка единицы по порядку цен на том же листе.

    У Санесты на листе 8734 три таблицы в ряд: слева «Трубы тонкостенные»
    без подписи, в середине «Цена руб/м», справа «Цена руб/тн». Единица
    левой таблицы в файле не написана нигде, но она видна по самой цене:
    6х1.0 стоит 138 руб. — это метр, тонна на этом листе стоит 190-230
    тысяч. Берём единицу, только если цена попадает в диапазон ровно
    одной из подписанных на листе; если подходят две или ни одной —
    оставляем пусто.

    Правило единицу выводит, а не читает, поэтому включается не всюду, а
    только для файлов из GUESSUNIT — тех, что просмотрены глазами.
    """
    if guess and any(not u for _, _, u, _ in pageout):
        rng = {}
        for _, p, u, _ in pageout:
            if u:
                lo, hi = rng.get(u, (p, p))
                rng[u] = (min(lo, p), max(hi, p))
        for i, (nm, p, u, ctx) in enumerate(pageout):
            if u:
                continue
            fit = [k for k, (lo, hi) in rng.items() if lo / 3 <= p <= hi * 3]
            if len(fit) == 1:
                pageout[i] = (nm, p, fit[0], dict(ctx, unit_guess=True))
    for nm, p, u, ctx in pageout:
        on_row(nm, p, u, ctx)


def pdf_pages(path):
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            yield {"no": pno, "width": page.width,
                   "rows": [cells_of(r) for r in rows_of(page)]}


def parse_pdf_words(path, on_row):
    parse_grid(pdf_pages(path), on_row)


def parse_pdf(path, inn, supplier, rows):
    def on_row(name, price, unit, ctx):
        if price is None or not (1 <= price <= 5_000_000):
            return
        emit(rows, inn, supplier, path.name, name, price, unit, strict=True,
             price2=ctx.get("price2"), unit2=ctx.get("unit2", ""))
    parse_pdf_words(str(path), on_row)


# ── разбор xlsx/xls по колонкам ──────────────────────────────────────────────
# Раньше строка листа сплющивалась в текст: имя = первые четыре непустые ячейки
# (вместе с весом из соседней колонки), цена = первое число ≥1000, единица —
# «тонна» по умолчанию. Теперь лист раскладывается на ту же сетку координат,
# что и страница PDF: колонка j занимает [j*COLSTEP, j*COLSTEP+COLW]. Дальше
# работает общий разбор — шапка даёт якоря с единицами, колонки группируются
# в блоки, и три таблицы в ряд (sanesta) читаются как три, а не как одна.
COLW, COLSTEP = 80.0, 100.0


def _cell_text(v):
    if v is None or v is True or v is False:
        return ""
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return ""
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.6f}".rstrip("0").rstrip(".")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%d.%m.%Y")
    return re.sub(r"\s+", " ", str(v)).strip()


def _iter_sheets(path):
    """Отдаёт (имя листа, строки, объединения). Объединения нужны, чтобы
    подпись из объединённой ячейки накрывала все свои колонки: у Санесты
    «Цена руб/т с НДС» лежит в C:D, а числа стоят в D — без ширины подпись
    не дотягивается до своей же колонки и единица теряется."""
    data = open(path, "rb").read()
    if data[:4] == b"\xd0\xcf\x11\xe0":          # OLE = настоящий старый .xls
        import xlrd
        try:
            wb = xlrd.open_workbook(file_contents=data, formatting_info=True)
        except Exception:
            wb = xlrd.open_workbook(file_contents=data)
        for sh in wb.sheets():
            mg = {(r0, c0): c1 - c0
                  for r0, r1, c0, c1 in getattr(sh, "merged_cells", ())
                  if c1 - c0 > 1}
            yield sh.name, [[sh.cell_value(i, j) for j in range(sh.ncols)]
                            for i in range(sh.nrows)], mg
    else:
        # Бывает xlsx с расширением .xls (nerzzelezaria.xls) — openpyxl смотрит
        # на расширение и отказывается открывать. Через BytesIO проверки нет.
        # read_only режим не отдаёт объединения, а без него один прайс на
        # 700 позиций разбирается минутами. Поэтому значения читаем быстрым
        # путём, а объединения достаём прямо из xml листа.
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        mgs = _xlsx_merges(data)
        for k, ws in enumerate(wb.worksheets):
            yield (ws.title, [list(r) for r in ws.iter_rows(values_only=True)],
                   mgs[k] if k < len(mgs) else {})
        wb.close()


CELLREF = re.compile(r"([A-Z]+)(\d+)")


def _colnum(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _xlsx_merges(data):
    """Объединения по листам, в порядке книги. Читаем xml напрямую: openpyxl
    в быстром режиме их не отдаёт, а без быстрого режима разбор ползёт."""
    import zipfile
    out = []
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        wbx = z.read("xl/workbook.xml").decode("utf-8", "replace")
        rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
        rmap = dict(re.findall(r'Id="([^"]+)"[^>]*?Target="([^"]+)"', rels))
        for rid in re.findall(r'<sheet[^>]*?r:id="([^"]+)"', wbx):
            tgt = rmap.get(rid, "").lstrip("/")
            if tgt and not tgt.startswith("xl/"):
                tgt = "xl/" + tgt
            mg = {}
            try:
                xml = z.read(tgt).decode("utf-8", "replace")
            except Exception:
                out.append(mg)
                continue
            for ref in re.findall(r'<mergeCell ref="([^"]+)"', xml):
                a, _, b = ref.partition(":")
                ma, mb = CELLREF.match(a), CELLREF.match(b or a)
                if not ma or not mb:
                    continue
                c0, c1 = _colnum(ma.group(1)), _colnum(mb.group(1))
                if c1 > c0:
                    mg[(int(ma.group(2)) - 1, c0)] = c1 - c0 + 1
            out.append(mg)
    except Exception:
        return out
    return out


ORDINAL = re.compile(r"^\d{1,4}$")


def ordinal_cols(srows, used):
    """Колонка «№ п/п»: подпись пустая, а внутри 1,2,3… Иначе номер строки
    приклеивается к товару («23 Лист АМг3М 5,0х1200х3000»)."""
    out = []
    for j in sorted(used):
        vals = []
        for cells in srows:
            t = _cell_text(cells[j]) if j < len(cells) else ""
            if t:
                vals.append(t)
        nums = [int(v) for v in vals if ORDINAL.match(v)]
        if len(nums) < 8 or len(nums) < 0.7 * len(vals):
            continue
        # Над номерами стоит название листа и примечание — это длинный текст.
        # А вот короткая подпись («толщина», «цена») значит, что колонка
        # осмысленная и трогать её нельзя.
        if any(len(v) <= 30 and (HDRWORD.search(v) or MONEY.search(v))
               for v in vals if not ORDINAL.match(v)):
            continue
        # Сквозная нумерация или несколько блоков подряд — но не артикулы:
        # шаг ровно +1 хотя бы у 80% соседей, и начинается с единицы.
        step1 = sum(1 for a, b in zip(nums, nums[1:]) if b == a + 1)
        if nums[0] <= 2 and step1 >= 0.8 * (len(nums) - 1):
            out.append((j * COLSTEP, j * COLSTEP + COLW))
    return out


def sheet_pages(path):
    for name, srows, merges in _iter_sheets(path):
        used, rows = set(), []
        for i, cells in enumerate(srows):
            r = []
            for j, v in enumerate(cells):
                t = _cell_text(v)
                if t:
                    w = merges.get((i, j), 1)
                    r.append({"text": t, "x0": j * COLSTEP,
                              "x1": (j + w - 1) * COLSTEP + COLW})
                    used.add(j)
            if r:
                rows.append(r)
        if not rows:
            continue
        yield {"no": name, "width": max(max(used) + 1, 8) * COLSTEP, "rows": rows,
               "bands": [[j * COLSTEP, j * COLSTEP + COLW] for j in sorted(used)],
               "drops": ordinal_cols(srows, used), "grid": True}


def parse_spreadsheet(path, inn, supplier, rows):
    guessed = []

    def on_row(name, price, unit, ctx):
        if price is None or not (1 <= price <= 5_000_000):
            return
        if ctx.get("unit_guess"):
            guessed.append(unit)
        emit(rows, inn, supplier, path.name, name, price, unit, strict=True,
             mark_hint=ctx.get("mark", ""),
             price2=ctx.get("price2"), unit2=ctx.get("unit2", ""))
    parse_grid(sheet_pages(str(path)), on_row,
               guess=path.name.lower() in GUESSUNIT)
    if guessed:
        by = ", ".join(f"{u} — {n}" for u, n in
                       sorted(Counter(guessed).items(), key=lambda t: -t[1]))
        print(f"  {path.name}: единица достановлена по порядку цен на листе "
              f"({by})")



def _unit_norm(u):
    u = (u or "").strip().lower()
    if u.startswith("т"):
        return "тонна"
    if u.startswith("шт"):
        return "шт"
    if u.startswith(("м", "пог")):
        return "метр"
    if u.startswith("кг"):
        return "кг"
    return "тонна"


def emit_row(rows, inn, supplier, fname, raw, price, mark="", size="", unit="тонна"):
    raw = re.sub(r"\s+", " ", raw).strip(" |;·-")
    if len(raw) < 2 or NOISE.match(raw):
        return
    if not mark:
        m = MARK_RE.search(raw)
        mark = m.group(1) if m else ""
    rows.append({"ИНН": inn, "Поставщик": supplier, "Файл": fname, "rawName": raw[:120],
                 "Марка": mark.strip(), "Размер": size.strip(), "Цена": f"{price:.2f}",
                 "Ед": unit, "Цена2": "", "Ед2": ""})


def parse_mc_ru(path, inn, supplier, rows):
    """Металлсервис: две таблицы в ряд (лево 0-3, право 5-8), разворот диаметров пачкой."""
    import xlrd
    for sh in xlrd.open_workbook(path).sheets():
        left_sec = right_sec = ""
        for i in range(sh.nrows):
            c = [str(sh.cell_value(i, j)).strip() for j in range(sh.ncols)]
            blocks = [(c[0:4], "L"), (c[5:9] if len(c) >= 9 else [], "R")]
            for block, side in blocks:
                if len(block) < 4:
                    continue
                name, size, unit, price_s = block[0], block[1], block[2], block[3]
                # заголовок секции блока: заполнен только name
                if name and not any(block[1:]):
                    if side == "L":
                        left_sec = name
                    else:
                        right_sec = name
                    continue
                if name.lower() in ("марка", "наименование", "цена", "ед.изм"):
                    continue
                price = to_price(price_s)
                if price is None or not name:
                    continue
                sec = left_sec if side == "L" else right_sec
                # диаметр/размер пачкой: «14 ; 18; 20» → три позиции
                variants = [v.strip() for v in re.split(r"[;,]", size) if v.strip()] or [""]
                for v in variants:
                    raw = " ".join(x for x in (sec, name, v) if x)
                    emit_row(rows, inn, supplier, path.name, raw, price,
                             size=v or size, unit=_unit_norm(unit))


def parse_file(path, inn, supplier, rows):
    ext = path.suffix.lower()
    before = len(rows)
    try:
        if path.name.startswith("price_piter"):     # Металлсервис — точечный разбор
            parse_mc_ru(path, inn, supplier, rows)
        elif ext == ".pdf":
            parse_pdf(path, inn, supplier, rows)
        elif ext in (".xls", ".xlsx"):
            parse_spreadsheet(path, inn, supplier, rows)
    except Exception as e:
        print(f"  ! {path.name}: {str(e)[:60]}", file=sys.stderr)
    du = FILEUNIT.get(path.name.lower())
    if du:
        n = 0
        for r in rows[before:]:
            if not r.get("Ед"):
                r["Ед"] = du
                n += 1
        if n:
            print(f"  {path.name}: единица «{du}» проставлена по справочнику "
                  f"FILEUNIT — {n} поз.")


def load_manifest():
    if MANIFEST.exists():
        return list(csv.DictReader(io.open(MANIFEST, encoding="utf-8-sig"), delimiter=";"))
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", nargs="*", default=[])
    args = ap.parse_args()

    man = {(r.get("ИНН") or "").strip(): r for r in load_manifest()}
    rows = []
    inns = args.inn or [d.name for d in PRICES.iterdir() if d.is_dir()] if PRICES.exists() else []
    for inn in inns:
        folder = PRICES / inn
        if not folder.is_dir():
            continue
        supplier = (man.get(inn, {}).get("Поставщик") or inn)
        before = len(rows)
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() in (".pdf", ".xls", ".xlsx"):
                parse_file(f, inn, supplier, rows)
        print(f"{inn} {supplier[:34]:36} позиций: {len(rows)-before}")

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена", "Ед",
            "Цена2", "Ед2"]
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nВсего позиций: {len(rows)}  →  {OUT_CSV}")


if __name__ == "__main__":
    main()
