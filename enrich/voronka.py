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

csv.field_size_limit(sys.maxsize)  # в данных попадаются огромные поля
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
SEEDS_DIR = HERE / "seeds"
SITE_CACHE = HERE / "cache" / "site_cache.jsonl"
LABELS_DIR.mkdir(exist_ok=True)
BAZA_DIR.mkdir(exist_ok=True)
SEEDS_DIR.mkdir(exist_ok=True)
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
        for c in (r.get("Города сети") or "").split(","):
            if c.strip():
                cities[b].add(c.strip().lower())
        if r.get("Сайт") and b not in site:
            site[b] = r["Сайт"]
        if r.get("ИНН") and b not in inn:
            inn[b] = r["ИНН"]
    return cities, site, inn


def master_key(r):
    inn = (r.get("ИНН") or "").strip()
    if inn:
        return "i:" + inn
    return "n:" + nrm(r.get("Название", "")) + "|" + (r.get("Город") or "").strip().lower()


def master_save(master, rows, cols, city):
    """Слияние вместо дозаписи: свежий прогон города побеждает (вердикты обновляются),
    сети склеиваются по ИНН (города копятся в «Города сети»), строка без ИНН гаснет,
    когда у конторы нашёлся ИНН, выбывшие из свежего прогона строки города вычищаются.
    Тёзки с разными ИНН живут отдельными строками — это законно."""
    KEEP = ("поставщик", "кандидат", "перекуп?", "обработка")
    city_l = city.strip().lower()
    fresh = [r for r in rows if r.get("Вердикт") in KEEP]
    fresh_keys = {master_key(r) for r in fresh}

    def net_cities(r):
        s = {c.strip() for c in (r.get("Города сети") or "").split(",") if c.strip()}
        if (r.get("Город") or "").strip():
            s.add(r["Город"].strip())
        return s

    merged = {}
    for r in master:                      # старые строки + склейка исторических дублей
        k = master_key(r)
        if k in merged:
            base = merged[k]
            cs = net_cities(base) | net_cities(r)
            base["Города сети"] = ", ".join(sorted(cs)) if len(cs) > 1 else ""
        else:
            merged[k] = dict(r)

    for k in list(merged):                # чистка по свежему прогону города
        r = merged[k]
        if k in fresh_keys:
            continue
        if (r.get("Город") or "").strip().lower() == city_l:
            del merged[k]                 # свежий прогон это юрлицо не подтвердил
        elif city in net_cities(r):
            cs = net_cities(r) - {city}
            r["Города сети"] = ", ".join(sorted(cs)) if len(cs) > 1 else ""

    for r in fresh:                       # свежее поверх старого
        k = master_key(r)
        new = {}
        for c in cols:
            v = r.get(c, "")
            new[c] = "" if v is None else v
        cs = net_cities(new) | (net_cities(merged[k]) if k in merged else set())
        new["Города сети"] = ", ".join(sorted(cs)) if len(cs) > 1 else ""
        merged[k] = new
        if k.startswith("i:"):            # призрак без ИНН того же имени+города гаснет
            merged.pop("n:" + nrm(new.get("Название", "")) + "|" + (new.get("Город") or "").strip().lower(), None)

    # ручная ревизия применяется ко ВСЕЙ базе (и к городам, что не прогоняли);
    # помеченные «не то» — вычищаем из мастера
    ov_inn, ov_nc, ov_dom = load_overrides()
    if ov_inn or ov_nc or ov_dom:
        kept = {}
        for k, r in merged.items():
            ov = override_of(r, ov_inn, ov_nc, ov_dom)
            if ov:
                r["Вердикт"] = ov
            if r.get("Вердикт") != "не то":
                kept[k] = r
        merged = kept

    order = {"поставщик": 0, "кандидат": 1, "перекуп?": 2, "обработка": 3}
    out_rows = sorted(merged.values(),
                      key=lambda r: (order.get(r.get("Вердикт", ""), 9),
                                     r.get("Город") or "", r.get("Название") or ""))
    mf = BAZA_DIR / "postavshiki_master.csv"
    with mf.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols + ["Города сети"], delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(out_rows)
    print(f"Мастер-база: {len(out_rows)} строк (было {len(master)}, свежих от города {len(fresh)})")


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


def collect_seeds(city):
    """seeds/<город>.csv — конторы, которые ты ТОЧНО знаешь, но сбор мог не отдать
    (2ГИС/реестр/каталоги их не показали). Формат строки: «Название;ИНН».
    ИНН обязателен — по нему идёт обогащение (DaData, финданные) и ИНН-метка.
    Обычно seed пара к метке: seed заводит строку, метка задаёт класс."""
    f = SEEDS_DIR / f"{city.lower()}.csv"
    out = []
    if not f.exists():
        return out
    with f.open(encoding="utf-8-sig") as fh:
        for rr in csv.reader(fh, delimiter=";"):
            if len(rr) < 2 or not rr[0].strip() or rr[0].strip() in ("Название", "name") \
                    or rr[0].strip().startswith("#"):
                continue
            name, inn = rr[0].strip(), rr[1].strip()
            out.append({
                "Название": name, "Бренд": brand_of(name, city), "Город": city,
                "Источник": "seed", "_toks": [], "_metal": True, "_obrab": False,
                "Точек": "", "Филиалов сети": "", "Адреса": "", "Рубрики": "seed (внесён вручную)",
                "Сайт": "", "Телефоны": "", "ИНН": inn, "Статус": "", "Осн.ОКВЭД": "",
            })
    return out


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
    slugs = cache.get(listing_key) or None      # пустой кэш = пробуем заново
    if slugs is None:
        slugs = []
        try:
            u = "https://e-metall.ru/postavshhiki/?city=" + urllib.parse.quote(city)
            html = _fetch(u)
            slugs = list(dict.fromkeys(re.findall(r'href="[^"]*/postavshhiki/([a-z0-9\-]+)/"', html)))[:60]
            if not slugs:
                dbg = HERE / "cache" / "emetall_debug.html"
                dbg.write_text(html[:200000], encoding="utf-8")
                print(f"      e-metall: карточек не найдено, сырой HTML сохранён в {dbg.name} ({len(html)} байт)")
        except Exception as e:
            print(f"      e-metall список не отдался: {str(e)[:60]}")
        if slugs:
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
                name_m = re.search(r"<h1[^>]*>([^<]{3,120})</h1>", html)
                inn_m = re.search(r"ИНН[^0-9]{0,20}(\d{10,12})", html)
                phones = list(dict.fromkeys(re.findall(
                    r"(?:\+7|8)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}", html)))[:3]
                raw_name = name_m.group(1).strip() if name_m else slug
                for sep in (" — ", " – ", " | ", " • "):
                    raw_name = raw_name.split(sep)[0]
                raw_name = re.sub(r"(?i)\s*(в|г\.?)\s+[А-ЯЁ][а-яё-]+\s*$", "", raw_name)
                raw_name = re.sub(r"(?i)^(купить|металлопрокат|продажа)\b.{0,60}$", "", raw_name).strip() or slug
                card = {"name": raw_name[:60],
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
            try:
                resp = dd.api(url, payload)
            except Exception as e:
                # даже после ретраев сеть может не дать ответ — пропускаем
                # компанию, а не весь прогон (кэш сохранит остальные)
                print(f"      ! DaData недоступна для «{r['Название'][:40]}»: "
                      f"{type(e).__name__} — пропуск", flush=True)
                continue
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
                stats[p[0]] = (p[2], p[4], p[1])   # кол-во кодов, доля непроф., ОСНОВНОЙ ОКВЭД
    for r in rows:
        r["В скелете 46.72"] = "да" if (r["ИНН"] in core or r.get("_skelet")) else ""
        st = stats.get(r["ИНН"])
        if st:
            r["ОКВЭДов"] = st[0]
            r["Непроф.%"] = str(int(float(st[1]) * 100)) if st[1] else ""
            if not (r.get("Осн.ОКВЭД") or "").strip():   # дозаполняем осн.ОКВЭД из дампа
                r["Осн.ОКВЭД"] = st[2]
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


def _fetch(url, _retried=False):
    """requests (certifi) → фолбэк без проверки цепочки (напр. mc.ru).
    Антибот-заглушка (document.cookie + reload) — повторяем с кукой."""
    import requests as _rq
    _rq.packages.urllib3.disable_warnings()
    headers = {"User-Agent": UA, "Accept-Language": "ru"}
    try:
        r = _rq.get(url, headers=headers, timeout=12)
    except _rq.exceptions.SSLError:
        r = _rq.get(url, headers=headers, timeout=12, verify=False)
    r.raise_for_status()
    raw = r.content[:400_000]
    enc = r.encoding or "utf-8"
    for e in (enc, "utf-8", "cp1251"):
        try:
            text = raw.decode(e, errors="ignore")
            break
        except Exception:
            continue
    else:
        text = raw.decode("utf-8", errors="ignore")
    if not _retried and len(text) < 3000 and "document.cookie" in text:
        m = re.search(r'document\.cookie="([^=";]+)=([^";]+)', text)
        if m:
            try:
                r2 = _rq.get(url, headers={**headers,
                                           "Cookie": f"{m.group(1)}={m.group(2)}"},
                             timeout=12)
                if r2.status_code == 200 and len(r2.content) > len(raw):
                    raw = r2.content[:400_000]
                    enc = r2.encoding or "utf-8"
                    for e in (enc, "utf-8", "cp1251"):
                        try:
                            return raw.decode(e, errors="ignore")
                        except Exception:
                            continue
            except Exception:
                pass
    return text


def _text_of(html):
    html = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).lower()


