# -*- coding: utf-8 -*-
"""Добор сайтов через локальный SearXNG.

Для компаний, у которых в 2ГИС не указан сайт, ищем родной домен в поиске
(Яндекс + Гугл через SearXNG), отсеиваем агрегаторы/справочники/соцсети,
пишем найденный URL в колонку «Сайт» и оставляем аудит-след в «Сайт: добор».

Сайты потом подхватит уже готовый классификатор сайта в voronka.py.

Запуск (сначала подними SearXNG — см. searxng-setup.md):
    py -3 dobor_saitov.py voronka_санкт-петербург.csv spb-sdoborom.csv

Сначала прогони ТЕСТ на 10 строках: поставь MAX_ROWS = 10 ниже, проверь
аудит-XLSX глазами, потом MAX_ROWS = 0 (все) и полный прогон.
"""
import csv
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- настройки
SEARX = "http://localhost:8888/search"   # адрес локального SearXNG
ENGINES = "yandex,duckduckgo,google"     # duckduckgo вытаскивает родные сайты; bing на кириллице шумит — не берём
DELAY = (3.0, 7.0)                        # пауза между запросами, сек (не частим — капча)
TIMEOUT = 25                             # таймаут запроса, сек
MAX_ROWS = 0                             # 0 = обрабатывать все подходящие; 10 = тестовый прогон
QUERY_SUFFIX = ""                        # можно добавить " металлопрокат", если хочется сузить
# добираем сайт только для этих вердиктов (там классификатор сайта влияет на исход).
# поставь TARGET_VERDICTS = () — и будет добор ВСЕХ строк без сайта (включая «реестр»/«не то»).
TARGET_VERDICTS = ("поставщик", "кандидат", "перекуп?", "обработка", "реестр: не подтверждён")

# домены-агрегаторы / справочники / соцсети / отраслевые порталы — это НЕ сайт компании
STOP = (
    # карточки юрлиц / реестры-справочники
    "2gis", "rusprofile", "list-org", "list.org", "zachestnyibiznes", "sbis.ru",
    "audit-it", "bo.nalog", "nalog.gov", "nalog.ru", "checko", "ofcheck",
    "rbc.ru", "b2b.house", "testfirm", "e-disclosure", "disclosure.", "kartoteka",
    "seldon", "casebook", "kontragent", "k-agent", "vipiska", "egrul", "ogrn",
    "damia", "unirate24", "spark-interfax", "sparkinterfax", "kontur.ru",
    "focus.kontur", "of-company", "companies.", "company.ru", "rusbase",
    "sudact", "clarity", "reglament", "gto.ru", "sravni", "list-org.com",
    "synapsenet", "prima-inform", "prima-inform", "datanewton", "comfex",
    "vbr.ru", "qoovee", "openweb.ru", "spark-marketing", "outofpocket",
    "find-org", "tbank.ru", "che-cko", "vbankcenter", "jsprav", "bbnt.ru",
    "1prime", "birweb", "e-ecolog", "1cont", "promynvest", "sensus.kz",
    "заводы.рф", "profses", "1cont.ru", "e-ecolog.ru",
    # каталоги / доски / отзывы / карты
    "e-metall", "emetall", "23met", "metaltorg", "metalinfo", "metalloprokat.ru",
    "metall100", "metprom", "pulscen", "tiu.ru", "satom", "blizko", "flamp",
    "yell", "all.biz", "prom.ua", "gde.ru", "cataloxy", "orgpage", "spravka",
    "promportal", "supl.biz", "optlist", "regtorg", "trade.su", "tovaroved",
    "propartner", "b2b-russia", "prombaza", "deritask", "postavshhiki", "opt-union",
    # тендерные / закупочные площадки — тоже не родной сайт
    "b2b-center", "b2b_center", "roseltorg", "sberbank-ast", "rts-tender",
    "zakupki", "tender", "etpgpb", "fabrikant", "onlinecontract", "gazprombank",
    "b2bpoisk", "b2b-poisk", "pulscen", "flagma", "blizko", "regtorg",
    "zoon", "otzovik", "irecommend", "regmarkets", "bizly", "bizmall", "gorodrabot",
    "spravker", "spr.ru", "yp.ru", "metaprom", "metal4u", "postavshikov", "spravka-region",
    "mpcforum", "metmol", "metallolom", "blizko.ru", "rukompas", "orgpage.ru",
    "cian", "domclick", "domofond", "sob.ru", "bn.ru", "n1.ru", "mirkvartir",
    "avaho", "move.ru", "restate", "novostroy", "emls", "gdeetotdom", "kvadroom",
    "irr.ru", "farpost", "unibo", "2rus", "rugion", "spb.jsprav",
    "ya.ru", "yandex.", "google.", "mail.ru", "vk.com", "ok.ru", "facebook",
    "instagram", "youtube", "t.me", "telegram", "wikipedia", "wikimapia",
    "hh.ru", "rabota", "avito", "youla", "drom", "gismeteo", "map.", "maps.",
    # отзовики о работодателях / вакансии
    "dreamjob", "pravda-sotrudnikov", "orabote", "antijob", "zarplata", "gorodrabot",
    "otzyvru", "otzyvyru", "grabote", "jobfilter", "careerjet", "rjob",
    # финансы / бухгалтерия / банки
    "banki.ru", "bankiros", "klerk", "glavkniga", "buhonline", "buh.ru", "nalog-nalog",
    "audit-it", "1cbit", "moedelo", "kontur.", "tinkoff", "sberbank",
    # госреестры / gov / новости-энциклопедии
    "gov.ru", "gosuslugi", "rkn.", "pd.rkn", "gks.ru", "fedstat", "consultant",
    "garant.ru", "pravo.gov", "dic.academic", "bigenc", "ria.ru", "tass",
)

