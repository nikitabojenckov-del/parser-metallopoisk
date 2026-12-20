# -*- coding: utf-8 -*-
"""Сбор металлоторговцев города из 2ГИС (Catalog API). Только стандартная библиотека.

    python enrich_2gis.py --city Ангарск
    python enrich_2gis.py --city Братск --queries "металлопрокат,металлобаза,арматура"

Выход: 2gis_<город>.csv (+ .json с сырыми карточками).
Кэш: cache/gis_cache.jsonl — город+запрос+страница повторно не тратят квоту.
Счётчик: state/gis_total.cnt — суммарный расход демо-ключа (лимит в config.json,
демо-ключ 2ГИС ~1000 запросов на всё время + не более лимита в минуту).

Ограничения демо-ключа (проверено 19.07.2026): page_size<=10, page<=5 → максимум
50 результатов на запрос, contact_groups (телефоны/сайты) НЕ отдаются.
Скрипт написан так, что с платным ключом контакты подтянутся автоматически.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
CACHE = HERE / "cache"
STATE = HERE / "state"
CACHE.mkdir(exist_ok=True)
STATE.mkdir(exist_ok=True)

FIELDS = "items.point,items.adm_div,items.contact_groups,items.rubrics,items.org,items.address"
DEFAULT_QUERIES = ["металлопрокат", "металлобаза", "арматура", "труба стальная",
                   "лист стальной", "швеллер балка", "нержавеющая сталь",
                   "цветной металлопрокат", "уголок стальной", "метизы"]


def total_spent():
    p = STATE / "gis_total.cnt"
    return int(p.read_text()) if p.exists() else 0


def bump():
    (STATE / "gis_total.cnt").write_text(str(total_spent() + 1))


def cache_load():
    cache = {}
    f = CACHE / "gis_cache.jsonl"
    if f.exists():
        for line in f.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["k"]] = o["v"]
            except Exception:
                pass
    return cache


def cache_append(key, value):
    with (CACHE / "gis_cache.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"k": key, "v": value}, ensure_ascii=False) + "\n")


_last_req = [0.0]


def api(url):
    if total_spent() >= CFG.get("gis_total_limit", 950):
        raise SystemExit(f"[СТОП] Суммарный лимит 2ГИС-ключа исчерпан ({total_spent()}). Нужен платный ключ.")
    # не чаще ~7 запросов в секунду и с запасом от лимита в минуту
    wait = 0.15 - (time.time() - _last_req[0])
    if wait > 0:
        time.sleep(wait)
    with urllib.request.urlopen(url, timeout=20) as r:
        _last_req[0] = time.time()
        bump()
        return json.loads(r.read().decode())


def region_id(city, cache):
    key = f"region:{city.lower()}"
    if key in cache:
        return cache[key]
    j = api(f"https://catalog.api.2gis.com/2.0/region/search?q={urllib.parse.quote(city)}&key={CFG['gis_key']}")
    items = (j.get("result") or {}).get("items") or []
    if not items:
        raise SystemExit(f"2ГИС не знает город «{city}»")
    rid = items[0]["id"]
    cache[key] = rid
    cache_append(key, rid)
    print(f"Город {city} → проект 2ГИС id={rid} ({items[0].get('name')})")
    return rid


def search(q, rid, page, cache):
    key = f"items:{rid}:{q}:{page}"
    if key in cache:
        return cache[key], True
    u = (f"https://catalog.api.2gis.com/3.0/items?q={urllib.parse.quote(q)}&region_id={rid}"
         f"&page={page}&page_size=10&fields={FIELDS}&key={CFG['gis_key']}")
    j = api(u)
    err = (j.get("meta") or {}).get("error")
    result = {"total": 0, "items": []} if err else {
        "total": (j.get("result") or {}).get("total", 0),
        "items": (j.get("result") or {}).get("items") or []}
    cache[key] = result
    cache_append(key, result)
    return result, False


def contacts_of(it):
    phones, emails, sites = [], [], []
    for g in it.get("contact_groups") or []:
        for c in g.get("contacts") or []:
            v = c.get("value") or c.get("text") or ""
            if c.get("type") == "phone":
                phones.append(v)
            elif c.get("type") == "email":
                emails.append(v)
            elif c.get("type") == "website":
                sites.append(v)
    return phones, emails, sites


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--city", required=True)
    p.add_argument("--queries", default=",".join(DEFAULT_QUERIES))
    p.add_argument("--out", default=None)
    args = p.parse_args()
    queries = [q.strip() for q in args.queries.split(",") if q.strip()]

    cache = cache_load()
    print(f"Расход ключа до запуска: {total_spent()}/{CFG.get('gis_total_limit', 950)}")
    rid = region_id(args.city, cache)

    items = {}
    for q in queries:
        first, cached = search(q, rid, 1, cache)
        for it in first["items"]:
            items[it["id"]] = it
        pages = min(5, -(-first["total"] // 10))
        for pg in range(2, pages + 1):
            res, _ = search(q, rid, pg, cache)
            for it in res["items"]:
                items[it["id"]] = it
        print(f"  «{q}»: всего в 2ГИС {first['total']}, собрано страниц {max(pages,1)}"
              + (" (кэш)" if cached else ""))

    out_base = args.out or f"2gis_{args.city.lower()}"
    with open(HERE / f"{out_base}.json", "w", encoding="utf-8") as f:
        json.dump(list(items.values()), f, ensure_ascii=False)

    with open(HERE / f"{out_base}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Название", "Организация", "Филиалов у сети", "Рубрики", "Адрес", "Город",
                    "Телефоны", "E-mail", "Сайты", "Широта", "Долгота", "2ГИС id"])
        for it in items.values():
            phones, emails, sites = contacts_of(it)
            org = it.get("org") or {}
            city_name = next((d.get("name") for d in it.get("adm_div") or [] if d.get("type") == "city"), "")
            pt = it.get("point") or {}
            w.writerow([
                (it.get("name") or "").split(",")[0].strip(), org.get("name", ""),
                org.get("branch_count", ""),
                "; ".join(r.get("name", "") for r in it.get("rubrics") or []),
                it.get("address_name", ""), city_name,
                ", ".join(phones), ", ".join(emails), ", ".join(sites),
                pt.get("lat", ""), pt.get("lon", ""), it.get("id", ""),
            ])
    print(f"Готово: {out_base}.csv — {len(items)} точек. Расход ключа: {total_spent()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