CONFIG = HERE / "config.json"

# ── LLM-разбор серых зон (п.2 и F4 от Никиты): одним запросом решаем два
#    вопроса — есть ли РЕАЛЬНО свой склад и не витрина ли это перекупа ──
SITE_LLM_SYSTEM = (
    "Ты анализируешь сайт металлоторговой компании. Ответь СТРОГО двумя "
    "строками, каждая в формате ВЕРДИКТ<TAB>доказательство (до 10 слов):\n"
    "СКЛАД: ...\nВИТРИНА: ...\n"
    "ВЕРДИКТ — одно из: ДА / НЕТ / НЕЯСНО.\n"
    "СКЛАД ДА — только КОНКРЕТИКА: адрес склада, схема проезда, режим работы "
    "склада, перечень своих складов с адресами, фото/описание складского "
    "комплекса, своя техника (кран-балка, ж/д тупик). Общие фразы "
    "«в наличии», «на складе N позиций», «самовывоз» БЕЗ адреса — НЕ "
    "доказательство: так пишут сайты-витрины. СКЛАД НЕТ — явная работа под "
    "заказ/дропшиппинг, только офис, агрегатор чужих предложений.\n"
    "ВИТРИНА ДА — сайт-прокладка перекупа, но ТОЛЬКО в совокупности признаков: "
    "(а) заявлен сразу «весь» сортамент включая непрофиль (кабель + метизы + "
    "драгметаллы + спецстали одновременно), (б) много городов присутствия "
    "БЕЗ конкретных адресов складов (список городов или поддомены-города с "
    "одинаковым шаблонным текстом), (в) нет ни одного адреса склада/филиала, "
    "цены «по запросу», нет своих остатков. "
    "ВАЖНО: широкий сортамент и много филиалов САМИ ПО СЕБЕ — НЕ витрина: "
    "федеральные сети (Металлсервис, СПК, Металлоторг) реальны и "
    "многогородны. Для ДА нужен явный признак прокладки: полное отсутствие "
    "адресов и складской конкретики при «глобальном» охвате. "
    "ВИТРИНА НЕТ — виден реальный бизнес: конкретные адреса складов или "
    "производства, своё наличие, внятный профиль (даже широкий).")


def site_llm(text, need_sklad, need_vitrina):
    """Один LLM-запрос → {'склад': (вердикт, пруф), 'витрина': (вердикт, пруф)}.
    Вызывается только для серых зон; вердикты кэшируются в sig."""
    if not (need_sklad or need_vitrina):
        return {}
    try:
        cfg = json.load(open(CONFIG, encoding="utf-8"))
        key, folder = cfg.get("yandex_api_key"), cfg.get("yandex_folder_id")
        if not key:
            return {}
        import requests as _rq
        # голова + хвост текста: списки городов и реквизиты живут в подвале
        if len(text) > 5500:
            snippet = text[:4000] + "\n...\n" + text[-1500:]
        else:
            snippet = text[:5500]
        r = _rq.post(
            "https://llm.api.cloud.yandex.net/v1/chat/completions",
            headers={"Authorization": f"Api-Key {key}"},
            json={"model": f"gpt://{folder}/deepseek-v4.1-flash",
                  "messages": [{"role": "system", "content": SITE_LLM_SYSTEM},
                               {"role": "user", "content":
                                f"Текст страниц сайта компании:\n{snippet}"}],
                  "temperature": 0, "max_tokens": 120,
                  "thinking": {"type": "disabled"}},
            timeout=60)
        if r.status_code != 200:
            return {}
        content = (r.json()["choices"][0]["message"]["content"] or "").strip()
        out = {}
        for line in content.splitlines():
            up = line.strip().upper()
            for tag, key_ in (("СКЛАД", "склад"), ("ВИТРИНА", "витрина")):
                if up.startswith(tag):
                    body = re.sub(r"^\s*(СКЛАД|ВИТРИНА)\s*[:—\-\t ]*", "",
                                  line, flags=re.I)
                    v = _parse_verdict_tab(body.strip())
                    if v:
                        out[key_] = v
        return out
    except Exception:
        return {}


