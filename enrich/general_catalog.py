#!/usr/bin/env python3
"""
Общий каталог-краулер (Playwright) — обобщение mc_catalog на произвольные сайты.

По каждому поставщику (поставщик + целевой город + сайт из мастера) браузер:
 1. рендерит сайт, находит точки входа в каталог/прайс (ссылки + типовые пути),
 2. обходит их вширь (bounded BFS: глубина/лимит страниц на поставщика),
 3. извлекает позиции из ТАБЛИЦ (строка = наименование + цена) и карточек товара,
 4. пишет baza/catalog_items.csv (ИНН;Поставщик;Город;Сайт;rawName;Цена;Ед;URL).

Это «общий прогон»: даёт более-менее полный охват без ручной работы по каждому сайту.
Топ-поставщиков (как Металлсервис) вылизываем отдельными скриптами. Гонять ЛОКАЛЬНО.

Извлечение позиций: --llm (локальный Ollama) / --api (облачная модель, OpenAI-совместимая:
DeepSeek напрямую или рублёвый посредник) / без флагов — regex (грубо, запасной вариант).
Ключ берётся ТОЛЬКО из переменной окружения DEEPSEEK_API_KEY (или LLM_API_KEY+LLM_BASE_URL).

Запуск (из папки enrich):
  py -3 general_catalog.py --api --inn 9722026269     # Континенталь через DeepSeek (быстро)
  py -3 general_catalog.py --llm --inn 9722026269     # то же через локальный Ollama
  py -3 general_catalog.py --api --limit 10           # первые 10 по выручке
  py -3 general_catalog.py --api                      # общий прогон по всем
  py -3 general_catalog.py --api --headful --inn ...  # с окном браузера (отладка)
"""
import re, csv, io, os, json, time, random, argparse, urllib.parse, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from playwright.sync_api import sync_playwright
import voronka as V

BAZA = V.BAZA_DIR
OUT_CSV = BAZA / "catalog_items.csv"
TARGET = {"санкт-петербург", "колпино", "пушкин", "ломоносов", "иркутск"}

