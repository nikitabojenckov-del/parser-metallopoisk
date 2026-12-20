#!/usr/bin/env python3
"""
СПК (spk.ru / <город>.spk.ru) — адаптер каталога.

Цены лежат прямо в HTML карточек категорий (без JS): у карточки цена за тонну
(product-card-2022__price-tn) и/или за штуку (price-current). Каталог плоский:
разделы вида /catalog/armatura-12/, /catalog/krug-100/. Берём только металлопрокат
(whitelist префиксов ниже) — кровля/фасад/водосток пропускаем.

Город = поддомен (spb.spk.ru — петербургские цены и остатки).

Запуск (из папки enrich):
  py -3 spk_catalog.py                          # СПб, с нуля/продолжить
  py -3 spk_catalog.py --fresh                  # сбросить checkpoint
  py -3 spk_catalog.py --max-seconds 1500       # стоп-бюджет, повтор продолжит
  py -3 spk_catalog.py --host ekaterinburg.spk.ru --inn 6670443123 --city Екатеринбург
"""
import argparse, csv, io, json, random, re, time
import html as html_lib
from pathlib import Path
from stateio import atomic_json_dump

import requests

import voronka as V
import parse_prices as PP

requests.packages.urllib3.disable_warnings()

META_PREFIXES = (
    "armatura", "balka", "katanka", "krug", "kvadrat", "metalloprokat",
    "polosa", "provoloka", "rabitsa", "setka-armaturnaya", "shestigrannik",
    "shveller", "sortovoy-prokat", "ugolok",
    "truba-b-sh", "truba-e-s", "truba-kh-d", "truba-nerzhaveyuschaya",
    "truba-ots", "truba-profilnaya", "truba-vgp",
    "list-g-k", "list-kh-k", "list-nlg", "list-rifl", "list-nerzhaveyuschiy",
    "lenta-kh-k", "lenta-nerzhaveyuschaya",
)
CAT_RE = re.compile(r'href="(/catalog/([a-z0-9_-]+)/)"')
CARD_RE = re.compile(
    r'product-card__title-link"\s+href="(/product/[^"]+)"\s*>\s*(.*?)</a>', re.S)
PRICE_TN_RE = re.compile(
    r'price-tn">\s*([\d\s\u00a0]+[.,]?\d*)\s*<span class="product-card-measure">\s*([^<]+?)\s*<', re.S)
PRICE_PC_RE = re.compile(
    r'price-current">\s*<div[^>]*>\s*([\d\s\u00a0]+[.,]?\d*)\s*<span class="product-card-measure">\s*([^<]+?)\s*<', re.S)
PAGES_RE = re.compile(r"[?&]page=(\d+)")

UNIT_MAP = {"Т": "тонна", "ШТ": "шт", "М": "метр", "М2": "м2", "КГ": "кг",
            "М.П.": "метр", "КВ.М": "м2"}


def to_price(s):
    t = re.sub(r"[\s\u00a0]", "", s).replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if 1 <= v <= 5_000_000 else None


def to_unit(s):
    u = s.upper().replace("₽/", "").strip().rstrip(".")
    return UNIT_MAP.get(u) or UNIT_MAP.get(u + ".")


class Spk:
    def __init__(self, host):
        self.base = f"https://{host}"
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": V.UA, "Accept-Language": "ru"})

    def get(self, path, tries=3):
        for t in range(tries):
            try:
                r = self.s.get(self.base + path, timeout=40, verify=False)
                if r.status_code == 200 and len(r.text) > 10000:
                    return r.text
                if r.status_code == 404:
                    return None          # раздела нет в этом городе — это не сбой
            except requests.RequestException:
                pass
            time.sleep(2 + 2 * t)
        return ""


def parse_cards(html):
    """карточки категории → [(href, name, price, unit)]

    Страница режется на блоки по обёртке карточки product-card-2022__wrap —
    внутри каждого блока ищутся ссылка-название и цены (за тонну/штуку)."""
    out = []
    blocks = html.split('product-card-2022__wrap')
    for blk in blocks[1:]:
        m = CARD_RE.search(blk)
        if not m:
            continue
        href, name = m.group(1), re.sub(r"\s+", " ", m.group(2)).strip()
        if not name:
            continue
        tn = PRICE_TN_RE.search(blk)
        pc = PRICE_PC_RE.search(blk)
        cand = []
        if tn:
            cand.append((to_price(tn.group(1)), to_unit(tn.group(2))))
        if pc:
            cand.append((to_price(pc.group(1)), to_unit(pc.group(2))))
        cand = [(p, u) for p, u in cand if p and u]
        if not cand:
            # «по запросу» в листинге — не выбрасываем: в карточке товара
            # цена часто есть (dimension-matrix, 2026-12-05: труба
            # профильная 100x100x3 в листинге «по запросу», внутри 6278.50)
            out.append((href, name, None, None))
            continue
        ton = [c for c in cand if c[1] == "тонна"]
        price, unit = (ton[0] if ton else cand[0])
        out.append((href, name, price, unit))
    return out


TOGGLE_RE = re.compile(r'data-product-measure-toggle="([^"]+)"')
MPRICE_RE = re.compile(
    r'data-type="m-price"[^>]*>\s*([\d\s\u00a0]+[.,]?\d*)', re.S)
MEASURE_RE = re.compile(r'product-card-measure">\s*₽/([^<]+?)\s*<')