def _parse_verdict_tab(content):
    """Разбор вердикта в начале строки с терпимостью к ':', '—', TAB
    и склейкам flash-модели («НЕТejasно»). Время «8:30» в пруфе не ломает."""
    s = content.strip()
    m = re.match(r"^(НЕЯСНО|НЕТ|ДА)\s*[:—\-\t ]*", s, re.I)
    if not m:
        return None
    return m.group(1).upper(), s[m.end():].strip()


def sklad_final(sig):
    """Итоговый уровень склада с учётом LLM-разбора → (уровень, пруф).
    «возможно»: LLM решает. «да»: LLM может разоблачить нарисованный склад —
    но только если одновременно признала сайт витриной (витрины фейкуют и
    сильные маркеры — кейс anepmetall, «собственные склады в 9 регионах»)."""
    level, proof = sig.get("sklad_level", ""), sig.get("sklad_proof", "")
    llm = sig.get("sklad_llm")
    if level == "возможно" and llm:
        lv = llm[0]
        lp = llm[1] if len(llm) > 1 else ""
        if lv == "ДА":
            return "да", f"llm: {lp}"[:60]
        if lv == "НЕТ":
            return "", ""
    if level == "да" and llm and llm[0] == "НЕТ" and vitrina_llm(sig) == "да":
        return "", ""
    return level, proof


def vitrina_llm(sig):
    """LLM-вердикт «витрина перекупа»: 'да' / ''."""
    llm = sig.get("vitrina_llm")
    if llm and llm[0] == "ДА":
        return "да"
    return ""


def _needs_llm(sig):
    """Запись кэша в серой зоне, но LLM-вердикта ещё нет → надо переанализировать."""
    gray_sklad = sig.get("sklad_level") == "возможно" and "sklad_llm" not in sig
    gray_vitr = (sig.get("n_groups", 0) >= 4 and sig.get("cities", 0) >= 4
                 and "vitrina_llm" not in sig)
    return gray_sklad or gray_vitr


# бесплатные конструкторы/поддоменные витринные хостинги (чистый замер: 3/0)
BUILDER_HOSTS = ("clients.site", "metall.life", "ucoz.ru", "ucoz.net", "my1.ru",
                 "wixsite.com", "webnode.ru", "webnode.com", "tilda.ws",
                 "lpage.site", "site123.me", "jimdofree.com")


def _is_builder(dom):
    """Домен на бесплатном конструкторе/витринном хостинге."""
    host = (dom or "").lower()
    return any(host.endswith(b) or f".{b}." in host for b in BUILDER_HOSTS)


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
    # главная + до 3 служебных страниц того же домена: контакты, о компании,
    # склады, доставка — именно там живут адреса/режим складов (п.1 от Никиты)
    MORE_HREF = re.compile(
        r'href="([^"]*(?:contact|kontakt|контакт|o-kompanii|about|o-nas|'
        r'sklady|склады|dostavka|delivery|доставка)[^"]*)"', re.I)
    base_host = urllib.parse.urlparse(base).netloc.lower().replace("www.", "")
    seen = set()
    for m in MORE_HREF.finditer(html):
        href = m.group(1)
        if href in seen or href.startswith(("mailto:", "tel:", "javascript", "#")):
            continue
        seen.add(href)
        url = urllib.parse.urljoin(base + "/", href)
        host = urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
        if host != base_host:
            continue  # не уходим на чужие домены
        try:
            pages.append(_fetch(url))
        except Exception:
            continue
        if len(pages) >= 4:
            break
    text = " ".join(_text_of(p) for p in pages)
    raw = " ".join(pages)
    groups = [g for g, keys in ASSORT_GROUPS.items() if any(k in text for k in keys)]
    cities = [c for c in RU_CITIES if c in text]
    phones = list(dict.fromkeys(re.findall(r"(?:\+7|8)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}", raw)))[:4]
    emails = list(dict.fromkeys(re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", raw)))[:3]
    # ── складские маркеры (см. rules.md §5): уровень доказанности ──
    # СИЛЬНЫЕ: у перекупа-витрины таких не бывает (адрес/площадь/режим склада,
    # ж/д тупик, техника отгрузки). СЛАБЫЕ: «в наличии», «самовывоз» — есть
    # почти у каждого торгующего сайта, доказательством не считаются.
    m_strong = re.search(
        r"адрес[а]? склада|схема проезда|ж/?д\.?\s?тупик|железнодорожн\w+ (?:тупик|ветк|подъездн)"
        r"|крытый склад|площадь\w{0,3} (?:склада|складск)|склад площадью|складск\w+ (?:комплекс|терминал)"
        r"|\bсмц\b|сталеметаллоцентр|металлобаза|металлополигон"
        r"|собственн\w+ склад|режим работы склада|склад работает|график работы склада"
        r"|отгрузка (?:вагон|авто)|кран[- ]балк|тельфер|грузоподъёмн"
        r"|склады?:", text)
    m_weak = re.search(r"склад|самовывоз|отгрузка со склада|прайс[ -]?лист|в наличии", text)
    # дропшип-маркеры: торгует «под заказ», своих остатков нет
    dropship = bool(re.search(
        r"под заказ|срок поставки|поставка от \d+\s*дн|доставка от поставщика"
        r"|прямая поставка с завода|поставим под (?:ваш )?заказ", text))
    if m_strong:
        sklad_level, sklad_proof = "да", m_strong.group(0)[:60]
    elif m_weak:
        sklad_level, sklad_proof = "возможно", ""
    else:
        sklad_level, sklad_proof = "", ""
    # строительно-монтажные/фабрикационные маркеры — сайт клиента, а не поставщика
    stroy = bool(re.search(
        r"монтаж|строительств|изготовлени[ея] (?:металло)?конструкц|изготовлени[ея] издели"
        r"|проектировани|генподряд|наши объекты|выполненн(?:ые|ых) (?:работ|объект|проект)"
        r"|реализованн(?:ые|ых) проект|портфолио|нашими специалистами|под ключ", text))
    h = hashlib.md5(text[:2500].encode()).hexdigest()[:12] if len(text) > 800 else ""
    # бесплатный конструктор — на чистом замере 3/0 витрин (rules.md §5)
    host = urllib.parse.urlparse(base).netloc.lower()
    builder = any(host.endswith(b) or f".{b}." in host for b in BUILDER_HOSTS)
    # LLM-разбор серых зон одним запросом — вердикты кэшируются вместе с сигналом.
    # витрину спрашиваем и при «да»: витрины рисуют и сильные маркеры (кейс anepmetall)
    need_sklad = sklad_level == "возможно"
    need_vitrina = len(groups) >= 4 and len(cities) >= 4
    llm = site_llm(text, need_sklad, need_vitrina)
    return {"n_groups": len(groups), "cities": len(cities), "sklad_level": sklad_level,
            "sklad_proof": sklad_proof, "dropship": dropship,
            "sklad": sklad_level == "да",   # compat для старого кода (читает sig["sklad"])
            "sklad_llm": list(llm["склад"]) if llm.get("склад") else None,
            "vitrina_llm": list(llm["витрина"]) if llm.get("витрина") else None,
            "builder": builder,
            "pages": len(pages),
            "stroy": stroy,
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
        # старый кэш без новых полей — переанализируем (как было с "stroy");
        # серые зоны (витрина-кандидаты / «возможно») без LLM-вердикта — тоже
        if dom in cache and "sklad_level" in cache[dom] \
                and not cache[dom].get("err") and not _needs_llm(cache[dom]):
            sig = cache[dom]
        elif dom in cache and not cache[dom].get("sklad") \
                and not cache[dom].get("err"):
            # старое «нет склада» = не было даже слабых маркеров → сильных
            # тоже нет: дограждаем запись без повторного запроса к сайту
            sig = cache[dom]
            sig["sklad_level"], sig["sklad_proof"] = "", ""
            sig.setdefault("dropship", False)
        else:
            sig = analyze_site(dom)
            if not sig.get("err"):
                # ошибочные ответы (обрыв связи, антибот) НЕ кэшируем —
                # иначе сайт навсегда застревал «недоступен» без повторной
                # попытки на следующих прогонах
                cache[dom] = sig
                with SITE_CACHE.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"k": dom, "v": sig}, ensure_ascii=False) + "\n")
            time.sleep(random.uniform(4.0, 9.0))   # вежливо: разные домены, 1-2 запроса на сайт
        if i % 10 == 0:
            print(f"      {i}/{len(targets)}", flush=True)
        if sig.get("err"):
            r["Сайт: маркер"] = "недоступен"
            continue
        r["Сайт: сортамент"] = sig["n_groups"]
        r["Сайт: городов"] = sig["cities"]
        lvl, proof = sklad_final(sig)
        r["Сайт: склад"] = lvl
        if proof:
            r["Сайт: склад-маркер"] = proof
        if sig.get("dropship"):
            r["Сайт: дропшип"] = "под заказ"
        vit = vitrina_llm(sig)
        if vit:
            r["Сайт: витрина"] = vit
        if sig.get("builder") or _is_builder(dom):
            r["Сайт: конструктор"] = "да"
        r["Сайт: услуги"] = "монтаж/стройка" if sig.get("stroy") else ""
        if sig["phones"] and not r.get("Телефоны"):
            r["Телефоны"] = ", ".join(sig["phones"])
        if sig["emails"]:
            r["E-mail (сайт)"] = ", ".join(sig["emails"])
        h = sig.get("hash")
        if h in hashes:
            r["Сайт: маркер"] = f"близнец: {hashes[h]}"
        elif h:
            hashes[h] = r["Название"]