# ── LLM-извлечение: локальный Ollama или облачный OpenAI-совместимый API ───
OLLAMA_URL = "http://localhost:11434/api/chat"
# Ключ и адрес — ТОЛЬКО из переменных окружения, в коде их нет.
#   DeepSeek напрямую: DEEPSEEK_API_KEY=sk-...   (база по умолчанию)
#   Рублёвый посредник (ProxyAPI/AITunnel): LLM_API_KEY=... + LLM_BASE_URL=https://.../v1
API_BASE = (os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
BACKEND = "ollama"                                   # переключается флагом --api
USAGE = {"in": 0, "out": 0, "calls": 0, "err": 0}    # учёт токенов → оценка стоимости
# цена deepseek-chat, $/1M токенов (cache miss) — для прикидки в конце прогона
PRICE_IN, PRICE_OUT = 0.28, 0.42
LLM_PROMPT = (
    "Ты извлекаешь позиции металлопроката из текста страницы каталога поставщика.\n"
    "Верни СТРОГО JSON: {\"items\":[{\"name\":\"\",\"mark\":\"\",\"size\":\"\",\"country\":\"\","
    "\"city\":\"\",\"price\":0,\"unit\":\"\"}]}\n"
    "ПРАВИЛА (строго):\n"
    "1. Бери только строки ОСНОВНОЙ таблицы товаров с ценой. Верхний блок навигации/меню и "
    "«похожие товары», фильтры (Склад/Диаметр/ГОСТ/ОЧИСТИТЬ), крошки — ПОЛНОСТЬЮ игнорируй.\n"
    "2. price — ОДНО число ровно как в строке (напр. 564,20 → 564.20). НЕ склеивай разные числа, "
    "НЕ добавляй нули. Если в строке несколько чисел — цена это то, что стоит рядом с РУБ/₽.\n"
    "3. unit — только из списка: кг, тонна, шт, м, м2, лист. Слово РУБ/₽ — это валюта, НЕ единица. "
    "Для нержавейки по кг ставь \"кг\".\n"
    "4. size — размер именно этого товара (круг/пруток — диаметр; лист — толщина; труба — Ø×стенка).\n"
    "5. Один город-склад = ОТДЕЛЬНАЯ строка. НЕ объединяй «ЕКБ, ТЮМЕНЬ» в одну — дай две строки.\n"
    "6. Цена должна РЕАЛЬНО быть в тексте. Ничего не выдумывай. Нет позиций → {\"items\":[]}.\n\n"
    "ТЕКСТ СТРАНИЦЫ:\n"
)

# ── §3.0 Раскладка полей по шапке таблицы: словарь в ОДНОМ месте ───────────
# Где есть шапка, модель не нужна: подпись колонки говорит, что в ней лежит.
# Ключи — нормализованные подписи (нижний регистр, пробелы сжаты). Сверка
# идёт с двух сторон по префиксу, потому что подпись в шапке и подпись внутри
# ячейки на одном и том же сайте не совпадают дословно: в шапке «Стоимость», в
# ячейке «Стоимость (₽) с НДС»; в шапке «Кол-во / шт», в ячейке «Кол-во».
# Незнакомая подпись НЕ угадывается: колонка игнорируется, а её имя печатается
# в лог поимённо (UNKNOWN_COLS). Молча проглоченная колонка — это потерянное
# поле, которое потом ищут по всей выгрузке.
# Ключ — слово-признак; значение — поле выгрузки. Размерные колонки помечены
# отдельно (thick/width/length/dia/sect), потому что их на странице бывает
# несколько сразу и Размер собирается из них по порядку.
COLMAP = {
    "наименование": "name",
    "марка": "mark",
    "толщина": "size:thick",
    "ширина": "size:width",
    "длина": "size:length",
    "диаметр": "size:dia",
    "сечение": "size:sect",
    "страна": "country",
    "производство": "country",
    "производитель": "country",
    "регион": "city",
    "поверхность": "surface",
    "стоимость": "price",
}
UNKNOWN_COLS = Counter()          # подпись → сколько раз встретилась


def norm_label(s):
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def label_words(s):
    """Подпись → набор слов. Регистр, пунктуация и косые снимаются.

    «ТОЛЩИНА/ШИРИНА/ДЛИНА» → {толщина, ширина, длина}, «Толщина уголка/швеллера»
    → {толщина, уголка, швеллера}. Сверка по вхождению слова, а не по началу
    строки: префикс на этом сайте не работал — в словаре «толщина листа», а на
    странице «ТОЛЩИНА», и 12 страниц молча теряли размер."""
    return set(re.findall(r"[\wа-яё]+", norm_label(s), re.I))


def col_field(label):
    """Подпись колонки → поле (или размерная роль). Незнакомая → None и в лог."""
    n = norm_label(label)
    if not n:
        return None
    if n in COLMAP:
        return COLMAP[n]
    w = label_words(n)
    hit = [v for k, v in COLMAP.items() if k in w]
    if hit:
        # «Толщина/ширина/длина» — одна колонка на три размера. Берём первую
        # роль по фиксированному порядку, остальные роли этой же колонки
        # добавит col_roles: разложить одно значение на три нельзя.
        for role in ("size:thick", "size:width", "size:length", "size:dia", "size:sect"):
            if role in hit:
                return role
        return hit[0]
    UNKNOWN_COLS[n] += 1
    return None


# Порядок сборки Размера. Так уже выглядят размеры в остальной базе
# («3,0Х1000Х2000»), новый формат не вводим. Разделитель кириллический — тот же,
# что norm_spell ставит в Размере, иначе имя и размер пишут его по-разному.
SIZE_ORDER = ("size:thick", "size:width", "size:length")
SIZE_X = "Х"          # заглавная: см. ниже, иначе имя и Размер расходятся
# Регистр разделителя — заглавный, и это не вкусовщина. Сайт печатает сечение
# как «15Х15» заглавной, norm_spell поднимает регистр остальных разделителей за
# компанию («15Х15х1,5» → «15Х15Х1,5»), а собранное имя такой же обработки не
# получает. Со строчной выходило «Размер 15Х15Х1,5» при имени «…15Х15х1,5»:
# менеджер, набрав размер так, как видит его в колонке, имени не находил —
# 227 профильных строк. С заглавной обе строки совпадают.

# §2.3: единица по разделу, словарём в одном месте. Таблица принята владельцем
# 30.07, лежит в resheniya.md. Ключ — слово-признак, ищется в h1 и в адресе
# страницы: у профильной трубы h1 говорит «430 Профильная», слова «труба» в нём
# нет вовсе, а в адресе оно есть.
#
# Единицу НЕ выводим из подписи «Кол-во / …»: это единица заказа, а не основание
# цены. У круга шапка пишет «п.м.», а цена идёт за килограмм — проверено
# арифметикой. Раздела нет в таблице — единица остаётся пустой: выдуманная
# единица врёт о цене в тысячу раз, пустая просто молчит.
SECTION_UNIT = (
    ("труба", "метр"), ("профильн", "метр"),
    ("круг", "кг"), ("шестигранник", "кг"), ("уголок", "кг"),
    ("лист", "шт"), ("износостойк", "шт"), ("рулон", "шт"), ("проволок", "шт"),
    ("фланец", "шт"), ("заглушк", "шт"), ("отвод", "шт"), ("переход", "шт"),
    ("хомут", "шт"), ("клапан", "шт"), ("резьбов", "шт"), ("днищ", "шт"),
)


# Страна в заголовке раздела. Сайт бьёт трубы по стране отдельными страницами,
# и h1 звучит «Труба нержавеющая бесшовная Китай». Имя собирается из h1, поэтому
# страна уезжала в наименование, а колонка Происхождение у таких строк оставалась
# пустой — все 284. Отсюда 55 дублей: «Труба… 273,0Х11,0 · Китай» и
# «Труба… Китай 273,0Х11,0 · —» по одной цене в одном городе.
#
# Тот же дефект чинили дважды с других сторон: 29.07 (ячейки происхождения не
# попадают в заголовок раздела) и 28.07 у Санесты. Здесь он пришёл из h1.
#
# Список закрытый и совпадает по смыслу с CATALOG_ORIGIN в build_prices_export,
# но живёт отдельно: там разбираются значения ЯЧЕЙКИ «Страна», здесь — слова
# ЗАГОЛОВКА, и наборы не совпадают («Россия (Калибр)» бывает только в ячейке,
# «Украина» — только в заголовке). Если понадобится третий список, их пора
# сводить в один.
ORIGIN_H1 = ("Россия", "Индия", "Китай", "Италия", "Импорт", "Украина")
ORIGIN_RX = re.compile(r"(?<![А-Яа-яЁё])(" + "|".join(ORIGIN_H1) + r")(?![А-Яа-яЁё])", re.I)


def split_country(section):
    """Заголовок раздела → (заголовок без страны, страна).

    Снимаем только целое слово и только из h1: «Труба нержавеющая бесшовная
    Китай» → («Труба нержавеющая бесшовная», «Китай»). Регистр приводим к
    словарному — сайт печатает и «Китай», и «КИТАЙ», а в колонке должно стоять
    одно написание, иначе одна страна ищется двумя способами."""
    s = section or ""
    m = ORIGIN_RX.search(s)
    if not m:
        return s.strip(), ""
    canon = next(w for w in ORIGIN_H1 if w.lower() == m.group(1).lower())
    return re.sub(r"\s+", " ", ORIGIN_RX.sub(" ", s)).strip(" ,-").strip(), canon


def section_unit(section, url=""):
    """Раздел → единица. Незнакомый раздел → пусто, не «шт» на всякий случай."""
    hay = norm_label(f"{section} {url}")
    for word, unit in SECTION_UNIT:
        if word in hay:
            return unit
    return ""


def weight_kg(v):
    """data-product-weight — вес единицы в ТОННАХ. В базе вес в килограммах.

    Проверено на краях: капиллярная трубка Ø2,0х0,5 даёт 1.9E-5 т = 19 г,
    лист 10х2000х6000 — 0.942 т = 942 кг. Оба верны физически. Пустое значение
    оставляем пустым: у фитингов вес на сайте не публикуется вовсе, и ноль там
    соврал бы, что позиция ничего не весит."""
    s = (v or "").strip().replace(",", ".")
    if not s:
        return ""
    try:
        kg = float(s) * 1000
    except ValueError:
        return ""
    if not 0 < kg < 100_000:
        return ""
    return f"{kg:.3f}".rstrip("0").rstrip(".")


def build_size(cells, fields):
    """Размер из размерных колонок: толщина x ширина x длина.

    Диаметр и сечение — сами по себе: они уже полный размер позиции, домножать
    их шириной нечего. Значение вида «10,0/1000/2000» в одной колонке
    приводится к тому же виду, что и собранное из трёх."""
    val = {}
    for i, f in enumerate(fields):
        if not f or not f.startswith("size:") or i >= len(cells):
            continue
        v = (cells[i] or "").strip().strip("-").strip()
        if v and f not in val:
            val[f] = v
    # §2.4: у трубы диаметр и стенка — вместе. «Диаметр и сечение сами по себе»
    # из ТЗ 0806 верно для круга, но не для трубы: у капиллярной трубки в Размер
    # уезжал диаметр 2,0, а стенка 0,5 терялась вовсе, и позиция становилась
    # неотличимой от любой другой двойки. Профильная так же: сечение плюс стенка.
    for solo in ("size:dia", "size:sect"):
        if solo in val:
            wall = val.get("size:thick", "")
            return SIZE_X.join([val[solo]] + ([wall] if wall else []))
    parts = [val[k] for k in SIZE_ORDER if k in val]
    if len(parts) == 1 and re.search(r"[/xх×]", parts[0], re.I):
        return re.sub(r"\s*[/xх×]\s*", SIZE_X, parts[0], flags=re.I)
    return SIZE_X.join(parts)


def same_label(a, b):
    """Подпись ячейки и подпись шапки — про одну колонку?"""
    x, y = norm_label(a), norm_label(b)
    return bool(x) and bool(y) and (x == y or x.startswith(y) or y.startswith(x))


def strip_label(text, label, head=""):
    """Снять дублирующую подпись из текста ячейки: «РегионСПб» → «СПб».

    Подпись снимается, когда она — действительно подпись колонки: совпала с
    шапкой. Если шапки нет, снимаем только при непустом остатке, иначе
    у ячейки вида <span>AISI 304</span> мы бы стерли само значение."""
    t = re.sub(r"\s+", " ", (text or "")).strip()
    lb = re.sub(r"\s+", " ", (label or "")).strip()
    if not lb or not t.startswith(lb):
        return t
    rest = re.sub(r"\s+", " ", t[len(lb):]).strip()
    if head and same_label(lb, head):
        return rest                      # подпись опознана шапкой — снимаем всегда
    return rest if rest else t


# ── §3.1 Строка и ячейка: по структуре, не по классам вёрстки ──────────────
# Строка — элемент, повторяющийся среди соседей: одинаковая подпись тега и
# классов у MIN_SIBS и более братьев одного родителя. Ячейки — прямые дети с
# непустым текстом. Прибивать детектор к классам Bitrix нельзя: на этом сайте
# таблиц нет вовсе (<table> = 0), а классы живут до первого редизайна.
#
# Якорь был «элемент, содержащий цену» и стоил трёх дефектов, найденных замером
# на 39 фикстурах: 112 строк без цены терялись (в клетке стоимости
# «УТОЧНИТЬ НАЛИЧИЕ»), на 2 страницах не находилась шапка, на 3 шапкой
# становилась строка данных — она ведь тоже «брат без цены». Повторяемость
# этих трёх не создаёт: шапка одна, а строк много.
GRID_JS = r"""(minSibs) => {
  const clean = s => (s||'').replace(/\s+/g,' ').trim();
  const NUM = /\d{1,3}(?:[\s ]\d{3})*[.,]\d{2}/;
  const CUR = /(РУБ|₽)/i;
  const sig = e => e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className.trim()
    ? '.' + e.className.trim().split(/\s+/).join('.') : '');
  const textKids = e => [...e.children].filter(c => clean(c.innerText));
  const hasPrice = e => { const t = clean(e.innerText); return NUM.test(t) && CUR.test(t); };
  const norm = s => clean(s).toLowerCase().replace(/[^\wа-яё\s\/]+/gi, ' ')
                            .replace(/\s+/g, ' ').trim();

  // Якорь — повторяемость среди соседей, а не цена. Цена решает на уровне
  // ГРУППЫ («это товарная таблица, а не меню»), но не на уровне строки —
  // поэтому строка без цены больше не теряется: она член уже опознанной группы.
  const groups = [];
  for (const parent of document.querySelectorAll('body *')) {
    const bySig = new Map();
    for (const c of parent.children) {
      const s = sig(c);
      if (!bySig.has(s)) bySig.set(s, []);
      bySig.get(s).push(c);
    }
    for (const [s, arr] of bySig) {
      const rr = arr.filter(e => textKids(e).length >= 2);
      if (rr.length < minSibs) continue;
      if (!rr.some(hasPrice)) continue;      // меню, крошки и аккордеон — здесь
      groups.push({parent, sig: s, rr});
    }
  }

  const cellOf = c => {
    const k = c.firstElementChild;
    return {text: clean(c.innerText),
            label: (k && k.tagName.toLowerCase() === 'span') ? clean(k.innerText) : ''};
  };
  const h1 = clean((document.querySelector('h1') || {}).innerText || '');

  const tables = [];
  for (const {parent, sig: s, rr} of groups) {
    // Вес и город лежат атрибутами на поле ввода количества: вес единицы в
    // тоннах и ПОЛНОЕ имя города («Екатеринбург» там, где в ячейке «ЕКБ»).
    // Читаются, а не выводятся: раньше их просто никто не забирал.
    const attrOf = r => {
      const i = r.querySelector('input[data-product-id]');
      return {weight: i ? clean(i.getAttribute('data-product-weight')) : '',
              store: i ? clean(i.getAttribute('data-store')) : ''};
    };
    const rows = rr.map(r => ({cells: textKids(r).map(cellOf), priced: hasPrice(r),
                               attrs: attrOf(r)}));
    // Шапка опознаётся по совпадению с подписями <span> внутри ячеек, а не как
    // «брат без цены»: строка с «УТОЧНИТЬ НАЛИЧИЕ» тоже без цены, и на трёх
    // страницах именно она становилась шапкой. Члены группы в кандидаты не
    // попадают вовсе — они уже опознаны как строки.
    const labels = new Set();
    rows.forEach(r => r.cells.forEach(c => { if (c.label) labels.add(norm(c.label)); }));
    let head = [], best = 0;
    for (const sib of parent.children) {
      if (rr.includes(sib)) continue;
      const k = textKids(sib);
      if (k.length < 2) continue;
      const txt = k.map(c => clean(c.innerText));
      let score = 0;
      for (const t of txt) {
        const n = norm(t);
        if (!n) continue;
        for (const l of labels) {
          if (n === l || n.startsWith(l) || l.startsWith(n)) { score++; break; }
        }
      }
      if (score > best) { best = score; head = txt; }
    }
    tables.push({section: h1, head, head_score: best, rows,
                 row_sig: s, priced: rows.filter(r => r.priced).length,
                 p_direct: rr.map(r => [...r.children]
                   .filter(c => c.tagName.toLowerCase() === 'p').length)});
  }
  return {
    tables,
    rows_total: tables.reduce((a, t) => a + t.rows.length, 0),
    // сверка с вёрсткой сайта: детектор обязан дать столько же
    by_class: {product_item_container: document.querySelectorAll('.product-item-container').length,
               table_head: document.querySelectorAll('[class*=article-page__table-head]').length},
    h1,
  };
}"""


# Порог повторяемости. Замерено на 39 фикстурах: при 2 детектор даёт 1211 строк
# из 1211 и ни одной посторонней группы; при 3 — 1207, теряя по две строки на
# двух страницах, где товаров всего два. §3.1 называет три, но §6.6 требует
# ровно 1211 и запрещает тихие потери, поэтому здесь два. Расхождение с §3.1
# вынесено в отчёт: число легко вернуть, если решение будет иным.
MIN_SIBS = 2

# Причины карантина каталога. Формулировки дословно из §3.1–§3.3: они попадут в
# отчёты, и переписывать их потом дороже, чем согласовать сейчас.
Q_NOPRICE = "цена не опубликована"
Q_NOHEAD = "шапка не найдена"
Q_NONAME = "нет источника имени"
Q_NAME_UNCONFIRMED = "имя не найдено в тексте страницы"
QUAR = []                          # строки, не поехавшие в выгрузку
QSTAT = Counter()                  # причина → сколько


# ── §3.6 Синхронизация с отрисовкой: ждём событие, а не время ───────────────
# Фиксированная пауза 2200 мс проигрывала гонку: часть страниц не успевала
# отрисовать сетку, детектор находил ноль, и страница молча уходила в запасную
# ветку. Замер по фикстурам: недобирали 11 страниц из 39, потеряно 118 строк,
# худшие — iznosostoykie_stali 62→2 и ugolok_nerzhaveyushchiy 38→2. Два прогона
# подряд давали 2773 и 2545 строк, то есть прогон был невоспроизводим, а вся
# приёмка держится на инвариантах.
GRID_WAIT_MS = 6000       # сколько ждём появления сетки
GRID_POLL_MS = 300        # шаг опроса
# Столько замеров подряд пара «строк, строк с ценой» не должна расти. Два замера
# (600 мс тишины) оказались короче разрыва между порциями цен: они приходят с
# шагом около 500 мс, и на паузе внутри потока страница выглядела стабильной.
# Два прогона подряд дали 205 и 84 строки без цены — то есть гонка оставалась.
GRID_STABLE = 4
NO_GRID = []              # страницы, где сетка так и не появилась
PAGE_ROWS = {}            # url → сколько строк нашла сетка (для §6.12)
# Отдельно от PAGE_ROWS: там счёт строк СЕТКИ, и §6.12 сверяет его с фикстурами.
# Сид же должен помнить любой адрес, отдавший товар, включая запасную ветку.
PAGE_ANY = set()

# ── Сид товарных страниц ────────────────────────────────────────────────────
# Адреса, на которых товар уже находился. Приём тот же, что у sites_seed.csv в
# воронке: знать заранее дешевле, чем каждый раз надеяться дойти обходом.
SEED_CSV = BAZA / "catalog_pages_seed.csv"
SEED = {}                 # ИНН → [url, ...], порядок из файла


def catalog_url(u):
    """Адрес раздела каталога, а не витрины: в пути есть сегмент /catalog/."""
    return "/catalog/" in (u or "").rstrip("/") + "/"


def better_url(old, new):
    """Из двух находок одной позиции оставить ту, чей адрес конкретнее.

    Позиция встречается с нескольких страниц сразу: общая витрина /prices,
    родительский раздел и дочерний подраздел. Место, где товар живёт, — самый
    глубокий подраздел, поэтому предпочитаем адрес с /catalog/, а при равенстве
    более длинный путь. Это и есть исходная цель ТЗ 0806 §3.4, только достигнутая
    выбором адреса, а не раздуванием ключа."""
    a, b = old.get("url") or "", new.get("url") or ""
    ca, cb = catalog_url(a), catalog_url(b)
    if ca != cb:
        return old if ca else new
    return new if len(b.rstrip("/")) > len(a.rstrip("/")) else old


FIELD_CONFLICTS = []      # поле → два непустых значения с двух адресов


def merge_item(old, new):
    """Слить две находки одной позиции: адрес конкретнее, поля непустые.

    ТЗ 0812 сняло url с ключа и описало, какой АДРЕС писать в колонку URL, но
    промолчало о том, чьи ПОЛЯ сохранять, — поля брались целиком от строки-
    победителя. Родительский раздел и дочерний печатают разные наборы колонок,
    победителем становится дочерний (адрес длиннее), и то, что было только у
    родителя, пропадало: у шестигранника 96 строк со страной превратились в 0,
    потому что все они приходили с родительского раздела, а на пяти дочерних в
    колонке «Страна» стоит «-».

    Поэтому каждое поле берётся непустым, откуда бы оно ни пришло. Правило общее,
    а не про одно происхождение: сегодня видно на стране, завтра вылезет на
    поверхности или весе.

    Конфликт непустых значений решается в пользу более конкретной страницы — той
    же, чей адрес попадает в URL: товар живёт в подразделе, там сведения свежее.
    Но молча выбирать нельзя, поэтому каждый такой случай печатается поимённо."""
    win = better_url(old, new)
    lose = new if win is old else old
    out = dict(win)
    for f, v in lose.items():
        if f == "url":
            continue                       # адрес выбирает better_url, не это
        wv = out.get(f)
        if wv in (None, "") and v not in (None, ""):
            out[f] = v
        elif wv not in (None, "") and v not in (None, "") and wv != v:
            FIELD_CONFLICTS.append((f, wv, win.get("url", ""), v, lose.get("url", ""),
                                    out.get("name", "")))
    return out


def report_conflicts():
    """Конфликты непустых значений — поимённо, а не числом."""
    if not FIELD_CONFLICTS:
        print("\nконфликтов непустых значений при слиянии по адресу: 0")
        return
    by_field = Counter(f for f, *_ in FIELD_CONFLICTS)
    print(f"\nконфликты непустых значений при слиянии по адресу: "
          f"{len(FIELD_CONFLICTS)} — {dict(by_field)}")
    for f, wv, wu, lv, lu, nm in FIELD_CONFLICTS[:30]:
        print(f"     {f}: взято «{wv}» ({wu[-52:]})")
        print(f"        отброшено «{lv}» ({lu[-52:]})   позиция «{nm[:50]}»")
    if len(FIELD_CONFLICTS) > 30:
        print(f"     …и ещё {len(FIELD_CONFLICTS) - 30}")


def load_seed():
    """Сид с диска. Нет файла — пустой сид, обход работает как раньше."""
    if not SEED_CSV.exists():
        return {}
    out = {}
    for r in csv.DictReader(io.open(SEED_CSV, encoding="utf-8-sig"), delimiter=";"):
        inn, url = (r.get("ИНН") or "").strip(), (r.get("URL") or "").strip()
        if inn and url:
            out.setdefault(inn, []).append(url)
    return out


def save_seed(inn, found_urls):
    """Пополнить сид адресами, давшими товар в этом прогоне.

    Адреса, переставшие отдавать товар, из сида НЕ удаляются: страница могла
    просто не открыться, а молчаливое удаление сжимало бы охват от прогона к
    прогону. Такие адреса печатаются поимённо, решение принимает человек."""
    # Только разделы каталога. Формально «дали товар» и карточки отдельных
    # товаров, и /filter/clear/apply, но растить ими сид незачем: после снятия
    # url с ключа они не приносят ни одной новой позиции, а место в лимите
    # съедают. Уже попавшие в сид не-каталожные адреса тоже отсеиваются.
    old = [u for u in SEED.get(inn, []) if catalog_url(u)]
    dropped = [u for u in SEED.get(inn, []) if not catalog_url(u)]
    found_urls = {u for u in found_urls if catalog_url(u)}
    fresh = [u for u in sorted(found_urls) if u not in old]
    silent = [u for u in old if u not in found_urls]
    SEED[inn] = old + fresh
    rows = [{"ИНН": i, "URL": u} for i in sorted(SEED) for u in SEED[i]]
    with io.open(SEED_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["ИНН", "URL"], delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nсид {SEED_CSV.name}: было {len(old)}, дали товар {len(found_urls)}, "
          f"новых {len(fresh)}, стало {len(SEED[inn])}")
    if dropped:
        print(f"  не-каталожных адресов убрано из сида: {len(dropped)} "
              f"(карточки товаров и фильтры — новых позиций не дают)")
    for u in fresh[:20]:
        print(f"     + {u}")
    if len(fresh) > 20:
        print(f"     …и ещё {len(fresh) - 20}")
    if silent:
        print(f"  адреса сида, не давшие товар в этом прогоне: {len(silent)} — "
              f"из сида НЕ удалены, решает человек")
        for u in silent:
            print(f"     ? {u}")


def rows_now(page):
    """Сколько строк и сколько из них с ценой видит детектор прямо сейчас.

    Правило одно — из GRID_JS, второй копии нет. Цены считаются отдельно от
    строк, потому что приходят позже: замер на iznosostoykie_stali показал
    62 строки уже на 500 мс, а цены доливались до 2500 мс — 4, 20, 36, 55, 62.
    Стабилизация только по числу строк останавливалась на 1100 мс и уносила
    страницу с двадцатью ценами из шестидесяти двух."""
    try:
        d = page.evaluate(GRID_JS, MIN_SIBS)
        return d["rows_total"], sum(t["priced"] for t in d["tables"])
    except Exception:
        return 0, 0


def wait_for_grid(page, url):
    """Дождаться сетки и её стабилизации. Возвращает число строк.

    Два отказа лечатся одинаково: полный промах (сетки нет вовсе) и частичный
    (не дорисованы последние строки). Поэтому сначала ждём появления, потом —
    пока число строк не перестанет расти. Не появилась — страница попадает в
    NO_GRID и докладывается в конце прогона, а не проваливается тихо."""
    waited, n, pr = 0, 0, 0
    while waited < GRID_WAIT_MS:
        n, pr = rows_now(page)
        if n:
            break
        page.wait_for_timeout(GRID_POLL_MS)
        waited += GRID_POLL_MS
    if not n:
        NO_GRID.append(url)
        return 0
    # Сетка есть — теперь ждём настоящего события, а не отсчёта: цены приезжают
    # запросами, и networkidle говорит, что они доехали. Таймаут здесь — только
    # предохранитель на случай вечно живущих сокетов, а не мера ожидания.
    try:
        page.wait_for_load_state("networkidle", timeout=GRID_WAIT_MS)
    except Exception:
        pass
    # Стабилизация по паре «строк, строк с ценой». §3.6 называет только число
    # строк, но одного его не хватает: цены приходят позже, и по строкам
    # страница «стабильна» уже тогда, когда цен на ней пятая часть. Замер
    # прогоном: критерий по строкам дал 3403 строки в карантине из 4918
    # найденных, критерий по паре — см. отчёт этапа 7.
    stable = 0
    while stable < GRID_STABLE and waited < GRID_WAIT_MS * 3:
        page.wait_for_timeout(GRID_POLL_MS)
        waited += GRID_POLL_MS
        m, mp = rows_now(page)
        if m > n or mp > pr:
            n, pr, stable = max(m, n), max(mp, pr), 0
        else:
            stable += 1
    return n


def grid_tables(page):
    """Таблицы страницы с разложенными по шапке полями. Модель не участвует.

    Возвращает список таблиц: {section, head, fields, rows}, где fields —
    список полей по номеру колонки (None там, где подпись незнакома), а строка
    это список ячеек с уже снятой дублирующей подписью."""
    data = page.evaluate(GRID_JS, MIN_SIBS)
    out = []
    for t in data["tables"]:
        head = t["head"]
        fields = [col_field(h) for h in head]
        rows, priced, rowfields, attrs = [], [], [], []
        for r in t["rows"]:
            attrs.append(r.get("attrs") or {})
            labels = [c["label"] for c in r["cells"]]
            rf = align_fields(labels, head, fields)
            cells = []
            for i, c in enumerate(r["cells"]):
                # Подпись снимаем по её собственному тексту; шапку подставляем
                # ту, которая досталась этой ячейке при выравнивании, а не по
                # номеру — номера на живой странице съезжают.
                hd = ""
                if c["label"]:
                    hd = next((h for h in head if same_label(c["label"], h)), c["label"])
                cells.append(strip_label(c["text"], c["label"], hd))
            rows.append(cells)
            rowfields.append(rf)
            priced.append(r["priced"])
        out.append({"section": t["section"], "head": head, "fields": fields,
                    "rows": rows, "rowfields": rowfields, "priced": priced,
                    "attrs": attrs, "row_sig": t["row_sig"],
                    "head_score": t["head_score"], "p_direct": t["p_direct"]})
    return out, data


def align_fields(labels, head, fields):
    """Поле для каждой ячейки — по её собственной подписи, а не по позиции.

    Позиционное сопоставление съезжает на живой странице: часть ячеек скрыта
    CSS, `innerText` отдаёт по ним пустоту, и в строке оказывается 4 ячейки
    против 5 подписей в шапке. Тогда цена читается из чужой ячейки — на прогоне
    это дало 4728 строк в карантине «цена не опубликована» из 4728 найденных.
    Фикстура этот дефект не ловит: без CSS видны все ячейки.

    В каждой ячейке лежит своя мобильная подпись («Регион», «Стоимость (₽) с
    НДС») — она и есть имя колонки. Идём по шапке указателем: ячейка с подписью
    подтягивает указатель к своей колонке, ячейка без подписи забирает текущую.
    Порядок и там и там — DOM'овский, поэтому указатель только растёт."""
    out, p = [], 0
    for lb in labels:
        if lb:
            hit = next((i for i in range(p, len(head)) if same_label(lb, head[i])), None)
            if hit is None:                      # подписи нет в шапке — своё поле
                out.append(col_field(lb))
                continue
            p = hit
        out.append(fields[p] if p < len(fields) else None)
        p += 1
    return out


def norm_money(s):
    """Цена к сравнимому виду: «1 123 786,70 Руб» → «1123786.70»."""
    t = re.sub(r"[^\d.,]", "", (s or "")).replace(",", ".")
    m = re.search(r"\d+(?:\.\d{1,2})?", t)
    return m.group(0) if m else ""


def price_in_page(price, flat, raw):
    """§3.3: цена обязана быть на странице. Сравнение нормализованное.

    Прежняя проверка `str(int(price)) in flat` для трёх- и четырёхзначных чисел
    срабатывала случайно: «564» находится внутри «1564». Таких цен у Континенталя
    409 из 524. Поэтому короткие числа требуют рублёвого признака рядом."""
    p = f"{price:.2f}".rstrip("0").rstrip(".")
    whole = p.split(".")[0]
    if len(whole) >= 4:
        return norm_money(raw).startswith(whole) or whole in flat
    return bool(RUB_HINT.search(raw or "")) and whole in flat


def quarantine(inn, supplier, url, why, name="", price="", extra=""):
    """Строка, не поехавшая в выгрузку. Молча не исчезает ни одна: §6.6."""
    QUAR.append({"ИНН": inn, "Поставщик": supplier, "URL": url, "Причина": why,
                 "Наименование": name[:120], "Цена": price, "Строка": extra[:200]})
    QSTAT[why] += 1


def row_to_item(cells, fields, section, url, scity, inn, supplier, flat, has_head,
                attrs=None):
    """Строка таблицы → позиция каталога, детерминированно. Модель не нужна.

    Возвращает позицию либо None, если строка ушла в карантин."""
    raw = " | ".join(cells)
    if not has_head:
        quarantine(inn, supplier, url, Q_NOHEAD, extra=raw)
        return None
    get = lambda f: next((cells[i].strip() for i, x in enumerate(fields)
                          if x == f and i < len(cells)), "")
    price_raw = get("price")
    price = to_price(norm_money(price_raw))
    if not price or not price_in_page(price, flat, price_raw):
        quarantine(inn, supplier, url, Q_NOPRICE, name=get("name"),
                   price=price_raw, extra=raw)
        return None
    mark = get("mark").strip("-").strip()
    size = build_size(cells, fields)
    surface = get("surface").strip("-").strip()
    country = get("country").strip("-").strip()
    # §2.2: город берём из data-store — там полное имя. В ячейке стоит «ЕКБ», в
    # атрибуте «Екатеринбург». Это снимает нормализацию городов у источника:
    # cities_of дальше разбирает полные имена, а не угадывает сокращения. Сам
    # cities_of не трогаем — он работает и на других поставщиках.
    a = attrs or {}
    city = (a.get("store") or "").strip() or get("city").strip("-").strip() or scity
    # §3.2. Есть колонка имени — берём дословно. Нет — собираем из h1, марки и
    # размера и помечаем ИмяСобрано. Нет h1 — собирать не из чего, карантин.
    name, built = get("name"), ""
    if not name:
        # Страну снимаем с заголовка и кладём в своё поле, если колонка её не
        # дала. Только здесь: у имён с сайта страны в имени нет, и правило их
        # даже не касается.
        section, h1c = split_country(section)
        if h1c and not country:
            country = h1c
        if not section:
            quarantine(inn, supplier, url, Q_NONAME, price=price_raw, extra=raw)
            return None
        # h1 у Континенталя часто уже несёт марку («Круг нержавеющий 20Х23Н18»),
        # и дословное h1 + Марка + Размер давало «…20Х23Н18 20Х23Н18 16».
        # Повтор не добавляет ничего для поиска, только мешает, поэтому марка
        # дописывается, лишь если её в разделе ещё нет. Состав источников тот
        # же, что в §3.2, — не дублируется только уже сказанное.
        parts = [section]
        if mark and norm_label(mark) not in norm_label(section):
            parts.append(mark)
        parts.append(size)
        name = " ".join(x for x in parts if x)
        built = "да"
    elif norm_label(name) not in flat:
        # §3.3, зеркально цене: имя с сайта обязано быть в тексте страницы.
        quarantine(inn, supplier, url, Q_NAME_UNCONFIRMED, name=name,
                   price=price_raw, extra=raw)
        return None
    return {"name": name[:120], "mark": mark[:40], "size": size[:40],
            "country": country[:30], "city": city[:40], "price": price,
            "unit": section_unit(section, url), "surface": surface[:40],
            "built": built, "weight": weight_kg(a.get("weight")), "url": url}


def collect_grid(page, url, scity, inn, supplier):
    """§3.0 + §3.1: позиции со страницы по шапке таблицы, без модели.

    Пустой список означает «сетки на странице нет» — тогда вызывающий уходит
    на прежние ветки (модель или регулярки)."""
    tables, data = grid_tables(page)
    if not tables:
        return [], 0
    flat = norm_label(page.inner_text("body"))
    out, found = [], 0
    for t in tables:
        has_head = any(f for f in t["fields"])
        for cells, rf, at in zip(t["rows"], t["rowfields"], t["attrs"]):
            found += 1
            it = row_to_item(cells, rf, t["section"], url, scity,
                             inn, supplier, flat, has_head, at)
            if it:
                out.append(it)
    # Счётчики тождества §6.6 живут здесь, а не в вызывающем: найденное и
    # оставленное считает тот, кто их различает.
    GRID_STAT["pages"] += 1
    GRID_STAT["found"] += found
    GRID_STAT["kept"] += len(out)
    PAGE_ROWS[url.rstrip("/")] = max(PAGE_ROWS.get(url.rstrip("/"), 0), found)
    return out, found


def report_unknown_cols():
    """Незнакомые подписи колонок — поимённо, а не числом."""
    if not UNKNOWN_COLS:
        return
    print(f"  колонок с незнакомой подписью: {len(UNKNOWN_COLS)} — игнорированы")
    for label, n in UNKNOWN_COLS.most_common():
        print(f"     «{label}» — {n} раз")


# JS: кандидатное содержимое (таблицы + карточки товара) как чистый текст для модели
GRAB_JS = r"""() => {
  const clean = s => (s||'').replace(/\s+/g,' ').trim();
  const parts = [];
  document.querySelectorAll('table').forEach(t => { const x=clean(t.innerText); if(x&&/\d/.test(x)) parts.push(x); });
  if (parts.join('').length < 200) {
    document.querySelectorAll('[class*=product],[class*=tovar],[class*=item],[class*=price],[class*=catalog] li,tr')
      .forEach(e => { const x=clean(e.innerText); if(x && x.length<220 && /\d{3}/.test(x)) parts.push(x); });
  }
  return parts.join('\n').slice(0, 6000);
}"""


def _parse_items(text):
    """JSON от модели → список позиций. При обрыве — спасаем целые {...}-объекты."""
    try:
        data = json.loads(text)
        items = data.get("items", []) if isinstance(data, dict) else data
        if isinstance(items, list):
            return items
    except Exception:
        pass
    out = []
    for m in re.finditer(r"\{[^{}]*\}", text):     # целиком закрывшиеся объекты
        try:
            o = json.loads(m.group(0))
            if isinstance(o, dict) and "price" in o:
                out.append(o)
        except Exception:
            pass
    return out


def ollama_extract(content, model, timeout=180):
    body = json.dumps({
        "model": model, "stream": False, "format": "json",
        "keep_alive": "15m",                        # держим модель в VRAM (нет холодного старта)
        "options": {"temperature": 0, "num_predict": 4096, "num_ctx": 8192},
        "messages": [{"role": "user", "content": LLM_PROMPT + content[:2200]}],
    }).encode("utf-8")
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read())
        return _parse_items(resp["message"]["content"])
    except Exception as e:
        print(f"     ! LLM: {str(e)[:50]}")
        return []