# маркеры в ПУТИ URL — так справочники выдают карточку компании; у родного сайта их нет
PATH_MARK = ("/organization", "/organizations", "/company/", "/companies/", "/id/",
             "/firm/", "/kontragent", "/counterparty", "/egrul", "/inn/", "/ogrn",
             "/card/", "/orgs/", "/rekvizit", "/requisites", "/profile/", "/fl/",
             "/vacan", "/review", "/otzyv", "/rabota", "/job", "/reviews")


def nrm(s):
    return re.sub(r"[^А-ЯA-Z0-9]", "", (s or "").upper().replace("Ё", "Е"))


_TR = {"А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Е": "E", "Ж": "ZH",
       "З": "Z", "И": "I", "Й": "I", "К": "K", "Л": "L", "М": "M", "Н": "N",
       "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "У": "U", "Ф": "F",
       "Х": "H", "Ц": "C", "Ч": "CH", "Ш": "SH", "Щ": "SCH", "Ъ": "", "Ы": "Y",
       "Ь": "", "Э": "E", "Ю": "U", "Я": "YA"}


def translit(s):
    """Грубая кириллица→латиница, чтобы сверять имя с латинским доменом."""
    return "".join(_TR.get(ch, ch) for ch in (s or "").upper().replace("Ё", "Е"))


def clean_name(s):
    """Убираем орг-форму и кавычки, чтобы поиск не спотыкался."""
    s = (s or "")
    s = re.sub(r'[«»"\'`]', " ", s)
    s = re.sub(r"\b(ООО|ОАО|ЗАО|ПАО|АО|ИП|ТД|ПКФ|НПО|НПП|ТПК|ГК)\b", " ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def domain(url):
    try:
        d = urllib.parse.urlparse(url).netloc.lower()
        return d[4:] if d.startswith("www.") else d
    except Exception:
        return ""


# выученные агрегаторы — постоянный список, копится между прогонами (self-learning)
LEARNED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baza",
                            "aggregators_learned.txt")
_LEARNED = set()