def fetch_card_price(spk, href):
    """цена из карточки товара (для «по запросу» в листинге).

    Источник 1 — JSON в data-product-measure-toggle (price + measure.name);
    источник 2 — видимый блок data-type="m-price". Возвращает (price, unit)
    или (None, None)."""
    html_txt = spk.get(href)
    if not html_txt:
        return None, None
    best = None
    for raw in TOGGLE_RE.findall(html_txt):
        try:
            data = json.loads(html_lib.unescape(raw))
        except Exception:
            continue
        price = data.get("price")
        mname = ((data.get("measure") or {}).get("name") or "").lower()
        try:
            price = float(price)
        except (TypeError, ValueError):
            continue
        if not (1 <= price <= 5_000_000):
            continue
        if mname in ("т", "тн", "тонна"):
            return price, "тонна"
        best = best or (price, "шт")
    if best:
        return best
    m = MPRICE_RE.search(html_txt)
    if m:
        price = to_price(m.group(1))
        mu = MEASURE_RE.search(html_txt)
        unit = to_unit(mu.group(1)) if mu else None
        if price:
            return price, unit or "шт"
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="spb.spk.ru")
    ap.add_argument("--inn", default="7810880589")
    ap.add_argument("--city", default="Санкт-Петербург")
    ap.add_argument("--supplier", default="СПК")
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--fresh", action="store_true")
    args = ap.parse_args()

    outdir = V.BAZA_DIR / "prices" / args.inn
    outdir.mkdir(parents=True, exist_ok=True)
    # мультигородской режим: несколько поддоменов на один головной ИНН сети —
    # у каждого города свой csv и свой checkpoint, дефолт (spb) без суффикса
    sub = args.host.split(".")[0]
    suffix = "" if sub == "spb" else f"_{sub}"
    out_csv = outdir / f"spk_catalog{suffix}.csv"
    state_f = outdir / f"spk_state{suffix}.json"
    t0 = time.time()

    state = {"done_cats": [], "rows": []}
    if state_f.exists() and not args.fresh:
        state = json.load(open(state_f, encoding="utf-8"))
        print(f"продолжаю: категорий сделано {len(state['done_cats'])}, строк {len(state['rows'])}")

    spk = Spk(args.host)
    menu = spk.get("/catalog/metalloprokat/")
    if not menu:
        print("!! не удалось открыть каталог — проверь доступность", args.host)
        raise SystemExit(1)
    cats = sorted({slug for _, slug in CAT_RE.findall(menu)
                   if slug.startswith(META_PREFIXES)})
    print(f"металло-разделов в меню: {len(cats)}")

    done = set(state["done_cats"])
    rows = state["rows"]
    seen_cards = {(r["rawName"], r["Цена"], r["Ед"]) for r in rows}
    # кэш добора из карточек: «по запросу»-карточки повторяются в каждом
    # размерном фильтре (armatura, armatura-10, armatura-12…) — без кэша
    # дёргали бы одну карточку до 10 раз
    card_cache = {}
    fetched, skipped_dup_pages = 0, 0

    for ci, slug in enumerate(cats, 1):
        if slug in done:
            continue
        if args.max_seconds and time.time() - t0 > args.max_seconds:
            print("… стоп по таймеру, checkpoint сохранён")
            break
        html = spk.get(f"/catalog/{slug}/")
        if html is None:
            # 404 — раздел есть в общем меню, но не ведётся в этом городе
            done.add(slug)
            state.update(done_cats=sorted(done), rows=rows)
            atomic_json_dump(state, state_f)
            print(f"[{ci}/{len(cats)}] {slug:38} — нет в этом городе (404)")
            continue
        if not html:
            print(f"[{ci}/{len(cats)}] ! {slug} — нет ответа")
            continue
        fetched += 1
        max_page = max((int(p) for p in PAGES_RE.findall(html)), default=1)
        pages = {1: html}
        for p in range(2, max_page + 1):
            h2 = spk.get(f"/catalog/{slug}/?page={p}")
            if h2:
                pages[p] = h2
                fetched += 1
            time.sleep(random.uniform(0.8, 1.6))
        got = dug = no_price = 0
        for ph in pages.values():
            for href, name, price, unit in parse_cards(ph):
                if price is None:
                    # «по запросу» в листинге — добираем цену из карточки
                    if href in card_cache:
                        price, unit = card_cache[href] or (None, None)
                        if price is None:
                            continue      # уже знаем: цены нет
                    else:
                        price, unit = fetch_card_price(spk, href)
                        card_cache[href] = (price, unit) if price else None
                        time.sleep(random.uniform(0.5, 1.0))
                        if price is None:
                            no_price += 1
                            continue
                    dug += 1
                key = (name, f"{price:.2f}", unit)
                if key in seen_cards:
                    continue
                seen_cards.add(key)
                n0 = len(rows)
                PP.emit_row(rows, args.inn, args.supplier, "spk_catalog",
                            name, price, unit=unit)
                if len(rows) > n0:
                    rows[-1]["ГородСклада"] = args.city
                    rows[-1]["URL"] = args.host and f"https://{args.host}{href}"
                    got += 1
        done.add(slug)
        state.update(done_cats=sorted(done), rows=rows)
        atomic_json_dump(state, state_f)
        print(f"[{ci}/{len(cats)}] {slug:38} стр.{max_page} +{got:<4} "
              f"(из карточек {dug}, без цены {no_price}) всего {len(rows)}",
              flush=True)
        time.sleep(random.uniform(0.8, 1.6))

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена", "Ед",
            "Цена2", "Ед2", "Вес1м", "Происхождение", "ГородСклада", "URL"]
    with io.open(out_csv, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nпозиций: {len(rows)} | запросов: {fetched} | -> {out_csv}")
    if len(done) < len(cats):
        print(f"НЕ ЗАКОНЧЕНО: {len(cats) - len(done)} разделов впереди — запусти снова.")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