def ollama_warmup(model):
    """Прогрев: грузим модель в память один раз, чтобы дальше не было холодного старта."""
    try:
        print(f"Прогрев модели {model} (первая загрузка в VRAM, ~10-40 с)...", flush=True)
        ollama_extract("Круг нержавеющий AISI 304 5 СПБ 564,20 РУБ", model, timeout=300)
        print("модель загружена.\n", flush=True)
    except Exception:
        pass


def api_extract(content, model, timeout=120, tries=3):
    """OpenAI-совместимый chat/completions (DeepSeek напрямую или рублёвый посредник)."""
    url = API_BASE + "/chat/completions"
    body = json.dumps({
        "model": model, "stream": False, "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": LLM_PROMPT + content[:6000]}],
    }).encode("utf-8")
    for attempt in range(tries):
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + API_KEY})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                resp = json.loads(r.read())
            u = resp.get("usage") or {}
            USAGE["in"] += u.get("prompt_tokens", 0)
            USAGE["out"] += u.get("completion_tokens", 0)
            USAGE["calls"] += 1
            return _parse_items(resp["choices"][0]["message"]["content"])
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(2 * (attempt + 1) + random.random())
                continue
            USAGE["err"] += 1
            print(f"     ! API {e.code}: {e.read()[:90].decode('utf-8', 'ignore')}")
            return []
        except Exception as e:
            if attempt < tries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            USAGE["err"] += 1
            print(f"     ! API: {str(e)[:60]}")
            return []
    return []