# ================== ДОБОР САЙТОВ (SearXNG, перед анализом сайта) ==================

def stage_find_sites(rows):
    """Для целевых классов без сайта ищем родной домен через локальный SearXNG.

    Работает по предварительному вердикту (класс уже проставлен), поэтому гоняем
    только поставщиков/кандидатов/перекупов/обработку/реестровые. Логика отбора и
    стоп-лист — из dobor_saitov.py (единый источник правды). Тихо пропускается,
    если SearXNG не поднят или файла нет.
    """
    try:
        import dobor_saitov as ds
    except Exception as e:
        print(f"[6a/7] Добор пропущен (нет dobor_saitov.py): {e}")
        return
    if hasattr(ds, "load_learned"):
        ds.load_learned()   # подхватываем выученный список агрегаторов
    target = getattr(ds, "TARGET_VERDICTS",
                     ("поставщик", "кандидат", "перекуп?", "обработка", "реестр: не подтверждён"))
    tg = [r for r in rows
          if not (r.get("Сайт") or "").strip()
          and (r.get("Название") or "").strip()
          and r.get("Вердикт") in target]
    if not tg:
        return
    # проба: SearXNG жив? Отличаем «сервер лёг» от «движки молчат»:
    # пустая выдача при живом сервере — НЕ повод скипать этап целиком.
    probe = []
    for _ in range(3):
        probe = ds.searx("металлопрокат")
        if probe:
            break
        time.sleep(5)
    if not probe:
        try:
            urllib.request.urlopen(ds.SEARX.rsplit("/search", 1)[0] + "/",
                                   timeout=10)
            print("[6a/7] ⚠️ SearXNG жив, но движки молчат на пробе — "
                  "пробую добор с авто-стопом после 10 пустых подряд")
        except Exception:
            print("[6a/7] Добор пропущен: SearXNG не отвечает "
                  "(подними контейнер на localhost:8888 — см. searxng-setup.md)")
            return
    print(f"[6a/7] Добор сайтов через SearXNG: {len(tg)} компаний без сайта")
    found = 0
    empty_streak = 0
    for i, r in enumerate(tg, 1):
        q = (ds.clean_name(r["Название"]) + " " + (r.get("Город") or "")).strip()
        res = ds.searx(q)
        url, _title, conf = ds.pick(res, r["Название"])
        if url and not ds.is_aggregator(url):
            r["Сайт"] = url
            r["Сайт: добор"] = conf
            found += 1
            empty_streak = 0
        else:
            r["Сайт: добор"] = "не найдено"
            empty_streak = empty_streak + 1 if not res else 0
            if empty_streak >= 10:
                print(f"      ⚠️ добор оборван: 10 пустых ответов подряд "
                      f"(движки капчат), обработано {i}/{len(tg)}, "
                      f"добрано {found}")
                break
        if i % 20 == 0:
            print(f"      {i}/{len(tg)}", flush=True)
        if i < len(tg):
            time.sleep(random.uniform(*ds.DELAY))
    stripped = ds.strip_shared_domains(rows) if hasattr(ds, "strip_shared_domains") else set()
    if stripped and hasattr(ds, "learn"):
        ds.learn(stripped)
    print(f"      добрано сайтов: {found} из {len(tg)}"
          + (f"; авто-чистка общих доменов: -{len(stripped)}" if stripped else ""))


# ================== ВЕРДИКТ (один раз, по всем сигналам) ==================

def load_black_directors():
    d = {}
    if DIRECTORS_BLACK.exists():
        with DIRECTORS_BLACK.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Руководитель":
                    d[nrm(rr[0])] = rr[1]
    return d


def base_domain(host):
    """Регистрируемый домен: последние две метки хоста. spb.anepmetall.ru → anepmetall.ru.
    Ловит сети с региональными поддоменами (<город>.<бренд>.ru) одним ключом."""
    host = (host or "").strip().lower()
    parts = [p for p in host.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def load_overrides():
    """Ручная ревизия мастер-базы: baza/overrides.csv (Тип;Ключ;Класс;...).
    Тип «инн» → по ИНН; «имя» → по ключу nrm(имя)+"|"+город; «домен» (алиас «сайт») →
    по регистрируемому домену сайта (ловит ВСЮ сеть с региональными поддоменами одной
    строкой: spb.anepmetall.ru, novosibirsk.anepmetall.ru → домен anepmetall.ru).
    Применяется в ЛЮБОМ городе и в мастер-базе, приоритет выше автоскоринга."""
    f = BAZA_DIR / "overrides.csv"
    inn_ov, nc_ov, dom_ov = {}, {}, {}
    if f.exists():
        with f.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) < 3 or rr[0].strip() in ("Тип", ""):
                    continue
                t, key, klass = rr[0].strip(), rr[1].strip(), rr[2].strip()
                if t == "инн":
                    inn_ov[key] = klass
                elif t == "имя":
                    nc_ov[key] = klass
                elif t in ("домен", "сайт"):
                    dom_ov[base_domain(site_dom(key))] = klass
    return inn_ov, nc_ov, dom_ov


