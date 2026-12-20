# -*- coding: utf-8 -*-
"""Сборщик каталогов: 23met (по городу, с ценами) и e-metall (продавцы).

Вежливый темп + длинные передышки, кэш страниц (повтор не дёргает сеть),
запись результатов даже при Ctrl+C.

23met:
    py -3 collect_catalogs.py --source 23met --sub nsk --city Новосибирск
    --per-vid 2   позиций на вид ассортимента (0 = ВСЕ, ночной полный прайс)
  Выход: baza/23met_<город>.csv (фирмы+телефоны),
         baza/23met_prices_<город>.csv (позиция;марка;цена;фирма),
         baza/23met_depth_<город>.csv (глубина сортамента по фирмам).

e-metall:
    py -3 collect_catalogs.py --source emetall
  Выход: baza/emetall_sellers.csv (название;город;категория).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
BAZA = HERE / "baza"
CACHE = HERE / "cache"
BAZA.mkdir(exist_ok=True)
CACHE.mkdir(exist_ok=True)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
DELAY = (25.0, 40.0)          # пауза между страницами (23met строгий — щедрее)
REST_EVERY = 10               # каждые N живых запросов — длинная передышка
REST = (240.0, 420.0)         # длинная передышка, 4–7 мин
# Умный откат именно на 429 (сервер сказал «too many» — секундами не отделаться):
COOLDOWN_429 = (300, 900)     # 1-й 429 → 5 мин, 2-й подряд → 15 мин, 3-й → стоп


class Stop(Exception):
    pass


def make_fetcher(cache_file):
    cache = {}
    if cache_file.exists():
        for line in cache_file.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["u"]] = o["h"]
            except Exception:
                pass
    state = {"fails": 0, "live": 0, "hits429": 0}

    def fetch(url):
        if url in cache:
            return cache[url], True
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru"})
        while True:                        # внутренний цикл: 429 остывает и ПОВТОРЯЕТ ту же страницу
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    html = r.read(900_000).decode("utf-8", errors="ignore")
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    state["hits429"] += 1
                    if state["hits429"] >= 3:
                        raise Stop("429 три раза подряд — сервер держит окно закрытым; "
                                   "продолжи через час, кэш всё помнит")
                    cool = COOLDOWN_429[min(state["hits429"] - 1, len(COOLDOWN_429) - 1)]
                    print(f"      [429] лимит окна — остываю {cool // 60} мин "
                          f"(попытка {state['hits429']}/2), потом повторю страницу...", flush=True)
                    time.sleep(cool)
                    continue               # та же страница ещё раз
                state["fails"] += 1
                time.sleep(random.uniform(*DELAY))
                if state["fails"] >= 4:
                    raise Stop(f"сервер отдаёт ошибки подряд ({e}) — продолжи позже, кэш всё помнит")
                raise
            except Exception as e:
                state["fails"] += 1
                time.sleep(random.uniform(*DELAY))
                if state["fails"] >= 4:
                    raise Stop(f"сервер отдаёт ошибки подряд ({e}) — продолжи позже, кэш всё помнит")
                raise
        state["fails"] = 0
        state["hits429"] = 0               # успешный ответ — счётчик 429 обнуляем
        state["live"] += 1
        cache[url] = html
        with cache_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"u": url, "h": html}, ensure_ascii=False) + "\n")
        if state["live"] % REST_EVERY == 0:
            rest = random.uniform(*REST)
            print(f"      ...передышка {int(rest)} c (живых страниц: {state['live']})", flush=True)
            time.sleep(rest)
        else:
            time.sleep(random.uniform(*DELAY))
        return html, False

    return fetch


# ================== 23MET ==================

M23_CATS = ["/price", "/price_nerzh", "/price_aluminium", "/price_bronza", "/price_latun",
            "/price_med", "/price_titan", "/price_cink", "/price_nikel"]
FIRM_RE = re.compile(r'<a[^>]*href="(/firm/[a-z0-9_-]+)"[^>]*>([^<]{2,60})</a>'
                     r'(?:\s*<a class="tel_link" href="tel:([+\d]+)")?')

# Порядок обхода видов внутри категории. 23met банит после ~25 страниц/час,
# поэтому важно ПЕРВЫМИ пройти прокат (там продавцы), а фитинги-трубопроводную
# арматуру (заглушки/задвижки/клапаны — не наш профиль, +0 фирм) пропустить совсем.
M23_PROKAT = ("armatura", "list", "krug", "kvadrat", "ugolok", "shveller", "balka",
              "truba", "polosa", "lenta", "provoloka", "katanka", "shestigrannik",
              "rulon", "setka", "profil", "shina", "rels", "dvutavr", "kvadr")
M23_SKIP = ("zaglyshka", "zaglushka", "zadvizhka", "ventil", "klapan", "zatvor",
            "kompensator", "flanec", "flancev", "otvod", "trojnik", "troynik",
            "perekhod", "vibrokompensator", "vtylka", "vtulka", "bochonok", "kran",
            "shpunt", "opory", "ballon", "drob", "elektrod", "svarochn", "sehndvich",
            "sendvich", "metallocherepica", "profnastil", "shurup", "krepezh",
            "poroshki", "slitki", "zatvor", "anody", "otlivki", "pokovka", "zagotovki")


def vid_rank(vid):
    """None → пропустить (фитинг/не профиль); число → приоритет (меньше = раньше)."""
    s = vid.lower()
    if any(k in s for k in M23_SKIP):
        return None
    for i, k in enumerate(M23_PROKAT):
        if k in s:
            return i
    return len(M23_PROKAT)  # незнакомый вид — после проката, но не пропускаем


def order_vids(vids):
    ranked = [(vid_rank(v), v) for v in vids]
    keep = [(r, v) for r, v in ranked if r is not None]
    skipped = len(vids) - len(keep)
    ordered = [v for _, v in sorted(keep, key=lambda x: x[0])]
    return ordered, skipped


def collect_23met(sub, city, per_vid):
    fetch = make_fetcher(CACHE / f"23met_{sub}.jsonl")
    base = f"https://{sub}.23met.ru"
    firms, prices = {}, []

    def eat(html):
        got = 0
        for row in re.finditer(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            tr = row.group(1)
            fm = FIRM_RE.search(tr)
            if not fm:
                continue
            slug, name, tel = fm.group(1), fm.group(2).strip(), fm.group(3) or ""
            if slug not in firms:
                firms[slug] = {"name": name, "tel": tel}
                got += 1
            elif tel and not firms[slug]["tel"]:
                firms[slug]["tel"] = tel
            cost = re.search(r'class="cost">([\d\s\xa0]+)<', tr)
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if cost and cells:
                prices.append([cells[0], cells[1] if len(cells) > 1 else "",
                               re.sub(r"\D", "", cost.group(1)), name])
        return got

    try:
        for cat in M23_CATS:
            try:
                html, cached = fetch(base + cat)
            except Stop:
                raise
            except Exception as e:
                print(f"  {cat}: недоступен ({str(e)[:50]})")
                continue
            eat(html)
            vids = list(dict.fromkeys(re.findall(r'href="(' + cat + r'/[a-z0-9_]+)"', html)))
            vids, skipped = order_vids(vids)
            print(f"{cat}: видов ассортимента {len(vids)} (прокат вперёд, пропущено фитингов {skipped})"
                  + (" (кэш)" if cached else ""), flush=True)
            for vid in vids:
                try:
                    vhtml, _ = fetch(base + vid)
                except Stop:
                    raise
                except Exception:
                    continue
                eat(vhtml)
                sizes = list(dict.fromkeys(re.findall(r'href="(' + re.escape(vid) + r'/[^"/]+)"', vhtml)))
                if per_vid > 0:
                    sizes = sizes[:per_vid]
                for s in sizes:
                    try:
                        shtml, _ = fetch(base + s)
                    except Stop:
                        raise
                    except Exception:
                        continue
                    added = eat(shtml)
                    print(f"  {s}: +{added} фирм (всего {len(firms)}, цен {len(prices)})", flush=True)
    except KeyboardInterrupt:
        print("\n[Ctrl+C] Прервано — сохраняю собранное...")
    except Stop as e:
        print(f"\n[СТОП] {e} — сохраняю собранное...")

    out = BAZA / f"23met_{city.lower()}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Слаг", "Название", "Телефон", "Город"])
        for slug, v in sorted(firms.items()):
            w.writerow([slug.replace("/firm/", ""), v["name"], v["tel"], city])
    pout = BAZA / f"23met_prices_{city.lower()}.csv"
    with pout.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Позиция", "Марка", "Цена за т, руб", "Фирма"])
        w.writerows(prices)
    depth = Counter(p[3] for p in prices)
    dout = BAZA / f"23met_depth_{city.lower()}.csv"
    with dout.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Фирма", "Позиций с ценами"])
        for k, v in depth.most_common():
            w.writerow([k, v])
    print(f"Готово: {out.name} — {len(firms)} фирм | цен {len(prices)} | глубина — {dout.name}")


# ================== E-METALL ==================

# Город берём целиком: с дефисами (Санкт-Петербург, Ростов-на-Дону, Каменск-Уральский)
# и из двух слов (Нижний Новгород, Набережные Челны, Старый Оскол, Минеральные Воды).
# Второе слово через пробел — по белому списку, чтобы не хватать следующего продавца.
SELLER_RE = re.compile(
    r'((?:АО|ООО|ПАО|ЗАО|ИП)?\s?«[^«»]{2,50}»|[А-ЯЁ][\w-]{2,30}(?:\s[А-ЯЁ][\w-]{2,30}){0,2})'
    r'\s+г\.\s?'
    r'([А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]*)*(?:\s(?:Новгород|Челны|Тагил|Оскол|Луки|Воды|Посад))?)')


def collect_emetall():
    fetch = make_fetcher(CACHE / "emetall_sellers.jsonl")
    base = "https://e-metall.ru"
    sellers = {}
    try:
        html, _ = fetch(base + "/")
        cats = list(dict.fromkeys(re.findall(r'href="(/[a-z0-9-]+/)"', html)))
        skip = ("/postavshhiki/", "/searches/", "/orders/", "/cart/", "/profile/", "/postavka/",
                "/for-suppliers/", "/pro/", "/utility/", "/zajavki/", "/catalog/", "/blog/",
                "/about/", "/spravochnik-standartov/", "/kalkulyator-metalla/")
        cats = [c for c in cats if c not in skip][:60]
        print(f"категорий к обходу: {len(cats)}")
        for i, c in enumerate(cats, 1):
            try:
                chtml, cached = fetch(base + c)
            except Stop:
                raise
            except Exception as e:
                print(f"  {c}: недоступен ({str(e)[:40]})")
                continue
            text = re.sub(r"<[^>]+>", " ", chtml)
            got = 0
            for m in SELLER_RE.finditer(text):
                name = re.sub(r"\s+", " ", m.group(1)).strip(" «»")
                cty = m.group(2)
                if len(name) < 3 or name.lower() in ("показать", "выберите", "ваш"):
                    continue
                k = (name.upper(), cty)
                if k not in sellers:
                    sellers[k] = {"name": name, "city": cty, "cat": c.strip("/")}
                    got += 1
            print(f"  [{i}/{len(cats)}] {c}: +{got} (всего {len(sellers)})" + (" (кэш)" if cached else ""), flush=True)
    except KeyboardInterrupt:
        print("\n[Ctrl+C] Прервано — сохраняю собранное...")
    except Stop as e:
        print(f"\n[СТОП] {e} — сохраняю собранное...")

    out = BAZA / "emetall_sellers.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Название", "Город", "Категория-источник"])
        for v in sellers.values():
            w.writerow([v["name"], v["city"], v["cat"]])
    print(f"Готово: {out.name} — {len(sellers)} продавцов-городов")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, choices=["23met", "emetall"])
    ap.add_argument("--sub", help="поддомен города 23met: nsk, ekb, kazan...")
    ap.add_argument("--city", help="имя города для файла (23met)")
    ap.add_argument("--per-vid", type=int, default=2, help="позиций на вид (0 = все)")
    a = ap.parse_args()
    if a.source == "23met":
        if not a.sub or not a.city:
            ap.error("для 23met нужны --sub и --city")
        collect_23met(a.sub, a.city, a.per_vid)
    else:
        collect_emetall()
    return 0


if __name__ == "__main__":
    sys.exit(main())