def llm_extract(content, model):
    return api_extract(content, model) if BACKEND == "api" else ollama_extract(content, model)

ENTRY = re.compile(r"катал|katalog|прайс|price|цен|продукц|assortiment|ассортимент|tovar|sortament", re.I)
# «каталожный» сегмент в пути URL — по нему следуем за подкатегориями (их имена без слова «каталог»)
CAT_PATH = re.compile(r"/(catalog|katalog|product|products|tovar|tovary|price|prices|pricelist|"
                      r"assortiment|produkciya|produkty|metalloprokat|sortament|goods|shop|"
                      r"category|kategoriya|razdel)(/|$|-)", re.I)
PROBE = ["/catalog", "/catalog/", "/price", "/prices", "/pricelist", "/price/spb",
         "/katalog", "/product", "/products", "/tovary", "/produkciya", "/assortiment"]
# цена: число 100..5млн, возможно с ₽/руб; НЕ телефон/год/ГОСТ
PRICE_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?|\d{3,7}(?:[.,]\d{1,2})?)"
                      r"\s*(?:₽|руб|р\.|р/|₽/)?", re.I)
RUB_HINT = re.compile(r"₽|руб|р\.\s*/|р/т|/т\b|/м\b|/шт|/кг", re.I)
BAD_NAME = re.compile(r"^\s*(тел|факс|адрес|www|http|©|ГОСТ|ТУ|итого|сумма|корзин|\d[\d\s\-()]*$)", re.I)
UNIT_RE = re.compile(r"(тонн|\bт\b|шт|метр|пог|\bм\b|м²|м2|кг|лист)", re.I)