def override_of(r, inn_ov, nc_ov, dom_ov=None):
    inn = (r.get("ИНН") or "").strip()
    key = nrm(r.get("Название", "")) + "|" + (r.get("Город") or "").strip().lower()
    hit = (inn_ov.get(inn) if inn else None) or nc_ov.get(key)
    if hit:
        return hit
    if dom_ov:
        host = site_dom(r.get("Сайт") or "")
        if host:
            # точное совпадение хоста или регистрируемого домена (любой поддомен сети)
            return dom_ov.get(host) or dom_ov.get(base_domain(host))
    return None


def site_dom(url):
    d = re.sub(r"^https?://|/.*$", "", (url or "").strip().lower())
    return d[4:] if d.startswith("www.") else d


def shared_site_domains(rows, min_distinct=3):
    """Домены, «прилипшие» к ≥min_distinct разным ИНН — это сетевой/общий сайт, а не
    собственный сайт конторы (напр. mc.ru = Металлсервис на 79 фирмах). Сигналу сайта
    (§8г: монтаж/склад) по таким доменам верить нельзя — классификатор их пропускает."""
    from collections import defaultdict
    ids = defaultdict(set)
    for r in rows:
        s = (r.get("Сайт") or "").strip()
        if s:
            ids[site_dom(s)].add((r.get("ИНН") or "").strip() or ("n:" + (r.get("Название") or "")))
    return {d for d, i in ids.items() if len(i) >= min_distinct}


def load_sites_seed():
    """ИНН → сайт: ранее добранные сайты, чтобы полный прогон НЕ искал их заново.
    Заполняется из финального добора (build_sites_seed.py). Ускоряет пере-прогоны."""
    seed = {}
    f = BAZA_DIR / "sites_seed.csv"
    if f.exists():
        with f.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "ИНН" and (rr[1] or "").strip():
                    seed[rr[0].strip()] = rr[1].strip()
    return seed


def load_known_sites():
    """ИНН → домен: владельцы дубль-сайтов (сайт остаётся только у них)."""
    known = {}
    f = BAZA_DIR / "known_sites.csv"
    if f.exists():
        with f.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "ИНН":
                    known[rr[0].strip()] = site_dom(rr[1])
    return known


def clear_shared_sites(rows):
    """Дубль-сайт (один домен на ≥3 разных ИНН) — не собственный сайт конторы
    (mc.ru = Металлсервис, а налип на 79 фирм). Убираем у всех, кроме владельца из
    baza/known_sites.csv. Иначе один сайт портит вердикт и обзор десяткам фирм."""
    shared = shared_site_domains(rows)
    if not shared:
        return 0
    known = load_known_sites()
    scols = ("Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: склад-маркер",
             "Сайт: дропшип", "Сайт: витрина", "Сайт: конструктор", "Сайт: услуги", "Сайт: маркер")
    n = 0
    for r in rows:
        dom = site_dom(r.get("Сайт") or "")
        if not dom or dom not in shared:
            continue
        if known.get((r.get("ИНН") or "").strip()) == dom:
            continue
        r["Сайт"] = ""
        for c in scols:
            r[c] = ""
        n += 1
    return n


