# -*- coding: utf-8 -*-
"""Обогащение через DaData (подсказки по организациям). Только стандартная библиотека.

Режимы:
  1) По названию+городу (поиск ИНН):
       python enrich_dadata.py --in companies.csv --out result.csv
     companies.csv: строки «Название;Город» (первая строка-заголовок допускается).
  2) По списку ИНН (актуализация статуса/данных):
       python enrich_dadata.py --inn-file inns.txt --out result.csv

Кэш: cache/dadata_cache.jsonl — повторный запрос того же названия/ИНН не тратит квоту.
Счётчик: state/dadata_YYYY-MM-DD.cnt — не даёт выйти за дневной лимит из config.json.
Ключ: enrich/config.json (dadata_key).

Логика выбора кандидата (как в пилоте 19.07.2026):
  город → город+металл-ОКВЭД → единственная действующая → металл-ОКВЭД → неоднозначно.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
CACHE = HERE / "cache"
STATE = HERE / "state"
CACHE.mkdir(exist_ok=True)
STATE.mkdir(exist_ok=True)

SUGGEST_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/party"
FIND_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
METAL_PREFIXES = ("46.7", "24", "25", "46.9", "46.1", "46.6")


def norm(s):
    return re.sub(r"[^а-яa-z0-9]", "", (s or "").lower().replace("ё", "е"))


def counter_path():
    return STATE / f"dadata_{dt.date.today().isoformat()}.cnt"


def spent_today():
    p = counter_path()
    try:
        return int(p.read_text().strip() or 0) if p.exists() else 0
    except (ValueError, OSError):
        return 0


def bump_counter():
    counter_path().write_text(str(spent_today() + 1))


def cache_load():
    cache = {}
    f = CACHE / "dadata_cache.jsonl"
    if f.exists():
        for line in f.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["k"]] = o["v"]
            except Exception:
                pass
    return cache


def cache_append(key, value):
    with (CACHE / "dadata_cache.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"k": key, "v": value}, ensure_ascii=False) + "\n")


def api(url, payload):
    if spent_today() >= CFG.get("dadata_daily_limit", 9500):
        raise SystemExit(f"[СТОП] Дневной лимит DaData исчерпан ({spent_today()}). Продолжи завтра — кэш всё помнит.")
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "Authorization": f"Token {CFG['dadata_key']}"})
    # Сеть шалит (TimeoutError, обрывы): до 4 попыток с нарастающей паузой.
    # Кэш снаружи всё равно помнит прогресс, но падать из-за одного
    # таймаута посреди тысяч компаний — не должны.
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                bump_counter()
                return json.loads(r.read().decode())
        except (TimeoutError, ConnectionError, OSError) as e:
            if attempt == 3:
                raise
            wait = 5 * (attempt + 1)
            print(f"      DaData: {type(e).__name__}, повтор {attempt + 1} "
                  f"через {wait} с", flush=True)
            time.sleep(wait)


def compact(sugg):
    d = sugg.get("data", {})
    addr = d.get("address") or {}
    a = addr.get("data") or {}
    return {
        "inn": d.get("inn") or "", "ogrn": d.get("ogrn") or "", "name": sugg.get("value") or "",
        "status": (d.get("state") or {}).get("status") or "",
        "okved": d.get("okved") or "",
        "city": a.get("city") or a.get("settlement") or "",
        "region": a.get("region_with_type") or "",
        "mgmt": (d.get("management") or {}).get("name") or "",
        "branch_count": d.get("branch_count", 0),
        "reg_date_ms": (d.get("state") or {}).get("registration_date", ""),
    }


def pick(suggs, city):
    nc = norm(city)
    active = [s for s in suggs if s["status"] == "ACTIVE"]
    city_hit = [s for s in active if nc and (norm(s.get("city")) == nc or nc in norm(s.get("region")))]
    if len(city_hit) == 1:
        return city_hit[0], "город"
    if len(city_hit) > 1:
        met = [s for s in city_hit if (s.get("okved") or "").startswith(METAL_PREFIXES)]
        if len(met) == 1:
            return met[0], "город+оквэд"
        return None, "неоднозначно"
    if len(active) == 1:
        return active[0], "единственная"
    if len(active) > 1:
        met = [s for s in active if (s.get("okved") or "").startswith("46.7")]
        if len(met) == 1:
            return met[0], "оквэд"
        return None, "неоднозначно"
    return None, "не найдено"


HEADERS = ["Запрос", "Город", "Как", "ИНН", "ОГРН", "Юрлицо", "Статус", "Осн.ОКВЭД",
           "Город юр.", "Регион", "Руководитель", "Филиалов"]


def row_of(query, city, how, c):
    c = c or {}
    return [query, city, how, c.get("inn", ""), c.get("ogrn", ""), c.get("name", ""),
            c.get("status", ""), c.get("okved", ""), c.get("city", ""), c.get("region", ""),
            c.get("mgmt", ""), c.get("branch_count", "")]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--in", dest="inp", help="CSV «Название;Город»")
    p.add_argument("--inn-file", help="файл со списком ИНН (по одному в строке)")
    p.add_argument("--out", default="dadata_result.csv")
    args = p.parse_args()
    if not args.inp and not args.inn_file:
        p.error("нужен --in или --inn-file")

    cache = cache_load()
    rows = []
    n_api = n_cache = 0

    if args.inp:
        items = []
        for line in Path(args.inp).read_text(encoding="utf-8-sig").splitlines():
            parts = [x.strip() for x in line.split(";")]
            if not parts or not parts[0] or parts[0].lower() in ("название", "name"):
                continue
            items.append((parts[0], parts[1] if len(parts) > 1 else ""))
        print(f"К поиску: {len(items)} (кэш: {len(cache)}, потрачено сегодня: {spent_today()})")
        for i, (name, city) in enumerate(items, 1):
            key = "q:" + norm(name)
            if key in cache:
                suggs = cache[key]; n_cache += 1
            else:
                resp = api(SUGGEST_URL, {"query": name, "count": 8})
                suggs = [compact(s) for s in resp.get("suggestions", [])]
                cache[key] = suggs
                cache_append(key, suggs)
                n_api += 1
                time.sleep(0.11)
            c, how = pick(suggs, city)
            rows.append(row_of(name, city, how, c))
            if i % 50 == 0:
                print(f"  {i}/{len(items)} (api {n_api}, кэш {n_cache})", flush=True)

    if args.inn_file:
        inns = [x.strip() for x in Path(args.inn_file).read_text(encoding="utf-8-sig").split() if x.strip()]
        print(f"К проверке по ИНН: {len(inns)}")
        for i, inn in enumerate(inns, 1):
            key = "i:" + inn
            if key in cache:
                suggs = cache[key]; n_cache += 1
            else:
                resp = api(FIND_URL, {"query": inn, "count": 3})
                suggs = [compact(s) for s in resp.get("suggestions", [])]
                cache[key] = suggs
                cache_append(key, suggs)
                n_api += 1
                time.sleep(0.11)
            c = suggs[0] if suggs else None
            rows.append(row_of(inn, "", "по ИНН" if c else "не найдено", c))
            if i % 50 == 0:
                print(f"  {i}/{len(inns)} (api {n_api}, кэш {n_cache})", flush=True)

    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(HEADERS)
        w.writerows(rows)
    print(f"Готово: {args.out} ({len(rows)} строк). API-запросов: {n_api}, из кэша: {n_cache}, "
          f"всего сегодня: {spent_today()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