def city_of(r):
    c = (r.get("Город") or "").strip()
    if c:
        return c
    m = re.search(r"ГОРОД\s+([А-ЯЁ][А-ЯЁ\- ]*?),", r.get("Адреса") or "")
    return m.group(1).strip().title() if m else ""


def fnum(x):
    try:
        return float((x or "0").replace(",", ".") or 0)
    except Exception:
        return 0.0


def norm_base(site):
    s = (site or "").strip()
    return "" if not s else (s if s.startswith("http") else "https://" + s.strip("/ "))


def to_price(s):
    s = s.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        v = float(s)
        return v if 100 <= v <= 5_000_000 else None
    except ValueError:
        return None


def guess_unit(text):
    m = UNIT_RE.search(text)
    if not m:
        return ""
    u = m.group(1).lower()
    return {"т": "тонна", "тонн": "тонна", "шт": "шт", "метр": "метр", "пог": "метр",
            "м": "метр", "м²": "м2", "м2": "м2", "кг": "кг", "лист": "лист"}.get(u, "")


def extract(page, url, dom):
    """Позиции со страницы: строки таблиц + карточки (наименование + цена)."""
    items = page.evaluate(
        """() => {
          const out = [];
          const clean = s => (s||'').replace(/\\s+/g,' ').trim();
          // 1) таблицы
          document.querySelectorAll('table tr').forEach(tr => {
            const cells = [...tr.querySelectorAll('td,th')].map(c=>clean(c.innerText)).filter(Boolean);
            if (cells.length>=2) out.push({t:'row', cells});
          });
          // 2) карточки товара
          document.querySelectorAll('[class*=product],[class*=tovar],[class*=item],[class*=catalog] li,[class*=price]').forEach(e=>{
            const txt = clean(e.innerText);
            if (txt && txt.length<160 && /\\d{3}/.test(txt)) out.push({t:'card', txt});
          });
          return out.slice(0, 4000);
        }"""
    )
    rows = []
    for it in items:
        if it["t"] == "row":
            cells = it["cells"]
            joined = " | ".join(cells)
            # цена — ячейка с ₽/руб (любой диапазон) или «голое» число ≥1000 (не год/ГОСТ)
            prices = []
            for c in cells:
                m = PRICE_RE.search(c)
                if not m:
                    continue
                p = to_price(m.group(1))
                if not p:
                    continue
                if RUB_HINT.search(c):
                    prices.append(p)
                elif p >= 1000 and not (1900 <= p <= 2099) and PRICE_RE.fullmatch(c.strip()):
                    prices.append(p)
            if not prices:
                continue
            name = next((c for c in cells if not PRICE_RE.fullmatch(c.strip())
                         and not BAD_NAME.match(c) and re.search(r"[А-Яа-яA-Za-z]", c)), "")
            if not name:
                continue
            rows.append((name, max(prices), guess_unit(joined), url))
        else:
            txt = it["txt"]
            m = PRICE_RE.search(txt)
            if not m or not RUB_HINT.search(txt):
                continue
            p = to_price(m.group(1))
            if not p:
                continue
            name = txt[:m.start()].strip(" |·-")
            if len(name) < 4 or BAD_NAME.match(name):
                continue
            rows.append((name, p, guess_unit(txt), url))
    return rows