def stage_verdict(rows, labels, b_cities, b_site, glob_labels=None, inn_labels=None):
    glob_labels = glob_labels or {}
    inn_labels = inn_labels or {}
    ov_inn, ov_nc, ov_dom = load_overrides()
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
        # унаследованным по бренду городам верим ТОЛЬКО если у самой конторы есть
        # активность — иначе пустышка-однофамилец крупной сети оседлает её города
        # (ООО «Металл-Сервис», 0 выручки/2 штат → «сеть 19 городов»).
        try:
            _vyr_r = float(r.get("Выручка, млн") or 0)
        except (ValueError, TypeError):
            _vyr_r = 0.0
        try:
            _sht_r = int(r.get("Штат") or 0)
        except (ValueError, TypeError):
            _sht_r = 0
        # активность — только СВОИ факты (выручка/штат по ИНН, свои филиалы, своя точка).
        # Сайт и города бренда НЕ считаем — они наследуются и пустышку не выдают.
        own_active = _vyr_r > 0 or _sht_r > 3 or branch > 0 or pts > 0
        has_net = branch >= 5 or (len(net_cities) >= 3 and own_active)
        site = r.get("Сайт") or lookup_pref(b_site, nb) or ""
        if site and not r.get("Сайт"):
            r["Сайт"] = site
        # чужой сайт (verify_sites: «llm: нет») — его сортамент/склад/услуги
        # НЕ работают на эту строку (тёзки, наследование по бренду, ошибка добора)
        if (r.get("Сайт: проверка") or "").lower().startswith("llm: нет"):
            r["Сайт: сортамент"], r["Сайт: городов"] = 0, 0
            r["Сайт: склад"], r["Сайт: услуги"] = "", ""
        try:
            n_ok, share = int(r.get("ОКВЭДов") or 0), int(r.get("Непроф.%") or 0)
        except (ValueError, TypeError):
            n_ok, share = 0, 0
        musor = n_ok > 15 and share > 50
        _vitrina_regex = (r.get("Сайт: сортамент") or 0) >= 5 and (r.get("Сайт: городов") or 0) >= 8 \
            or (r.get("Сайт: конструктор") == "да" and (r.get("Сайт: городов") or 0) >= 4)
        vitrina = (_vitrina_regex or r.get("Сайт: витрина") == "да") \
            and r.get("Сайт: склад") != "да" \
            and not (r.get("В скелете 46.72") and "близнец" not in (r.get("Сайт: маркер") or ""))
        why = []

        r["Тёзок"] = name_cnt[nrm(r["Название"])] if name_cnt[nrm(r["Название"])] > 1 else ""
        # 00. ручная ревизия мастер-базы — самый высокий приоритет
        ov = override_of(r, ov_inn, ov_nc, ov_dom)
        if ov:
            r["Вердикт"] = ov
            r["Почему"] = "ревизия мастер-базы"
            continue
        # 0а. глобальный бренд-список (сетевые витрины и т.п.)
        gl = lookup_pref(glob_labels, nb) if nb else None
        if gl:
            r["Вердикт"] = {"да": "поставщик", "нет": "не то",
                            "перекуп": "перекуп?"}.get(gl.split(",")[0].strip(), "перекуп?")
            r["Почему"] = f"глобальная метка: {gl}"
            continue
        # 0. ручная метка — закон. Приоритет: по ИНН (точно, различает тёзок —
        #    четыре «ООО «МЕТАКОМ»» с разными ИНН) → по полному имени → по бренду
        #    (метка «БСМ» ловит и «ООО «БСМ»»).
        rinn = (r.get("ИНН") or "").strip()
        lab = (inn_labels.get(rinn) if rinn else None) \
            or labels.get(nrm(r["Название"])) or (labels.get(nrm(nb)) if nb else None)
        if lab:
            r["Вердикт"] = {"да": "поставщик", "нет": "не то",
                            "перекуп": "перекуп?"}.get(lab.split(",")[0].strip(), "кандидат")
            r["Почему"] = f"ручная метка: {lab}"
            continue
        # 0б. чёрный список директоров (общие учредители витрин) — ПОСЛЕ меток
        dir_nb = nrm(r.get("Руководитель") or "")
        if dir_nb and dir_nb in black_dirs:
            r["Вердикт"] = "перекуп?"
            r["Почему"] = f"общий директор с витриной: {black_dirs[dir_nb]}"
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
        
        # Новое правило: обработка по ОКВЭД 25.6x
        okved = (r.get("Осн.ОКВЭД") or "").strip()
        if okved.startswith("25.6"):
            r["Вердикт"], r["Почему"] = "обработка", "обработка металла (ОКВЭД 25.6x)"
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
            if r.get("Сайт: витрина") == "да" and not _vitrina_regex:
                r["Почему"] = "сайт-витрина (llm): перекуп-прокладка, доказанного склада нет"
            else:
                r["Почему"] = f"сайт-витрина: {r['Сайт: сортамент']} групп, {r['Сайт: городов']} городов, склада нет"
            continue
        # 4б. e-metall — подтверждённый поставщик (гарантия владельца: на e-metall
        #     размещаются поставщики). Метки/overrides/витрины/мёртвые уже отсеяны выше.
        if r.get("Е-Металл"):
            r["Вердикт"] = "поставщик"
            r["Почему"] = ", ".join(why + ["e-metall — поставщик"]) if why else "e-metall — поставщик"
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
        if r.get("23met"):
            why.append("грузит прайсы на 23met")
        if r["Источник"] == "каталог":
            r["Вердикт"] = "кандидат"
            r["Почему"] = ", ".join(why + ["каталог"])
            continue
        if pts >= 2 or site or r["В скелете 46.72"]:
            extra = "; сайт: склад, узкий сортамент" if (r.get("Сайт: склад") and (r.get("Сайт: сортамент") or 9) <= 4) else ""
            r["Вердикт"] = "кандидат"
            r["Почему"] = ", ".join(why + ["точки/сайт/скелет"]) + extra
            continue
        r["Вердикт"], r["Почему"] = "перекуп?", ", ".join(why + ["одна точка, без сигналов"])

    # финальный слой: штат и оборотка (правила Никиты)
    # МЕТКИ НЕПРИКАСАЕМЫ: строки с ручной/глобальной меткой финслой не трогает
    STOP_OKVED = ("46.71", "46.73", "38.32", "25.6")  # стоп-лист ОКВЭД
    for r in rows:
        if (r["Почему"] or "").startswith(("ручная метка", "глобальная метка", "общий директор")):
            continue
            
        # Проверка на стоп-лист ОКВЭД
        okved = (r.get("Осн.ОКВЭД") or "").strip()
        is_stop_okved = any(okved.startswith(code) for code in STOP_OKVED)
        
        try:
            shtat = int(r.get("Штат") or 0)
        except ValueError:
            shtat = 0
        vyr = r.get("Выручка, млн")
        vyr = float(vyr) if vyr not in ("", None) else None
        
        # Для стоп-листа ОКВЭД запрещаем повышение вердикта
        if not is_stop_okved:
            if r["Вердикт"] in ("перекуп?", "кандидат", "реестр: не подтверждён") and shtat > 5:
                if r["Вердикт"] != "кандидат":
                    r["Вердикт"] = "кандидат"
                elif r["Источник"] != "каталог":
                    r["Вердикт"] = "поставщик"
                r["Почему"] += f"; штат {shtat} — склад-признак"
            
            if vyr is not None and vyr >= 1000:
                if r["Вердикт"] == "кандидат" and r["Источник"] != "каталог":
                    r["Вердикт"] = "поставщик"
                    r["Почему"] += f"; выручка {int(vyr)} млн"
                elif r["Вердикт"] == "перекуп?":
                    r["Почему"] += f"; крупный (выручка {int(vyr)} млн), но перекуп-признаки"
        
        # Понижение вердикта для малой оборотки применяем всегда
        if r["Вердикт"] == "кандидат" and vyr is not None and vyr < 50 and shtat <= 5:
            r["Вердикт"] = "перекуп?"
            r["Почему"] += f"; оборотка {vyr} млн — мало"

    # --- НЕПРОФИЛЬ ПО ОСН.ОКВЭД: стройка/инжиниринг/машины и фабрикация-по-имени →
    #     «не то (потенциальный клиент)». Только авто-строки (разметка неприкосновенна),
    #     иммунитет: сеть/e-metall/имя-поставщик. Заводы-производители металла (24.x) —
    #     остаются поставщиком с пометкой «завод». См. rules.md §8в.
    CLIENT_OKVED = ("41", "42", "43", "71", "72", "74", "46.69", "28.", "33.")
    NAME_FAB = ("КОНСТРУКЦ", "МЕТАЛЛОСТРОЙ", "МОНТАЖ", "МЕХАНИЧЕСК", "ПРИБОРН", "ИНЖЕНЕРН")
    NAME_SUPP = ("МЕТАЛЛОПРОКАТ", "МЕТАЛЛОБАЗА", "МЕТАЛЛОТОРГ", "ПРОКАТ", "МЕТАЛЛСЕРВИС", "МЕТАЛЛОСЕРВИС")
    # негативная рубрика 2ГИС → клиент, НО только если рядом нет «прокат/металлобаза»
    # (торговец, предлагающий заодно резку/обработку — это поставщик, рубрика не приговор).
    NEG_RUB = ("металлообработк", "монтаж", "строительств", "металлоконструкц", "механическ", "станочн")
    POS_RUB = ("металлопрокат", "прокат", "металлобаз", "склад")
    shared_doms = shared_site_domains(rows)   # общие/сетевые сайты — сигналу не верим
    for r in rows:
        if (r["Почему"] or "").startswith(("ревизия", "ручная метка", "глобальная", "общий директор")):
            continue
        ok = (r.get("Осн.ОКВЭД") or "").strip()
        nmn = nrm(r["Название"])
        rub = (r.get("Рубрики") or "").lower()
        if r["Вердикт"] == "поставщик" and ok.startswith("24.") and "завод" not in (r["Почему"] or ""):
            r["Почему"] = (r["Почему"] + "; завод-производитель") if r["Почему"] else "завод-производитель"
        if r["Вердикт"] not in ("поставщик", "кандидат"):
            continue
        if r.get("Города сети") or "сеть (" in (r["Почему"] or "") or r.get("Е-Металл") == "да" \
                or any(k in nmn for k in NAME_SUPP):
            continue
        neg_rub = any(k in rub for k in NEG_RUB) and not any(k in rub for k in POS_RUB)
        # сайт-классификатор: строит/монтаж/фабрикация на сайте → клиент,
        # НО прощаем явного торговца (склад + сортамент ≥3 на сайте — он и продаёт).
        try:
            _sort = int(r.get("Сайт: сортамент") or 0)
        except (ValueError, TypeError):
            _sort = 0
        site_stroy = r.get("Сайт: услуги") == "монтаж/стройка" \
            and not (r.get("Сайт: склад") == "да" and _sort >= 3) \
            and site_dom(r.get("Сайт")) not in shared_doms
        if ok.startswith(CLIENT_OKVED) or (ok.startswith("25.") and any(k in nmn for k in NAME_FAB)) \
                or neg_rub or site_stroy:
            r["Вердикт"] = "не то"
            if site_stroy and not (ok.startswith(CLIENT_OKVED) or neg_rub):
                why = "сайт: монтаж/стройка/изготовление, не торговля"
            elif neg_rub:
                why = "рубрика: обработка/монтаж, не поставщик"
            else:
                why = f"непрофиль ({ok or 'фабрикация'})"
            r["Почему"] = f"{why} — потенциальный клиент"

    # --- ПОВЫШЕНИЕ ПО САЙТУ (симметрия §8г): своя (НЕ общая) страница со складом и
    #     глубоким сортаментом → поставщик, даже при малой обороткой. Вытаскивает
    #     нишевиков-складовиков, которых финслой заклеймил перекупом. См. rules.md §8е.
    #     Только слабые «перекуп?/кандидат»; метки/директора/витрины не трогаем.
    for r in rows:
        if r["Вердикт"] not in ("перекуп?", "кандидат"):
            continue
        why_l = (r["Почему"] or "").lower()
        if any(k in why_l for k in ("метка", "директор", "витрин", "ревизия", "глобальн")):
            continue
        if r.get("Сайт: витрина") == "да":
            continue  # llm признала прокладку перекупа — склад ей не в счёт
        dom = site_dom(r.get("Сайт"))
        if not dom or dom in shared_doms:
            continue
        try:
            _srt = int(r.get("Сайт: сортамент") or 0)
        except (ValueError, TypeError):
            _srt = 0
        if r.get("Сайт: склад") == "да" and _srt >= 3 and r.get("Сайт: услуги") != "монтаж/стройка":
            r["Вердикт"] = "поставщик"
            r["Почему"] = f"сайт: склад + сортамент {_srt} групп — торговля со склада"