def load_learned():
    try:
        with open(LEARNED_FILE, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip().lower()
                if s and not s.startswith("#"):
                    _LEARNED.add(s)
    except FileNotFoundError:
        pass


def learn(domains):
    """Добавить домены в постоянный список агрегаторов. Возвращает число новых."""
    new = {x for x in domains if x and not any(s in x for s in _LEARNED) and x not in _LEARNED}
    if not new:
        return 0
    _LEARNED.update(new)
    try:
        os.makedirs(os.path.dirname(LEARNED_FILE), exist_ok=True)
        with open(LEARNED_FILE, "a", encoding="utf-8") as fh:
            for x in sorted(new):
                fh.write(x + "\n")
    except Exception:
        pass
    return len(new)


def is_aggregator(url):
    """True, если это справочник/агрегатор — по домену, пути-маркеру ИЛИ выученному списку."""
    d = domain(url)
    if not d or any(s in d for s in STOP) or any(s in d for s in _LEARNED):
        return True
    path = urllib.parse.urlparse(url).path.lower()
    return any(m in path for m in PATH_MARK)


def root_url(url):
    """Схлопываем найденный адрес к главной сайта — она показательнее для классификатора."""
    p = urllib.parse.urlparse(url)
    scheme = p.scheme or "https"
    return f"{scheme}://{p.netloc}/"


def searx(query):
    """Один запрос в SearXNG → список результатов (или [] при ошибке)."""
    params = urllib.parse.urlencode({
        "q": query, "format": "json", "engines": ENGINES,
        "language": "ru-RU", "safesearch": "0",
    })
    req = urllib.request.Request(
        f"{SEARX}?{params}",
        headers={"User-Agent": "Mozilla/5.0 (dobor-saitov)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return data.get("results") or []
    except Exception as e:
        print(f"    ! ошибка запроса: {e}")
        return []


# общие слова отрасли — их совпадение НЕ делает уверенность высокой (их у всех полно)
GENERIC = {"МЕТАЛЛ", "МЕТАЛЛОПРОКАТ", "ПРОКАТ", "СТАЛЬ", "СЕРВИС", "ТОРГ", "ТОРГОВ",
           "ГРУПП", "КОМПАНИЯ", "КОМПАНИ", "ТРЕЙД", "ТРЕЙДИНГ", "СНАБ", "ПРОМ",
           "ЗАВОД", "МЕТАЛЛОБАЗА", "МЕТАЛЛОТОРГ", "МЕТАЛЛСЕРВИС"}


def pick(results, name):
    """Выбираем родной домен компании. Возвращаем (url, заголовок, уверенность).

    «Высокая» = в заголовке/урле совпал ОТЛИЧИТЕЛЬНЫЙ токен имени (не общее
    отраслевое слово). Иначе берём первый не-агрегатор, но помечаем «сверить».
    """
    parts = [nrm(t) for t in re.split(r"[^А-Яа-яA-Za-z0-9]+", clean_name(name))]
    dom_toks = [t for t in parts if len(t) >= 3 and t not in GENERIC]  # для домена: и 3-буквенные
    toks = [t for t in parts if len(t) >= 4]                            # для заголовка: только ≥4
    distinctive = [t for t in toks if t not in GENERIC]

    # выкидываем агрегаторы (по домену и по пути), остаются кандидаты в родной сайт
    survivors = [r for r in results if (r.get("url") or "") and not is_aggregator(r["url"])]
    if not survivors:
        return "", "", ""

    def in_domain(r):
        """Имя компании сидит в самом домене (прямо или транслитом) — родной сайт."""
        dom = nrm(domain(r.get("url") or ""))  # только домен
        for t in dom_toks:
            if t in dom or translit(t) in dom:  # РТС в ртсспб.рф; РЕГИОНСТАЛЬ в regionstal
                return True
        return False

    def in_title(r):
        """Имя совпало в заголовке/урле (может быть переводной домен) — надо сверить."""
        blob = nrm((r.get("title") or "") + " " + (r.get("url") or ""))
        m = [t for t in toks if t in blob]
        md = [t for t in m if t in distinctive]
        return bool(md) or (not distinctive and len(m) >= 2) or (len(toks) == 1 and m)

    # высокая — имя в домене: доверяем
    for r in survivors:
        if in_domain(r):
            return root_url(r["url"]), r.get("title") or "", "высокая"
    # средняя — имя только в заголовке: берём, но помечаем «сверить»
    for r in survivors:
        if in_title(r):
            return root_url(r["url"]), r.get("title") or "", "средняя — сверить"
    # имя не подтвердилось нигде → НЕ пишем чужой сайт (пусто честнее)
    return "", "", ""


def _stem(name):
    toks = [t for t in re.split(r"[^А-Яа-яA-Za-z0-9]+", clean_name(name)) if len(t) >= 4]
    return nrm(toks[0]) if toks else nrm(name)


def _identity(r):
    """Идентичность компании: ИНН (одна фирма = один ИНН, даже под разными именами),
    иначе — стем имени. Так «Ижорский трубопрокатный завод» и «ООО ИТПЗ» = одна фирма."""
    inn = (r.get("ИНН") or "").strip()
    return "инн:" + inn if inn else "имя:" + _stem(r.get("Название") or "")


def strip_shared_domains(rows, min_distinct=3):
    """Домен, на который сели ≥min_distinct РАЗНЫХ компаний (по ИНН!) по «средней» —
    это агрегатор/ошибка (родной сайт обычно у одной фирмы). Чистим такие «средние».
    «Высокую» (имя в самом домене) и дубли одной компании (тот же ИНН) не трогаем.
    Возвращает МНОЖЕСТВО убранных доменов (чтобы их можно было выучить)."""
    from collections import defaultdict
    distinct = defaultdict(set)
    for r in rows:
        if r.get("Сайт: добор") in ("высокая", "средняя — сверить"):
            distinct[domain(r.get("Сайт") or "")].add(_identity(r))
    stripped = set()
    for r in rows:
        dom = domain(r.get("Сайт") or "")
        if r.get("Сайт: добор") == "средняя — сверить" and len(distinct[dom]) >= min_distinct:
            stripped.add(dom)
            r["Сайт"] = ""
            r["Сайт: добор"] = "агрегатор (убран)"
    return stripped


def _run_pass(targets):
    """Один проход: для каждой цели ищем и проставляем сайт. Возвращает число найденных."""
    found = 0
    for i, r in enumerate(targets, 1):
        name, city = r.get("Название") or "", r.get("Город") or ""
        q = (clean_name(name) + " " + city + QUERY_SUFFIX).strip()
        url, _title, conf = pick(searx(q), name)
        if url:
            r["Сайт"] = url
            r["Сайт: добор"] = conf
            found += 1
        else:
            r["Сайт: добор"] = "не найдено"
        flag = {"высокая": "OK", "не найдено": "—"}.get(conf, "?")
        print(f"  [{i}/{len(targets)}] {flag:3} {name[:38]:38} -> {url or '(пусто)'}")
        if i < len(targets):
            time.sleep(random.uniform(*DELAY))
    return found


def main():
    argv = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if len(argv) < 2:
        print("usage: py -3 dobor_saitov.py <вход.csv> <выход.csv> [--loop]")
        sys.exit(1)
    src, out = argv[0], argv[1]
    loop = "--loop" in flags
    load_learned()

    with open(src, encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh, delimiter=";")
        cols = rd.fieldnames[:]
        rows = list(rd)
    if "Сайт: добор" not in cols:
        cols.append("Сайт: добор")

    def is_target(r):
        if (r.get("Сайт") or "").strip() or not (r.get("Название") or "").strip():
            return False
        if TARGET_VERDICTS and (r.get("Вердикт") or "") not in TARGET_VERDICTS:
            return False
        if r.get("Сайт: добор") == "не найдено":   # уже искали, пусто — не повторяем
            return False
        return True

    if not searx("металлопрокат"):
        print("SearXNG не отвечает — подними контейнер на localhost:8888 (см. searxng-setup.md)")
        sys.exit(1)

    def save():
        """Промежуточное сохранение: обрыв прогона не теряет уже обработанное."""
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
            w.writeheader()
            for r in rows:
                r.setdefault("Сайт: добор", "")
                w.writerow(r)

    scope = ("вердикты " + "/".join(TARGET_VERDICTS)) if TARGET_VERDICTS else "все без сайта"
    if loop:
        MAX_PASSES = 6
        for p in range(1, MAX_PASSES + 1):
            targets = [r for r in rows if is_target(r)]
            if MAX_ROWS:
                targets = targets[:MAX_ROWS]
            if not targets:
                print("Все цели обработаны.")
                break
            print(f"\n=== Проход {p}/{MAX_PASSES}: {len(targets)} компаний (цель: {scope}) ===")
            found = _run_pass(targets)
            stripped = strip_shared_domains(rows)      # чистим агрегаторы по общему домену
            learned_new = learn(stripped)              # и запоминаем их навсегда
            save()                                     # сразу на диск — обрыв не страшен
            print(f"Проход {p}: найдено {found}, убрано общих доменов {len(stripped)}, "
                  f"новых агрегаторов выучено {learned_new} (сохранено в {out})")
            if found == 0 and learned_new == 0:
                print("Упёрлись — новых сайтов и агрегаторов больше нет.")
                break
    else:
        targets = [r for r in rows if is_target(r)]
        if MAX_ROWS:
            targets = targets[:MAX_ROWS]
        print(f"Всего строк: {len(rows)} | цель добора ({scope}): {len(targets)}"
              + ("  (ТЕСТОВЫЙ прогон, MAX_ROWS)" if MAX_ROWS else ""))
        _run_pass(targets)
        stripped = strip_shared_domains(rows)
        learn(stripped)
        if stripped:
            print(f"Авто-чистка: убрано {len(stripped)} совпадений на общих доменах")

    # обновлённый CSV (в --loop уже сохранялся после каждого прохода — финальный save)
    save()

    # аудит-XLSX по финальному состоянию
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook()
        ws = wb.active
        ws.title = "Добор сайтов"
        head = ["Уверенность", "Вердикт", "Название", "Город", "Найденный сайт", "ИНН"]
        ws.append(head)
        for ci in range(1, len(head) + 1):
            c = ws.cell(1, ci)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F3864")
        for ci, wdt in enumerate([18, 20, 38, 16, 44, 14], 1):
            ws.column_dimensions[chr(64 + ci)].width = wdt
        cf = {"высокая": "C6EFCE", "средняя — сверить": "FFEB9C",
              "не найдено": "F2F2F2", "агрегатор (убран)": "FCE4D6"}
        order = {"высокая": 0, "средняя — сверить": 1, "не найдено": 2, "агрегатор (убран)": 3}
        dob = sorted((r for r in rows if (r.get("Сайт: добор") or "").strip()),
                     key=lambda r: (order.get(r.get("Сайт: добор"), 9), r.get("Название") or ""))
        for r in dob:
            conf = r.get("Сайт: добор")
            site = r.get("Сайт") if conf in ("высокая", "средняя — сверить") else ""
            ws.append([conf, r.get("Вердикт"), r.get("Название"), r.get("Город"), site, r.get("ИНН")])
            ws.cell(ws.max_row, 1).fill = PatternFill("solid", fgColor=cf.get(conf, "FFFFFF"))
        ws.freeze_panes = "A2"
        audit_xlsx = out.rsplit(".", 1)[0] + "-audit.xlsx"
        wb.save(audit_xlsx)
        print(f"Аудит: {audit_xlsx}")
    except ImportError:
        print("(openpyxl не найден — аудит-XLSX пропущен, но CSV готов)")

    from collections import Counter
    dist = Counter(r.get("Сайт: добор") for r in rows if (r.get("Сайт: добор") or "").strip())
    clean = dist.get("высокая", 0) + dist.get("средняя — сверить", 0)
    print(f"Готово: {out}")
    print(f"Чистых сайтов: {clean} (высокая {dist.get('высокая', 0)} + "
          f"средняя {dist.get('средняя — сверить', 0)}) | не найдено {dist.get('не найдено', 0)} | "
          f"агрегаторов убрано {dist.get('агрегатор (убран)', 0)}")


if __name__ == "__main__":
    main()