def collect_page(page, url, dom, llm, model, scity, inn="", supplier=""):
    """Позиции со страницы: сетка по шапке (детерминированно), иначе LLM/regex.

    Порядок важен: где есть шапка, модель не нужна и не вызывается — раскладка
    полей однозначна. Ветки модели и регулярок остаются для сайтов без шапки."""
    grid, found = collect_grid(page, url, scity, inn, supplier)
    if found:
        # §3.3: где сетка нашла строки, запасная ветка не запускается — там она
        # может только шуметь. Именно так в выгрузку попали четыре строки с
        # подписями разделов бокового меню вместо имён.
        PAGE_ANY.add(url.rstrip("/"))
        return grid
    out = []
    if llm:
        try:
            content = page.evaluate(GRAB_JS)
        except Exception:
            return out
        if len(content) < 40:
            return out
        flat = re.sub(r"[  ]", "", content)
        # режем на куски по строкам: локальной 7B — мелко (иначе обрыв JSON),
        # облачной — крупно (дешевле по токенам и быстрее)
        step = 5000 if BACKEND == "api" else 1800
        chunks, cur, sz = [], [], 0
        for ln in content.split("\n"):
            cur.append(ln)
            sz += len(ln) + 1
            if sz >= step:
                chunks.append("\n".join(cur))
                cur, sz = [], 0
        if cur:
            chunks.append("\n".join(cur))
        chunks = chunks[:12]                        # предохранитель на страницу
        raw = []
        if BACKEND == "api" and len(chunks) > 1:    # облако — куски параллельно
            with ThreadPoolExecutor(max_workers=4) as ex:
                for res in ex.map(lambda ch: llm_extract(ch, model), chunks):
                    raw += res
        else:
            for ch in chunks:
                raw += llm_extract(ch, model)
        for it in raw:
            price = to_price(str(it.get("price", "")))
            if not price:
                continue
            ip = str(int(price))
            if ip not in flat:                     # валидация: цена реально есть на странице
                continue
            nm = (it.get("name") or "").strip()
            if len(nm) < 3:
                continue
            # Новые поля есть у всех точек записи, иначе DictWriter уронит
            # прогон на первой же строке из чужой ветки (урок «правка задела
            # одну точку записи из двух»).
            out.append({"name": nm[:120], "mark": (it.get("mark") or "").strip()[:40],
                        "size": (it.get("size") or "").strip()[:40],
                        "country": (it.get("country") or "").strip()[:30],
                        "city": (it.get("city") or scity).strip()[:40],
                        "price": price, "unit": (it.get("unit") or "").strip()[:8],
                        "surface": "", "built": "", "weight": "", "url": url})
    else:
        for (nm, pr, unit, u) in extract(page, url, dom):
            out.append({"name": nm[:120], "mark": "", "size": "", "country": "",
                        "city": scity, "price": pr, "unit": unit,
                        "surface": "", "built": "", "weight": "", "url": u})
    out = confirm_names(out, page, url, inn, supplier)
    if out:
        PAGE_ANY.add(url.rstrip("/"))
    return out