# ================== MAIN ==================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--region", default="", help="область для реестрового потока")
    ap.add_argument("--no-dadata", action="store_true")
    ap.add_argument("--no-sites", action="store_true")
    ap.add_argument("--no-dobor", action="store_true", help="пропустить добор сайтов через SearXNG")
    ap.add_argument("--no-catalog", action="store_true", help="пропустить каталоги (e-metall)")
    ap.add_argument("--no-gis", action="store_true",
                    help="пропустить 2ГИС (например, ключ недействителен) — только реестр")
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
    if args.no_gis:
        print("[1/7] 2ГИС: пропущен (--no-gis)")
        rows = []
    else:
        rows = collect_map(city)
    for r in rows:                       # ИНН брендов из накопленной базы
        if not r["ИНН"]:
            r["ИНН"] = lookup_pref(b_inn, r["Бренд"]) or ""
    known = {r["ИНН"] for r in rows if r["ИНН"]}
    rows += collect_registry(args.region, city, known)
    # seeds — вручную внесённые конторы (дедуп по ИНН и бренду, чтобы не задвоить)
    seed_rows = collect_seeds(city)
    if seed_rows:
        have_inn = {r["ИНН"] for r in rows if r["ИНН"]}
        have_brand = {r["Бренд"] for r in rows}
        added = 0
        for s in seed_rows:
            if (s["ИНН"] and s["ИНН"] in have_inn) or s["Бренд"] in have_brand:
                continue
            rows.append(s)
            have_inn.add(s["ИНН"])
            have_brand.add(s["Бренд"])
            added += 1
        print(f"    seeds: {len(seed_rows)} в файле, +{added} новых в сбор (остальные уже собраны)")
    emetall_inns = {}
    if not args.no_catalog:
        ver = BAZA_DIR / "emetall_verified.csv"
        if ver.exists():
            known_brands = {r["Бренд"] for r in rows}
            n_new = n_flag = 0
            with ver.open(encoding="utf-8-sig") as fh:
                for vr in csv.DictReader(fh, delimiter=";"):
                    inn = (vr.get("ИНН") or "").strip()
                    nb = brand_of(vr.get("Название") or "", city)
                    if inn:
                        emetall_inns[inn] = vr
                    same_city = (vr.get("Город") or "").lower().startswith(city.lower()[:6])
                    if not same_city:
                        continue
                    if nb in known_brands:
                        n_flag += 1
                        continue
                    rows.append({
                        "Название": vr.get("Название") or "", "Бренд": nb, "Город": city,
                        "Источник": "каталог", "_toks": [], "_metal": True, "_obrab": False,
                        "Точек": "", "Филиалов сети": "", "Адреса": "", "Рубрики": "e-metall verified",
                        "Сайт": "", "Телефоны": vr.get("Телефоны") or "",
                        "ИНН": inn, "Статус": "", "Осн.ОКВЭД": "",
                    })
                    n_new += 1
            print(f"[3/7] Каталог e-metall (verified, 28 по стране): +{n_new} в городе, флагов {n_flag}")
        else:
            print("[3/7] Каталог: baza/emetall_verified.csv не найден — пропуск")
        # 23met: фирмы города, грузящие прайсы (сильный «да»-сигнал)
        m23 = BAZA_DIR / f"23met_{city.lower()}.csv"
        if m23.exists():
            known_brands2 = {r["Бренд"] for r in rows}
            n23_new = n23_flag = 0
            with m23.open(encoding="utf-8-sig") as fh:
                for vr in csv.DictReader(fh, delimiter=";"):
                    nb = brand_of(vr.get("Название") or "", city)
                    hit = None
                    for rr in rows:
                        if rr["Бренд"] == nb or (len(nb) >= 5 and (rr["Бренд"].startswith(nb) or nb.startswith(rr["Бренд"]))):
                            hit = rr
                            break
                    if hit is not None:
                        hit["23met"] = "да"
                        if vr.get("Телефон") and not hit.get("Телефоны"):
                            hit["Телефоны"] = vr["Телефон"]
                        n23_flag += 1
                        continue
                    rows.append({
                        "Название": vr.get("Название") or "", "Бренд": nb, "Город": city,
                        "Источник": "каталог", "_toks": [], "_metal": True, "_obrab": False,
                        "Точек": "", "Филиалов сети": "", "Адреса": "", "Рубрики": "23met (прайсы)",
                        "Сайт": "", "Телефоны": vr.get("Телефон") or "",
                        "ИНН": "", "Статус": "", "Осн.ОКВЭД": "", "23met": "да",
                    })
                    n23_new += 1
            print(f"      23met ({city}): +{n23_new} новых, {n23_flag} флагов «грузит прайсы»")
        # e-metall marketplace sellers (вся страна, фильтр по городу)
        ems = BAZA_DIR / "emetall_sellers.csv"
        if ems.exists():
            known_brands3 = {r["Бренд"] for r in rows}
            nem = 0
            with ems.open(encoding="utf-8-sig") as fh:
                for vr in csv.DictReader(fh, delimiter=";"):
                    if (vr.get("Город") or "").lower() != city.lower():
                        continue
                    nb = brand_of(vr.get("Название") or "", city)
                    if not nb or nb in known_brands3:
                        continue
                    known_brands3.add(nb)
                    rows.append({
                        "Название": vr.get("Название") or "", "Бренд": nb, "Город": city,
                        "Источник": "каталог", "_toks": [], "_metal": True, "_obrab": False,
                        "Точек": "", "Филиалов сети": "", "Адреса": "", "Рубрики": "e-metall marketplace",
                        "Сайт": "", "Телефоны": "",
                        "ИНН": "", "Статус": "", "Осн.ОКВЭД": "",
                    })
                    nem += 1
            print(f"      e-metall marketplace: +{nem} продавцов города")
    for r in rows:
        r["Е-Металл"] = "да" if (r["ИНН"] and r["ИНН"] in emetall_inns) \
            or "e-metall" in (r.get("Рубрики") or "").lower() else ""
        r.setdefault("Руководитель", "")

    # ОБОГАЩЕНИЕ
    if not args.no_dadata:
        stage_dadata(rows, city)
    # дедуп каталога по ИНН (теперь ИНН есть у всех): дубль сливается в оригинал
    by_inn = {}
    dedup = []
    for r in rows:
        if r["Источник"] != "каталог":
            if r["ИНН"]:
                by_inn.setdefault(r["ИНН"], r)
            dedup.append(r)
    merged_n = 0
    for r in rows:
        if r["Источник"] != "каталог":
            continue
        orig = by_inn.get(r["ИНН"]) if r["ИНН"] else None
        if orig is not None:
            if "e-metall" in (r.get("Рубрики") or "").lower():
                orig["Е-Металл"] = "да"
            if r.get("23met"):
                orig["23met"] = r["23met"]
            if r.get("Телефоны") and not orig.get("Телефоны"):
                orig["Телефоны"] = r["Телефоны"]
            merged_n += 1
        else:
            dedup.append(r)
    if merged_n:
        print(f"      каталог: {merged_n} дублей слито с картой/реестром по ИНН")
    rows = dedup
    stage_dump(rows)
    # Города фед.значения (Москва, СПб): DaData отдаёт city=null → Город пустой.
    # Всё, что собрано в прогоне этого города, к нему и относится — проставляем.
    for r in rows:
        if not (r.get("Город") or "").strip():
            r["Город"] = city
    sites_seed = load_sites_seed()   # ранее добранные сайты по ИНН — не ищем заново
    for r in rows:
        for col in ("Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: склад-маркер",
                    "Сайт: дропшип", "Сайт: витрина", "Сайт: конструктор", "Сайт: услуги",
                    "Сайт: маркер", "Сайт: добор", "Сайт: проверка", "E-mail (сайт)"):
            r.setdefault(col, "")
        if not r.get("Сайт"):
            inn = (r.get("ИНН") or "").strip()
            s = (sites_seed.get(inn) if inn else None) or lookup_pref(b_site, r["Бренд"])
            if s:
                r["Сайт"] = s

    # МЕТКИ (нужны уже для предварительного вердикта)
    labels = {}
    glob_labels = {}
    gf = LABELS_DIR / "_global.csv"
    if gf.exists():
        with gf.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Бренд":
                    glob_labels[nrm(rr[0])] = rr[1].strip()
    lf = LABELS_DIR / f"{city.lower()}.csv"
    inn_labels = {}   # 3-я колонка ИНН → метка бьёт точно в юрлицо (для тёзок)
    if lf.exists():
        with lf.open(encoding="utf-8-sig") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "Название":
                    if len(rr) >= 3 and rr[2].strip():
                        inn_labels[rr[2].strip()] = rr[1].strip()
                    else:
                        labels[nrm(rr[0])] = rr[1].strip()

    # СИНЕРГИЯ: предварительный вердикт → добор сайтов целевым → анализ сайтов → финальный вердикт.
    # Так классификатор сайта (§8г) видит и добор'нные сайты и может увести монтажников в клиенты.
    if not args.no_sites:
        stage_verdict(rows, labels, b_cities, b_site, glob_labels, inn_labels)  # предварительный
        if not args.no_dobor:
            stage_find_sites(rows)
        stage_sites(rows)
        cleared = clear_shared_sites(rows)   # дубль-сайты (mc.ru на 79 фирм) → владельцу
        if cleared:
            print(f"[6b/7] Дубль-сайты вычищены: {cleared} (общий домен ≥3 ИНН, оставлены владельцам)")
        try:
            import verify_sites
            verify_sites.stage(rows)         # принадлежность сайта: ИНН → телефон → LLM
        except Exception as e:
            print(f"[6в/7] Проверка сайтов пропущена: {type(e).__name__} {e}")
    stage_verdict(rows, labels, b_cities, b_site, glob_labels, inn_labels)      # финальный
    print(f"[7/7] Вердикты: {dict(Counter(r['Вердикт'] for r in rows))}")

    # ВЫВОД
    order = {"поставщик": 0, "кандидат": 1, "перекуп?": 2, "обработка": 3,
             "реестр: не подтверждён": 4, "не то": 5}
    rows.sort(key=lambda r: (order.get(r["Вердикт"], 9), r["Название"]))
    cols = ["Вердикт", "Название", "Бренд", "Город", "Источник", "Почему", "ИНН", "Статус",
            "Осн.ОКВЭД", "В скелете 46.72", "ОКВЭДов", "Непроф.%", "Точек", "Филиалов сети",
            "Адреса", "Рубрики", "Сайт", "Телефоны", "E-mail (сайт)",
            "Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: склад-маркер", "Сайт: дропшип",
            "Сайт: витрина", "Сайт: конструктор", "Сайт: услуги", "Сайт: маркер", "Сайт: добор",
            "Сайт: проверка",
            "Выручка, млн", "Штат", "Е-Металл", "23met", "Руководитель", "Тёзок"]
    out = HERE / f"voronka_{city.lower()}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"Готово: {out.name} ({len(rows)} строк)")

    # мастер-база: слияние (свежий прогон побеждает, сети склеиваются, дубли не рождаются)
    master_save(master, rows, cols, city)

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
