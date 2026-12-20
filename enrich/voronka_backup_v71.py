# -*- coding: utf-8 -*-
"""Воронка сбора поставщиков металлопроката. Одна команда на город:

    py -3 voronka.py --city Новосибирск --region Новосибирская

ПОРЯДОК (v5, переписан 20.07.2026 — вердикт считается ОДИН раз, в конце):

  СБОР
    1. 2ГИС: живые точки города (кэш, бренд-агрегация).
    2. Дамп ЕГРЮЛ: действующие юрлица области с профильным ОКВЭД.
  ОБОГАЩЕНИЕ (вердикта ещё нет — только факты)
    3. DaData: ИНН + статус юрлица (мертвецы помечаются).
    4. Скелет 46.72 и ОКВЭД-профиль из дампа (кодов всего / % непрофильных).
    5. Сайт-анализ: сортамент, города, склад, телефоны/почты, близнецы.
  ВЕРДИКТ
    6. Единый расчёт по всем сигналам + ручные метки (labels/<город>.csv).
  ВЫВОД
    7. voronka_<город>.csv + дозапись в baza/postavshiki_master.csv.

Флаги: --no-dadata, --no-sites, --region (без него реестровый поток пропускается).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import enrich_2gis as gis
import enrich_dadata as dd

QUERIES = ["металлопрокат оптом", "оптовая продажа металлопроката", "металлобаза",
           "металлопрокат", "цветной металлопрокат", "нержавеющий металлопрокат",
           "трубы стальные оптом"]
ALIASES = {"СТАЛЕПРОМЫШЛЕННАЯКОМПАНИЯ": "СПК", "МЕЧЕЛСЕРВИС": "МЕЧЕЛ",
           "ТОРГОВЫЙДОМММК": "ТДММК", "ЕВРАЗМАРКЕТ": "ЕВРАЗ", "УРАЛСИБТРЕЙД": "УРАЛСИБМЕТ"}
CORE_JSONL = HERE.parent / "egrul" / "_filter_state" / "core_active_main.jsonl"
MATCHES_JSONL = HERE.parent / "egrul" / "_filter_state" / "matches.jsonl"
OKVED_STATS = HERE.parent / "egrul" / "_okved_state" / "okved_stats.csv"
FINDATA = HERE.parent / "egrul" / "_fin_state" / "findata.csv"
EMETALL_CACHE = HERE / "cache" / "emetall_cache.jsonl"
PROFILE_MAIN = ("46.7", "46.9", "46.6", "24", "25", "38.32", "52.10")
LABELS_DIR = HERE / "labels"
BAZA_DIR = HERE / "baza"
SITE_CACHE = HERE / "cache" / "site_cache.jsonl"
LABELS_DIR.mkdir(exist_ok=True)
BAZA_DIR.mkdir(exist_ok=True)
DIRECTORS_BLACK = BAZA_DIR / "directors_black.csv"

STROY_STOP = ("СТРОЙ", "РЕМОНТ", "1000МЕЛОЧЕЙ", "МАСТЕР", "САНТЕХ", "МЕБЕЛ", "ХОЗТОВАР",
              "ТЕПЛО", "НОВАТОР", "ВОДОПРОВОД", "ЛЕМАНА", "ВЕГОС", "ТЕХНОНИКОЛЬ", "ПЕЧЬ")
RUB_MAP = {"Чёрный металлопрокат": "Ч", "Цветной металлопрокат": "Ц", "Металлоизделия": "И",
           "Складское хранение": "Х", "Металлоконструкции": "К", "Металлообработка": "О",
           "Стройматериалы": "С", "Крепёжные изделия": "Крепёж"}

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
ASSORT_GROUPS = {
    "нержавейка": ("нержаве",), "цветмет": ("алюмин", "медь", "латун", "бронз"),
    "кабель": ("кабель",), "метизы": ("метиз", "крепеж", "крепёж"),
    "драгметаллы": ("драгоценн", "драгмет"), "спецстали": ("спецстал", "жаропрочн"),
    "трубы": ("труба", "трубы"), "чёрный прокат": ("арматур", "швеллер", "балка"),
}
RU_CITIES = ("москва", "санкт-петербург", "новосибирск", "екатеринбург", "казань",
             "нижний новгород", "челябинск", "самара", "омск", "ростов", "уфа", "красноярск",
             "воронеж", "пермь", "волгоград", "краснодар", "саратов", "тюмень", "тольятти",
             "ижевск", "барнаул", "ульяновск", "иркутск", "хабаровск", "ярославль",
             "владивосток", "томск", "оренбург", "кемерово", "новокузнецк", "рязань",
             "астрахань", "пенза", "киров", "липецк", "чебоксары", "калининград", "тула",
             "курск", "улан-удэ", "ставрополь", "магнитогорск", "брянск", "тверь", "белгород", "чита")


def nrm(s):
    return re.sub(r"[^А-ЯA-Z0-9]", "", (s or "").upper().replace("Ё", "Е"))


def brand_of(name, city):
    b = re.sub(r"(ГОРКА|ЗАТОН|%s)$" % nrm(city), "", nrm(name))
    return ALIASES.get(b, b)


def lookup_pref(d, b):
    if b in d:
        return d[b]
    for bb, v in d.items():
        if bb and len(bb) >= 5 and (b.startswith(bb) or bb.startswith(b)):
            return v
    return None


def load_master():
    f = BAZA_DIR / "postavshiki_master.csv"
    if not f.exists():
        return []
    with f.open(encoding="utf-8-sig") as fh:
        return [r for r in csv.DictReader(fh, delimiter=";")]


def brand_context(master):
    cities, site, inn = defaultdict(set), {}, {}
    for r in master:
        b = nrm(r.get("Бренд") or r.get("Название") or "")
        if not b:
            continue
        if r.get("Город"):
            cities[b].add(r["Город"].lower())
        if r.get("Сайт") and b not in site:
            site[b] = r["Сайт"]
        if r.get("ИНН") and b not in inn:
            inn[b] = r["ИНН"]
    return cities, site, inn


# ================== СБОР ==================

def collect_map(city):
    cache = gis.cache_load()
    rid = gis.region_id(city, cache)
    items = {}
    for q in QUERIES:
        first, _ = gis.search(q, rid, 1, cache)
        for it in first["items"]:
            items[it["id"]] = it
        pages = min(5, -(-first["total"] // 10))
        for pg in range(2, pages + 1):
            res, _ = gis.search(q, rid, pg, cache)
            for it in res["items"]:
                items[it["id"]] = it
    print(f"[1/7] 2ГИС: {len(items)} точек, расход ключа {gis.total_spent()}")

    def city_of(it):
        return next((d.get("name") for d in it.get("adm_div") or [] if d.get("type") == "city"), "")

    groups = defaultdict(list)
    for it in items.values():
        if city_of(it).lower() not in ("", city.lower()):
            continue
        name = (it.get("name") or "").split(",")[0].strip()
        groups[name.upper()].append(it)

    rows = []
    for _, lst in groups.items():
        it = lst[0]
        name = (it.get("name") or "").split(",")[0].strip()
        nb = brand_of(name, city)
        if any(x in nb for x in STROY_STOP):
            continue
        rub_names = [r.get("name", "") for r in it.get("rubrics") or []]
        joined = "; ".join(rub_names)
        metal = any(x in joined for x in ("Чёрный металлопрокат", "Цветной металлопрокат",
                                          "Нержавею", "Металлы и металлопрокат"))
        obrab = any(x in joined for x in ("Металлоконструкции", "Металлоизделия", "Металлообработка"))
        if not metal and not obrab:
            continue
        toks = [RUB_MAP.get(r, r[:8]) for r in rub_names[:3]]
        phones, emails, sites2 = gis.contacts_of(it)
        org = it.get("org") or {}
        rows.append({
            "Название": name, "Бренд": nb, "Город": city, "Источник": "карта",
            "_toks": toks, "_metal": metal, "_obrab": obrab and not metal,
            "Точек": len(lst), "Филиалов сети": org.get("branch_count") or "",
            "Адреса": "; ".join(sorted({x.get("address_name", "") for x in lst if x.get("address_name")})[:4]),
            "Рубрики": "; ".join(rub_names[:4]),
            "Сайт": (sites2[0] if sites2 else ""), "Телефоны": ", ".join(phones[:3]),
            "ИНН": "", "Статус": "", "Осн.ОКВЭД": "",
        })
    print(f"      после фильтров: {len(rows)} организаций города")
    return rows


def collect_registry(region, city, known_inns):
    if not region or not MATCHES_JSONL.exists():
        return []
    reg_up = nrm(region)
    seen, rows = set(), []
    with MATCHES_JSONL.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                m = json.loads(line)
            except Exception:
                continue
            if m.get("status") != "действующая":
                continue
            if reg_up not in nrm(m.get("region") or ""):
                continue
            if not (m["okved_where"] == "основной" or (m.get("okved_main") or "").startswith(PROFILE_MAIN)):
                continue
            inn = m.get("inn") or ""
            if not inn or inn in seen or inn in known_inns:
                continue
            seen.add(inn)
            quoted = re.findall(r'"([^"]+)"', m.get("name") or "")
            brand = max(quoted, key=len) if quoted else (m.get("name") or "")
            rows.append({
                "Название": m.get("name") or m.get("full_name") or "", "Бренд": brand_of(brand, city),
                "Город": (m.get("city") or "").title().replace("Г. ", ""), "Источник": "реестр",
                "_toks": [], "_metal": True, "_obrab": False,
                "Точек": "", "Филиалов сети": "", "Адреса": m.get("addr") or "",
                "Рубрики": "", "Сайт": "", "Телефоны": "",
                "ИНН": inn, "Статус": "", "Осн.ОКВЭД": m.get("okved_main") or "",
                "Руководитель": m.get("director") or "",
                "_skelet": m["okved_where"] == "основной",
            })
    print(f"[2/7] Реестр ({region}): {len(rows)} действующих юрлиц (сверх найденных картой)")
    return rows


def collect_emetall(city, known_inns, known_brands):
    """Каталог e-metall.ru: поставщики города. Возвращает (новые строки, инфо по ИНН)."""
    cache = {}
    if EMETALL_CACHE.exists():
        for line in EMETALL_CACHE.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["k"]] = o["v"]
            except Exception:
                pass
    listing_key = "list:" + city.lower()
    slugs = cache.get(listing_key)
    if slugs is None:
        slugs = []
        try:
            u = "https://e-metall.ru/postavshhiki/?city=" + urllib.parse.quote(city)
            html = _fetch(u)
            slugs = list(dict.fromkeys(re.findall(r'href="/postavshhiki/([a-z0-9\-]+)/"', html)))[:60]
        except Exception as e:
            print(f"      e-metall список не отдался: {str(e)[:60]}")
        cache[listing_key] = slugs
        with EMETALL_CACHE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"k": listing_key, "v": slugs}, ensure_ascii=False) + "\n")
    print(f"[3/7] Каталог e-metall: {len(slugs)} карточек по городу")
    new_rows, seen_inns = [], {}
    for i, slug in enumerate(slugs, 1):
        key = "card:" + slug
        if key in cache:
            card = cache[key]
        else:
            try:
                html = _fetch("https://e-metall.ru/postavshhiki/" + slug + "/")
                name_m = re.search(r"<h1[^>]*>([^<]{3,80})</h1>", html)
                inn_m = re.search(r"ИНН[^0-9]{0,20}(\d{10,12})", html)
                phones = list(dict.fromkeys(re.findall(
                    r"(?:\+7|8)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}", html)))[:3]
                card = {"name": (name_m.group(1).strip() if name_m else slug),
                        "inn": inn_m.group(1) if inn_m else "", "phones": phones}
            except Exception as e:
                card = {"err": str(e)[:60]}
            cache[key] = card
            with EMETALL_CACHE.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"k": key, "v": card}, ensure_ascii=False) + "\n")
            time.sleep(random.uniform(15.0, 20.0))
        if i % 15 == 0:
            print(f"      {i}/{len(slugs)}", flush=True)
        if card.get("err"):
            continue
        inn = card.get("inn") or ""
        if inn:
            seen_inns[inn] = card
        nb = brand_of(card["name"], city)
        if (inn and inn in known_inns) or nb in known_brands:
            continue
        new_rows.append({
            "Название": card["name"], "Бренд": nb, "Город": city, "Источник": "каталог",
            "_toks": [], "_metal": True, "_obrab": False,
            "Точек": "", "Филиалов сети": "", "Адреса": "", "Рубрики": "e-metall",
            "Сайт": "", "Телефоны": ", ".join(card.get("phones") or []),
            "ИНН": inn, "Статус": "", "Осн.ОКВЭД": "",
        })
    print(f"      новых организаций из каталога: {len(new_rows)}")
    return new_rows, seen_inns


# ================== ОБОГАЩЕНИЕ ==================

def stage_dadata(rows, city):
    cache = dd.cache_load()
    n_api = 0
    for r in rows:
        if r["ИНН"]:
            key = "i:" + r["ИНН"]
            payload, url = {"query": r["ИНН"], "count": 1}, dd.FIND_URL
        else:
            key = "q:" + dd.norm(r["Название"])
            payload, url = {"query": r["Название"], "count": 8}, dd.SUGGEST_URL
        if key in cache:
            suggs = cache[key]
        else:
            resp = dd.api(url, payload)
            suggs = [dd.compact(s) for s in resp.get("suggestions", [])]
            cache[key] = suggs
            dd.cache_append(key, suggs)
            n_api += 1
            time.sleep(0.1)
        if r["ИНН"]:
            c = suggs[0] if suggs else None
        else:
            c, _ = dd.pick(suggs, city)
        if c:
            r["ИНН"] = c["inn"] or r["ИНН"]
            r["Статус"] = c["status"]
            r["Осн.ОКВЭД"] = c["okved"] or r["Осн.ОКВЭД"]
            if c.get("mgmt"):
                r["Руководитель"] = c["mgmt"]
    print(f"[4/7] DaData: обновлено, api-запросов {n_api}, всего сегодня {dd.spent_today()}")


def stage_dump(rows):
    core = set()
    if CORE_JSONL.exists():
        for line in CORE_JSONL.open(encoding="utf-8"):
            try:
                core.add(json.loads(line)["inn"])
            except Exception:
                pass
    stats = {}
    if OKVED_STATS.exists():
        for line in OKVED_STATS.open(encoding="utf-8"):
            p = line.strip().split(";")
            if len(p) == 5 and p[0]:
                stats[p[0]] = (p[2], p[4])
    for r in rows:
        r["В скелете 46.72"] = "да" if (r["ИНН"] in core or r.get("_skelet")) else ""
        st = stats.get(r["ИНН"])
        if st:
            r["ОКВЭДов"] = st[0]
            r["Непроф.%"] = str(int(float(st[1]) * 100)) if st[1] else ""
        else:
            r.setdefault("ОКВЭДов", "")
            r.setdefault("Непроф.%", "")
    fin = {}
    if not FINDATA.exists():
        dumps = list((HERE.parent / "egrul").glob("data-*-structure-*.zip"))
        fp = HERE.parent / "egrul" / "findata_pass.py"
        if dumps and fp.exists():
            print("      финданные ещё не собраны — запускаю findata_pass (одноразово, несколько минут)...")
            import subprocess
            subprocess.run([sys.executable, str(fp)], cwd=str(HERE.parent / "egrul"))
        else:
            print("      [!] Нет финдампов ФНС в egrul/ — выручка и штат не подключены")
    if FINDATA.exists():
        with FINDATA.open(encoding="utf-8") as fh:
            next(fh, None)
            for line in fh:
                p = line.rstrip("\n").split(";")
                if len(p) >= 4 and p[0]:
                    fin[p[0]] = (p[1], p[3])
    for r in rows:
        fv = fin.get(r["ИНН"])
        if fv:
            try:
                r["Выручка, млн"] = round(float(fv[0]) / 1_000_000, 1) if fv[0] else ""
            except ValueError:
                r["Выручка, млн"] = ""
            r["Штат"] = fv[1]
        else:
            r.setdefault("Выручка, млн", "")
            r.setdefault("Штат", "")
    print(f"[5/7] Дамп: в скелете {sum(1 for r in rows if r['В скелете 46.72'])}, "
          f"ОКВЭД-профиль {sum(1 for r in rows if r.get('ОКВЭДов'))}, "
          f"штат у {sum(1 for r in rows if r.get('Штат'))}, выручка у {sum(1 for r in rows if r.get('Выручка, млн') not in ('', None))}")


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = resp.read(400_000)
    for enc in ("utf-8", "cp1251"):
        try:
            return raw.decode(enc, errors="ignore")
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _text_of(html):
    html = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).lower()


def analyze_site(domain):
    base = domain if domain.startswith("http") else "https://" + domain.strip("/ ")
    try:
        html = _fetch(base)
    except Exception:
        try:
            html = _fetch(base.replace("https://", "http://"))
        except Exception as e2:
            return {"err": str(e2)[:80]}
    pages = [html]
    m = re.search(r'href="([^"]*(?:contact|kontakt|контакт)[^"]*)"', html, re.I)
    if m:
        try:
            pages.append(_fetch(urllib.parse.urljoin(base + "/", m.group(1))))
        except Exception:
            pass
    text = " ".join(_text_of(p) for p in pages)
    raw = " ".join(pages)
    groups = [g for g, keys in ASSORT_GROUPS.items() if any(k in text for k in keys)]
    cities = [c for c in RU_CITIES if c in text]
    phones = list(dict.fromkeys(re.findall(r"(?:\+7|8)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}", raw)))[:4]
    emails = list(dict.fromkeys(re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", raw)))[:3]
    sklad = bool(re.search(r"склад|самовывоз|отгрузка со склада", text))
    h = hashlib.md5(text[:2500].encode()).hexdigest()[:12] if len(text) > 800 else ""
    return {"n_groups": len(groups), "cities": len(cities), "sklad": sklad,
            "phones": phones, "emails": emails, "hash": h}


def stage_sites(rows):
    cache = {}
    if SITE_CACHE.exists():
        for line in SITE_CACHE.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["k"]] = o["v"]
            except Exception:
                pass
    targets = [r for r in rows if r.get("Сайт")]
    print(f"[6/7] Сайт-анализ: {len(targets)} сайтов (в кэше {len(cache)})")
    hashes = {}
    for i, r in enumerate(targets, 1):
        dom = re.sub(r"^https?://|/.*$", "", r["Сайт"].strip().lower())
        if not dom:
            continue
        if dom in cache:
            sig = cache[dom]
        else:
            sig = analyze_site(dom)
            cache[dom] = sig
            with SITE_CACHE.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"k": dom, "v": sig}, ensure_ascii=False) + "\n")
            time.sleep(random.uniform(2.0, 4.0))
        if i % 10 == 0:
            print(f"      {i}/{len(targets)}", flush=True)
        if sig.get("err"):
            r["Сайт: маркер"] = "недоступен"
            continue
        r["Сайт: сортамент"] = sig["n_groups"]
        r["Сайт: городов"] = sig["cities"]
        r["Сайт: склад"] = "да" if sig["sklad"] else ""
        if sig["phones"] and not r.get("Телефоны"):
            r["Телефоны"] = ", ".join(sig["phones"])
        if sig["emails"]:
            r["E-mail (сайт)"] = ", ".join(sig["emails"])
        h = sig.get("hash")
        if h in hashes:
            r["Сайт: маркер"] = f"близнец: {hashes[h]}"
        elif h:
            hashes[h] = r["Название"]


# ================== ВЕРДИКТ (один раз, по всем сигналам) ==================

def load_black_directors():
    d = {}
    if DIRECTORS_BLACK.exists():
        with DIRECTORS_BLACK.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Руководитель":
                    d[nrm(rr[0])] = rr[1]
    return d


def stage_verdict(rows, labels, b_cities, b_site, glob_labels=None):
    glob_labels = glob_labels or {}
    black_dirs = load_black_directors()
    # тёзки по нормализованному имени
    name_cnt = Counter(nrm(r["Название"]) for r in rows)
    map_brands = {r["Бренд"] for r in rows if r["Источник"] == "карта"}
    for r in rows:
        toks = r.get("_toks") or []
        first = toks[0] if toks else ""
        second = toks[1] if len(toks) > 1 else ""
        nb = r["Бренд"]
        lname = r["Название"].lower()
        pts = r["Точек"] if isinstance(r["Точек"], int) else 0
        net_cities = lookup_pref(b_cities, nb) or set()
        try:
            branch = int(r["Филиалов сети"] or 0)
        except (ValueError, TypeError):
            branch = 0
        has_net = len(net_cities) >= 3 or branch >= 5
        site = r.get("Сайт") or lookup_pref(b_site, nb) or ""
        if site and not r.get("Сайт"):
            r["Сайт"] = site
        try:
            n_ok, share = int(r.get("ОКВЭДов") or 0), int(r.get("Непроф.%") or 0)
        except (ValueError, TypeError):
            n_ok, share = 0, 0
        musor = n_ok > 15 and share > 50
        vitrina = (r.get("Сайт: сортамент") or 0) >= 5 and (r.get("Сайт: городов") or 0) >= 8 \
            and not r.get("Сайт: склад") \
            and not (r.get("В скелете 46.72") and "близнец" not in (r.get("Сайт: маркер") or ""))
        why = []

        r["Тёзок"] = name_cnt[nrm(r["Название"])] if name_cnt[nrm(r["Название"])] > 1 else ""
        # 0б. чёрный список директоров (общие учредители витрин)
        dir_nb = nrm(r.get("Руководитель") or "")
        if dir_nb and dir_nb in black_dirs:
            r["Вердикт"] = "перекуп?"
            r["Почему"] = f"общий директор с витриной: {black_dirs[dir_nb]}"
            continue
        # 0а. глобальный бренд-список (сетевые витрины и т.п.)
        gl = lookup_pref(glob_labels, nb) if nb else None
        if gl:
            r["Вердикт"] = {"да": "поставщик", "нет": "не то",
                            "перекуп": "перекуп?"}.get(gl.split(",")[0].strip(), "перекуп?")
            r["Почему"] = f"глобальная метка: {gl}"
            continue
        # 0. ручная метка — закон
        lab = labels.get(nrm(r["Название"]))
        if lab:
            r["Вердикт"] = {"да": "поставщик", "нет": "не то",
                            "перекуп": "перекуп?"}.get(lab.split(",")[0].strip(), "кандидат")
            r["Почему"] = f"ручная метка: {lab}"
            continue
        # 1. мёртвое юрлицо
        if r["Статус"] and r["Статус"] != "ACTIVE":
            r["Вердикт"], r["Почему"] = "не то", f"юрлицо: {r['Статус']}"
            continue
        # 2. жёсткие отсевы по виду деятельности
        if first == "Крепёж" or "Кабель" in " ".join(toks):
            r["Вердикт"], r["Почему"] = "не то", "крепёж/кабель"
            continue
        if "завод" in lname or "русал" in lname or "жби" in lname:
            r["Вердикт"], r["Почему"] = "не то", "производитель/завод"
            continue
        if r.get("_obrab") or first in ("О", "И", "К"):
            r["Вердикт"], r["Почему"] = "обработка", "обработка/изделия"
            continue
        # 3. сильные плюсы (копим объяснение)
        if has_net:
            why.append(f"сеть ({max(len(net_cities), 1)} гор./{branch} фил.)")
        if "Х" in toks:
            why.append("складская рубрика")
        if r["В скелете 46.72"] and r["Источник"] == "карта":
            why.append("скелет 46.72")
        # 4. сайт-витрина (сети прощаем)
        if vitrina and not has_net:
            r["Вердикт"] = "перекуп?"
            r["Почему"] = f"сайт-витрина: {r['Сайт: сортамент']} групп, {r['Сайт: городов']} городов, склада нет"
            continue
        # 5. уверенный поставщик
        if has_net or "Х" in toks or (r["В скелете 46.72"] and r["Источник"] == "карта" and (pts >= 2 or site)):
            r["Вердикт"], r["Почему"] = "поставщик", ", ".join(why)
            continue
        # 6. реестровые без картовых следов
        if r["Источник"] == "реестр":
            near_map = nb and any(bb == nb or (len(bb) >= 5 and (nb.startswith(bb) or bb.startswith(nb)))
                                  for bb in map_brands)
            if near_map or site or r.get("Е-Металл"):
                r["Вердикт"] = "кандидат"
                r["Почему"] = "реестр + " + ("точка на карте" if near_map else ("сайт" if site else "каталог e-metall"))
            elif musor:
                r["Вердикт"], r["Почему"] = "не то", f"реестр; ОКВЭД-мусор {n_ok} кодов/{share}%"
            else:
                r["Вердикт"], r["Почему"] = "реестр: не подтверждён", "нет следов на карте/в сети"
            continue
        # 7. картовые середняки
        if musor and pts < 2:
            r["Вердикт"] = "перекуп?"
            r["Почему"] = ", ".join(why + [f"ОКВЭД-мусор: {n_ok} кодов, {share}%"])
            continue
        if second == "С" and not site:
            r["Вердикт"], r["Почему"] = "не то", "стройка вторым кодом"
            continue
        if second in ("О", "И", "К"):
            r["Вердикт"], r["Почему"] = "перекуп?", "метал+обработка"
            continue
        if r["Источник"] == "каталог":
            r["Вердикт"] = "кандидат"
            r["Почему"] = ", ".join(why + ["каталог e-metall"])
            continue
        if pts >= 2 or site or r["В скелете 46.72"]:
            extra = "; сайт: склад, узкий сортамент" if (r.get("Сайт: склад") and (r.get("Сайт: сортамент") or 9) <= 4) else ""
            r["Вердикт"] = "кандидат"
            r["Почему"] = ", ".join(why + ["точки/сайт/скелет"]) + extra
            continue
        r["Вердикт"], r["Почему"] = "перекуп?", ", ".join(why + ["одна точка, без сигналов"])

    # финальный слой: штат и оборотка (правила Никиты)
    for r in rows:
        try:
            shtat = int(r.get("Штат") or 0)
        except ValueError:
            shtat = 0
        vyr = r.get("Выручка, млн")
        vyr = float(vyr) if vyr not in ("", None) else None
        if r["Вердикт"] in ("перекуп?", "кандидат", "реестр: не подтверждён") and shtat > 5:
            r["Вердикт"] = "кандидат" if r["Вердикт"] != "кандидат" else "поставщик"
            r["Почему"] += f"; штат {shtat} — склад-признак"
        if r["Вердикт"] == "кандидат" and vyr is not None and vyr < 50 and shtat <= 5:
            r["Вердикт"] = "перекуп?"
            r["Почему"] += f"; оборотка {vyr} млн — мало"
        if vyr is not None and vyr >= 1000 and r["Вердикт"] in ("кандидат", "перекуп?"):
            r["Вердикт"] = "поставщик"
            r["Почему"] += f"; выручка {int(vyr)} млн"


# ================== MAIN ==================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--region", default="", help="область для реестрового потока")
    ap.add_argument("--no-dadata", action="store_true")
    ap.add_argument("--no-sites", action="store_true")
    ap.add_argument("--no-catalog", action="store_true", help="пропустить каталоги (e-metall)")
    args = ap.parse_args()
    city = args.city

    master = load_master()
    b_cities, b_site, b_inn = brand_context(master)
    sf = BAZA_DIR / "sites_found.csv"
    if sf.exists():
        with sf.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 3 and rr[0] and rr[0] != "Название" and rr[2]:
                    b_site.setdefault(brand_of(rr[0], rr[1]), rr[2].strip())

    # СБОР
    rows = collect_map(city)
    for r in rows:                       # ИНН брендов из накопленной базы
        if not r["ИНН"]:
            r["ИНН"] = lookup_pref(b_inn, r["Бренд"]) or ""
    known = {r["ИНН"] for r in rows if r["ИНН"]}
    rows += collect_registry(args.region, city, known)
    emetall_inns = {}
    if not args.no_catalog:
        known2 = {r["ИНН"] for r in rows if r["ИНН"]}
        known_brands = {r["Бренд"] for r in rows}
        cat_rows, emetall_inns = collect_emetall(city, known2, known_brands)
        rows += cat_rows
    for r in rows:
        r["Е-Металл"] = "да" if (r["ИНН"] and r["ИНН"] in emetall_inns) or r.get("Источник") == "каталог" else ""
        r.setdefault("Руководитель", "")

    # ОБОГАЩЕНИЕ
    if not args.no_dadata:
        stage_dadata(rows, city)
    stage_dump(rows)
    for r in rows:
        for col in ("Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: маркер", "E-mail (сайт)"):
            r.setdefault(col, "")
        if not r.get("Сайт"):
            s = lookup_pref(b_site, r["Бренд"])
            if s:
                r["Сайт"] = s
    if not args.no_sites:
        stage_sites(rows)

    # ВЕРДИКТ
    labels = {}
    glob_labels = {}
    gf = LABELS_DIR / "_global.csv"
    if gf.exists():
        with gf.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Бренд":
                    glob_labels[nrm(rr[0])] = rr[1].strip()
    lf = LABELS_DIR / f"{city.lower()}.csv"
    if lf.exists():
        with lf.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Название":
                    labels[nrm(rr[0])] = rr[1].strip()
    stage_verdict(rows, labels, b_cities, b_site, glob_labels)
    print(f"[7/7] Вердикты: {dict(Counter(r['Вердикт'] for r in rows))}")

    # ВЫВОД
    order = {"поставщик": 0, "кандидат": 1, "перекуп?": 2, "обработка": 3,
             "реестр: не подтверждён": 4, "не то": 5}
    rows.sort(key=lambda r: (order.get(r["Вердикт"], 9), r["Название"]))
    cols = ["Вердикт", "Название", "Бренд", "Город", "Источник", "Почему", "ИНН", "Статус",
            "Осн.ОКВЭД", "В скелете 46.72", "ОКВЭДов", "Непроф.%", "Точек", "Филиалов сети",
            "Адреса", "Рубрики", "Сайт", "Телефоны", "E-mail (сайт)",
            "Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: маркер",
            "Выручка, млн", "Штат", "Е-Металл", "Руководитель", "Тёзок"]
    out = HERE / f"voronka_{city.lower()}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"Готово: {out.name} ({len(rows)} строк)")

    # мастер-база
    keyf = lambda r: r.get("ИНН") or (nrm(r.get("Название", "")) + "|" + (r.get("Город") or "").lower())
    seen = {keyf(r) for r in master}
    add = [r for r in rows if r["Вердикт"] in ("поставщик", "кандидат", "перекуп?", "обработка")
           and keyf(r) not in seen]
    mf = BAZA_DIR / "postavshiki_master.csv"
    exists = mf.exists()
    with mf.open("a", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
        if not exists:
            w.writeheader()
        w.writerows(add)
    print(f"Мастер-база: +{len(add)} (было {len(master)})")

    # автопополнение чёрного списка директоров: у перекупов-витрин с известным руководителем
    known_dirs = load_black_directors()
    new_dirs = []
    for r in rows:
        d = (r.get("Руководитель") or "").strip()
        if not d or nrm(d) in known_dirs:
            continue
        if r["Вердикт"] == "перекуп?" and ("витрина" in (r["Почему"] or "") or "глобальная метка" in (r["Почему"] or "") or "ручная метка" in (r["Почему"] or "")):
            new_dirs.append((d, r["Название"]))
            known_dirs[nrm(d)] = r["Название"]
    if new_dirs:
        exists_d = DIRECTORS_BLACK.exists()
        with DIRECTORS_BLACK.open("a", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh, delimiter=";")
            if not exists_d:
                w.writerow(["Руководитель", "Витрина"])
            w.writerows(new_dirs)
        print(f"Чёрный список директоров: +{len(new_dirs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