def confirm_names(items, page, url, inn, supplier):
    """§3.3 для запасных ветвей: имя обязано быть в тексте страницы.

    В сетке эта проверка стоит внутри row_to_item, а обе запасные ветви её не
    имели — и на прогоне четыре строки уехали в выгрузку с подписями разделов
    бокового меню («Труба нержавеющая сварная круглая» на странице
    шестигранника, цена одна и та же у всех четырёх). Правило одно на все ветви:
    не подтвердилось — карантин с причиной, а не выгрузка и не тишина."""
    GRID_STAT["fallback_found"] += len(items)
    if not items:
        return items
    try:
        flat = norm_label(page.inner_text("body"))
    except Exception:
        GRID_STAT["fallback_kept"] += len(items)
        return items                     # страница уже ушла — не выдумываем
    ok = []
    for it in items:
        if norm_label(it["name"]) in flat:
            ok.append(it)
        else:
            quarantine(inn, supplier, it.get("url") or url, Q_NAME_UNCONFIRMED,
                       name=it["name"], price=f"{it['price']:.2f}")
    GRID_STAT["fallback_kept"] += len(ok)
    return ok


def crawl_supplier(page, r, max_pages, llm=False, model="qwen2.5:7b"):
    inn = (r.get("ИНН") or "").strip()
    name = r.get("Название", "")
    city = city_of(r)
    base = norm_base(r.get("Сайт"))
    if not base:
        return []
    dom = V.site_dom(base)
    try:
        page.goto(base, wait_until="domcontentloaded", timeout=30000)
        wait_for_grid(page, base)
    except Exception as e:
        print(f"   {inn} недоступен: {str(e)[:40]}")
        return []
    # точки входа: ссылки-каталоги на главной + типовые пути
    hrefs = page.eval_on_selector_all("a[href]", "els=>els.map(a=>({h:a.href,t:a.innerText}))")
    entries = []
    for x in hrefs:
        h = x["h"].split("#")[0]
        if V.site_dom(h) != dom:
            continue
        path = urllib.parse.urlsplit(h).path
        if ENTRY.search((x["t"] or "") + " " + h) or CAT_PATH.search(path):
            entries.append(h)
    entries += [urllib.parse.urljoin(base + "/", p.lstrip("/")) for p in PROBE]
    # Сид товарных страниц идёт ПЕРВЫМ. Обход ограничен --max-pages, а очередь у
    # Континенталя переваливает за 1600 адресов — туда попадают фильтры,
    # сортировки и разбивка по страницам. При лимите 90 открывалось 90 адресов
    # из 1600, и какие именно, решал порядок обхода: два прогона подряд дали
    # 4416 и 4936 строк, причём в первом шесть товарных страниц не открылись
    # вовсе. Адреса, на которых товар уже находился, знать заранее дешевле, чем
    # каждый раз надеяться до них дойти.
    seed = SEED.get(inn, [])
    seen, queue = {base}, []
    for u in seed + entries:
        if u not in seen:
            seen.add(u)
            queue.append(u)
    if seed:
        print(f"   сид: {len(seed)} адресов в начало очереди")
    items, visited = {}, 0

    def add(page_items):
        for it in page_items:
            # url в ключе НЕТ. Он туда попал в ТЗ 0806 §3.4, чтобы колонка URL
            # означала место находки, — цель верная, средство нет: адрес не
            # признак товара. Родительский и дочерний разделы каталога
            # перечисляют один и тот же товар, и каждая такая перекличка давала
            # лишнюю строку: 9204 строки на 4117 позиций, одна труба с десяти
            # адресов. Она же делала прогон невоспроизводимым — набор позиций
            # в двух прогонах совпадал до единицы, а число строк плясало.
            #
            # Поверхность в ключе по §3.0: зеркальная, матовая и шлифованная
            # различаются только ею, а цены у них разные — без неё на
            # truba_svarnaya_kruglaya_201 шесть строк схлопнулись бы молча.
            k = (it["name"], it["mark"], it["size"], it["city"], it["price"],
                 it.get("surface", ""))
            old = items.get(k)
            items[k] = it if old is None else merge_item(old, it)

    add(collect_page(page, base, dom, llm, model, city, inn, name))
    while queue and visited < max_pages:
        u = queue.pop(0)
        visited += 1
        try:
            page.goto(u, wait_until="domcontentloaded", timeout=30000)
            wait_for_grid(page, u)
        except Exception:
            print(f"    [{visited}] {u.split('/')[-1][:30]:32} — недоступна", flush=True)
            continue
        before = len(items)
        add(collect_page(page, u, dom, llm, model, city, inn, name))
        print(f"    [{visited}/оч.{len(queue)}] {u.split('/')[-1][:30]:32} "
              f"+{len(items)-before:<3} (всего {len(items)})", flush=True)
        # добор подкатегорий: ссылки под каталожным путём или с каталог-сегментом
        # (имена подкатегорий — «Арматура», «Труба» — без слова «каталог», поэтому идём по пути)
        cur_path = urllib.parse.urlsplit(u).path.rstrip("/")
        try:
            kids = page.eval_on_selector_all("a[href]", "els=>els.map(a=>({h:a.href,t:a.innerText}))")
            for x in kids:
                h = x["h"].split("#")[0]
                if h in seen or V.site_dom(h) != dom:
                    continue
                hp = urllib.parse.urlsplit(h).path
                under = cur_path and hp.startswith(cur_path + "/")
                if CAT_PATH.search(hp) or under or ENTRY.search((x["t"] or "") + " " + h):
                    seen.add(h)
                    queue.append(h)
        except Exception:
            pass
        time.sleep(random.uniform(0.6, 1.4))
    out = []
    for it in items.values():
        out.append({"ИНН": inn, "Поставщик": name, "ГородПоставщика": city, "Сайт": base,
                    "Наименование": it["name"], "Марка": it["mark"], "Размер": it["size"],
                    "Страна": it["country"], "ГородСклада": it["city"],
                    "Цена": f"{it['price']:.2f}", "Ед": it["unit"],
                    "Поверхность": it.get("surface", ""),
                    "ИмяСобрано": it.get("built", ""),
                    "Вес1м": it.get("weight", ""), "URL": it["url"]})
    return out


def pick(args):
    rows = list(csv.DictReader(io.open(BAZA / "postavshiki_master.csv", encoding="utf-8-sig"),
                               delimiter=";"))
    supp = [r for r in rows if (r.get("Вердикт") or "").strip().lower() == "поставщик"
            and city_of(r).lower() in TARGET and (r.get("Сайт") or "").strip()]
    if args.inn:
        want = set(args.inn)
        return [r for r in supp if (r.get("ИНН") or "").strip() in want]
    supp.sort(key=lambda r: -fnum(r.get("Выручка, млн")))
    return supp[:args.limit] if args.limit else supp


COLS = ["ИНН", "Поставщик", "ГородПоставщика", "Сайт", "Наименование", "Марка",
        "Размер", "Страна", "ГородСклада", "Цена", "Ед", "Поверхность",
        "ИмяСобрано", "Вес1м", "URL"]
QCOLS = ["ИНН", "Поставщик", "URL", "Причина", "Наименование", "Цена", "Строка"]
QUAR_CSV = BAZA / "catalog_quarantine.csv"
GRID_STAT = Counter()


def write_out(items, supplied):
    """§3.5: писать слиянием по ИНН, а не затирать файл.

    Прежний писатель открывал OUT_CSV в режиме «w» и кладл только поставщиков
    запуска, поэтому `--inn 9722026269` уносил всех остальных. Теперь строки
    прогнанных ИНН заменяются, чужие остаются на месте. Перед записью — копия
    с датой: файл собирается часами, потерять его дороже, чем хранить .bak."""
    inns = {(r.get("ИНН") or "").strip() for r in supplied}
    old = []
    if OUT_CSV.exists():
        old = list(csv.DictReader(io.open(OUT_CSV, encoding="utf-8-sig"), delimiter=";"))
        stamp = time.strftime("%m%d")
        bak = OUT_CSV.with_suffix(f".csv.bak{stamp}")
        if not bak.exists():
            io.open(bak, "w", encoding="utf-8-sig", newline="").write(
                io.open(OUT_CSV, encoding="utf-8-sig").read())
            print(f"копия прежнего файла: {bak.name}")
    keep = [r for r in old if (r.get("ИНН") or "").strip() not in inns]
    print(f"слияние: своих {len(items)}, чужих сохранено {len(keep)} "
          f"(поставщиков в прогоне {len(inns)})")
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS, delimiter=";", restval="",
                           extrasaction="ignore")
        w.writeheader()
        w.writerows(keep + items)
    with io.open(QUAR_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=QCOLS, delimiter=";", restval="")
        w.writeheader()
        w.writerows(QUAR)


def report_run():
    """§6.6: тождество и разбивка карантина. Без него потеря не видна."""
    g_found, g_kept = GRID_STAT["found"], GRID_STAT["kept"]
    f_found, f_kept = GRID_STAT["fallback_found"], GRID_STAT["fallback_kept"]
    found, kept = g_found + f_found, g_kept + f_kept
    print(f"\nсетка по шапке: страниц {GRID_STAT['pages']}, строк найдено {g_found}, "
          f"в выгрузку {g_kept}")
    print(f"запасная ветка: строк найдено {f_found}, в выгрузку {f_kept}")
    print(f"  тождество §6.6: найдено {found} = выгрузка {kept} + карантин {len(QUAR)}"
          f"  →  {'СХОДИТСЯ' if found == kept + len(QUAR) else 'НЕ СХОДИТСЯ'}")
    if QSTAT:
        print(f"  карантин по причинам ({len(QUAR)} строк)  →  {QUAR_CSV.name}")
        for why, n in QSTAT.most_common():
            print(f"     {why:34} {n}")
    report_unknown_cols()
    report_conflicts()
    # §3.6: страницы без сетки — поимённо. Тихо провалиться в запасную ветку
    # они больше не могут: именно так терялись 118 строк на 11 страницах.
    print(f"\n§3.6 страниц, где сетка не появилась за {GRID_WAIT_MS} мс: {len(NO_GRID)}")
    for u in NO_GRID[:20]:
        print(f"     {u}")
    if len(NO_GRID) > 20:
        print(f"     …и ещё {len(NO_GRID) - 20}")
    report_fixture_gap()


def report_fixture_gap():
    """§6.12: по каждой странице с фикстурой прогон даёт не меньше строк.

    Больше — не ошибка: фикстура снята в конкретный момент, товар мог
    прибавиться. Меньше — недобор, и его печатаем по имени страницы с числом,
    а не сводкой в процентах."""
    snap = BAZA.parent / "fixtures" / "kontinental" / "structure.jsonl"
    if not snap.exists():
        return
    want = {}
    for line in io.open(snap, encoding="utf-8"):
        try:
            d = json.loads(line)
        except Exception:
            continue
        want[d["url"].rstrip("/")] = (d["slug"],
                                      sum(len(t["rows"]) for t in d.get("tables", [])))
    short, ok, more = [], 0, 0
    for u, (slug, n) in sorted(want.items()):
        got = PAGE_ROWS.get(u, 0)
        if got < n:
            short.append((slug, n, got))
        elif got > n:
            more += 1
        else:
            ok += 1
    print(f"\n§6.12 сверка с фикстурами: страниц {len(want)}, "
          f"совпало {ok}, больше фикстуры {more}, НЕДОБОР {len(short)}")
    for slug, n, got in sorted(short, key=lambda x: x[2] - x[1]):
        print(f"     {slug:52} фикстура {n:4}  прогон {got:4}  потеря {n - got}")
    if short:
        print(f"     всего потеряно строк: {sum(n - g for _, n, g in short)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", nargs="*", default=[])
    ap.add_argument("--limit", type=int, default=0)
    # 300, а не 90: сид занимает 89 адресов, остаток идёт на поиск новых
    # разделов. Совсем лимит не убираем — это предохранитель от бесконечного
    # обхода на чужом сайте.
    ap.add_argument("--max-pages", type=int, default=300, help="страниц на поставщика")
    ap.add_argument("--llm", action="store_true", help="умное извлечение (LLM вместо regex)")
    ap.add_argument("--api", action="store_true",
                    help="облачная модель (DeepSeek/посредник) вместо локального Ollama")
    ap.add_argument("--model", default="", help="модель (по умолчанию deepseek-chat или qwen2.5:7b)")
    ap.add_argument("--headful", action="store_true")
    args = ap.parse_args()

    global BACKEND
    if args.api:
        args.llm = True
        BACKEND = "api"
        if not API_KEY:
            print("Нет ключа. Задай переменную окружения:\n"
                  '  setx DEEPSEEK_API_KEY "sk-..."   (потом открой новый терминал)\n'
                  '  или LLM_API_KEY + LLM_BASE_URL для посредника')
            return
    model = args.model or ("deepseek-chat" if BACKEND == "api" else "qwen2.5:7b")

    rows = pick(args)
    SEED.update(load_seed())
    mode = f"LLM/{'облако ' + API_BASE if BACKEND == 'api' else 'Ollama'} ({model})" \
        if args.llm else "regex"
    print(f"Поставщиков к обходу: {len(rows)}  режим: {mode}\n")
    if args.llm and BACKEND == "ollama":
        ollama_warmup(model)
    all_items = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        ctx = browser.new_context(user_agent=V.UA, locale="ru-RU",
                                  viewport={"width": 1400, "height": 950})
        page = ctx.new_page()
        for i, r in enumerate(rows, 1):
            items = crawl_supplier(page, r, args.max_pages, llm=args.llm, model=model)
            all_items += items
            print(f"[{i}/{len(rows)}] {(r.get('Название') or '')[:30]:32} +{len(items):<5} "
                  f"(всего {len(all_items)})", flush=True)
            time.sleep(random.uniform(1.5, 3.0))
        browser.close()

    write_out(all_items, [r for r in rows])
    print(f"\nВсего позиций: {len(all_items)}  →  {OUT_CSV}")
    report_run()
    # Сид пополняем адресами, где товар нашёлся: PAGE_ROWS ведёт счёт по
    # страницам, а из карантина строки тоже считаются найденными — адрес отдал
    # товар, даже если цена не опубликована.
    for r in rows:
        inn = (r.get("ИНН") or "").strip()
        if inn:
            save_seed(inn, set(PAGE_ANY))
    if BACKEND == "api" and USAGE["calls"]:
        cost = USAGE["in"] / 1e6 * PRICE_IN + USAGE["out"] / 1e6 * PRICE_OUT
        print(f"API: запросов {USAGE['calls']} (ошибок {USAGE['err']}), "
              f"токенов {USAGE['in']}+{USAGE['out']} ≈ ${cost:.3f}")


if __name__ == "__main__":
    main()
