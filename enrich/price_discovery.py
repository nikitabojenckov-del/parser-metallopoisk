#!/usr/bin/env python3
"""
Разведка и скачивание прайсов поставщиков.

По каждому поставщику из мастер-базы (пилот / все) заходит на сайт и ищет прайс:
 - ФАЙЛ (xls/xlsx/pdf/csv) → скачивает в baza/prices/<ИНН>/
 - страница-КАТАЛОГ с ценами → сохраняет HTML в baza/prices/<ИНН>/price_page.html
Пишет манифест baza/prices_manifest.csv (ИНН;Поставщик;Сайт;Тип;URL прайса;Файлы;Заметка).

Гонять ЛОКАЛЬНО (IP пользователя; дата-центры сайты банят). Вежливый темп 3–6 с/сайт.
Переиспользует загрузчик воронки (voronka._fetch, UA, site_dom, BAZA_DIR).

Запуск (Windows):
  py -3 price_discovery.py                 # пилот: топ-25 по выручке (сайт + склад)
  py -3 price_discovery.py --limit 30
  py -3 price_discovery.py --all           # все поставщики целевых городов с сайтом
  py -3 price_discovery.py --inn 7802138775 7810561960
"""
import re, csv, sys, os, time, random, argparse, tempfile, urllib.parse, urllib.request
from pathlib import Path
from collections import Counter
import voronka as V  # _fetch, _text_of, site_dom, UA, BAZA_DIR (импорт безопасен: main под guard)

csv.field_size_limit(sys.maxsize)  # в манифесте попадаются огромные поля

BAZA = V.BAZA_DIR
OUT = BAZA / "prices"
MANIFEST = BAZA / "prices_manifest.csv"
TARGET = {"санкт-петербург", "колпино", "пушкин", "ломоносов", "иркутск"}

PRICE_WORDS = re.compile(r"прайс|price|прайс-?лист|прейскурант|скачать\s+прайс|цены|стоимость", re.I)
CAT_WORDS = re.compile(r"каталог|katalog|продукц|ассортимент|товары|our[-_]?products", re.I)
FILE_RE = re.compile(r"\.(xlsx?|pdf|csv)(?:$|\?)", re.I)
PRICEISH = re.compile(r"прайс|price|прейскурант|катал|price[-_]?list|стоимост", re.I)
# не-прайсовые документы (политика, оферта, договор, реквизиты, сертификат…) — исключаем
NOTPRICE = re.compile(r"politi|polic|soglas|oferta|dogovor|rekviz|sertif|licen|prezent|"
                      r"instrukc|garant|vozvrat|confiden|privacy|personal|soglash", re.I)
RUB_RE = re.compile(r"\d[\d  ]{2,}\s?(?:руб|₽|р\.\s*/?\s*т|р\.|руб/т|₽/т)", re.I)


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
    if not s:
        return ""
    return s if s.startswith("http") else "https://" + s.strip("/ ")


def fetch_any(url):
    """https, при неудаче http."""
    try:
        return V._fetch(url)
    except Exception:
        return V._fetch(url.replace("https://", "http://", 1))


def links_of(html, base):
    out = []
    for m in re.finditer(r'<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', html, re.I | re.S):
        href = urllib.parse.urljoin(base, m.group(1).strip())
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2))).strip()
        out.append((href, text))
    return out


def same_site(href, dom):
    hd = V.site_dom(href)
    return hd == dom or hd.endswith("." + dom) or dom.endswith("." + hd)


def price_hits(html):
    return len(RUB_RE.findall(V._text_of(html)))


def safe_name(url):
    name = urllib.parse.unquote(url.split("/")[-1].split("?")[0]) or "file"
    name = re.sub(r"[^\w.\- а-яёА-ЯЁ]+", "_", name)[:120]
    return name or "file"


def enc_url(url):
    """URL-кодирование пути/квери — ссылки с пробелами и кириллицей (напр. «Прайс-лист.xls»)."""
    p = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((p.scheme, p.netloc,
                                    urllib.parse.quote(p.path),
                                    urllib.parse.quote(p.query, safe="=&"), p.fragment))


def download(url, dest):
    req = urllib.request.Request(enc_url(url), headers={"User-Agent": V.UA, "Accept-Language": "ru"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = resp.read(40_000_000)
    dest.write_bytes(data)
    return len(data)


def discover(r):
    inn = (r.get("ИНН") or "").strip()
    name = r.get("Название", "")
    base = norm_base(r.get("Сайт"))
    res = {"ИНН": inn, "Поставщик": name, "Сайт": base,
           "Тип": "нет", "URL прайса": "", "Файлы": "", "Заметка": ""}
    if not base:
        res["Тип"] = "нет сайта"
        return res
    try:
        home = fetch_any(base)
    except Exception as e:
        res["Тип"] = "недоступен"
        res["Заметка"] = str(e)[:60]
        return res

    dom = V.site_dom(base)
    home_links = links_of(home, base)
    files = [(h, t) for h, t in home_links
             if FILE_RE.search(h) and same_site(h, dom) and not NOTPRICE.search(h + " " + t)]
    price_files = [(h, t) for h, t in files if PRICEISH.search(h + " " + t)] or files
    price_pages = [(h, t) for h, t in home_links if PRICE_WORDS.search(t) and same_site(h, dom)]
    cat_pages = [(h, t) for h, t in home_links if CAT_WORDS.search(t) and same_site(h, dom)]

    # кандидаты страниц прайса: явные ссылки + типовые «глубокие» пути
    # (Металлсервис прячет XLS по регионам на /price/spb — мелким проходом не видно)
    REGION_PROBE = ["/price/spb", "/price/piter", "/price/sankt-peterburg"]
    GEN_PROBE = ["/price", "/prices", "/pricelist", "/price-list", "/prajs", "/opt", "/catalog"]
    j = lambda p: urllib.parse.urljoin(base + "/", p.lstrip("/"))
    cand = [j(p) for p in REGION_PROBE]          # региональный прайс — высший приоритет
    cand += [h for h, t in price_pages]          # явные ссылки «прайс/цены» с главной
    cand += [j(p) for p in GEN_PROBE]            # общие типовые пути
    cand += [h for h, t in cat_pages]
    seen_c = set()
    cand = [u for u in cand if same_site(u, dom) and not (u in seen_c or seen_c.add(u))][:8]

    page_url, page_html, page_px = "", "", 0
    for u in cand:
        try:
            time.sleep(random.uniform(1.2, 2.5))
            ch = fetch_any(u)
        except Exception:
            continue
        cf = [(h, t) for h, t in links_of(ch, u)
              if FILE_RE.search(h) and same_site(h, dom) and not NOTPRICE.search(h + " " + t)]
        if cf:
            price_files = ([(h, t) for h, t in cf if PRICEISH.search(h + " " + t)] or cf) + price_files
        px = price_hits(ch)
        if px > page_px:
            page_url, page_html, page_px = u, ch, px
        if price_files and page_px >= 5:
            break

    folder = OUT / (inn or re.sub(r"\W+", "_", name)[:30])
    saved = []
    if price_files:
        folder.mkdir(parents=True, exist_ok=True)
        seen = set()
        for h, t in price_files:
            if h in seen or len(saved) >= 6:
                continue
            seen.add(h)
            try:
                time.sleep(random.uniform(1.0, 2.5))
                dest = folder / safe_name(h)
                download(h, dest)
                saved.append(str(dest.relative_to(BAZA)).replace("\\", "/"))
            except Exception as e:
                res["Заметка"] += f"fail {safe_name(h)}:{str(e)[:25]}; "
        # Правило сверки: если параллельно с файлами есть страница-витрина с ценами —
        # сохраняем и её (прайс может быть неполным/устаревшим, витрина — наоборот).
        files_saved = len(saved)
        if page_url and page_px >= 5:
            (folder / "price_page.html").write_text(page_html, encoding="utf-8", errors="ignore")
            saved.append(str((folder / "price_page.html").relative_to(BAZA)).replace("\\", "/"))
            res["Тип"] = "файл+каталог" if files_saved else "каталог"
            res["Заметка"] += f"витрина тоже сохранена (цен ~{page_px}); "
        else:
            res["Тип"] = "файл" if saved else "файл?"
        res["URL прайса"] = price_files[0][0]
        res["Файлы"] = " | ".join(saved)
    elif page_url and page_px >= 5:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "price_page.html").write_text(page_html, encoding="utf-8", errors="ignore")
        saved.append(str((folder / "price_page.html").relative_to(BAZA)).replace("\\", "/"))
        res["Тип"] = "каталог"
        res["URL прайса"] = page_url
        res["Файлы"] = " | ".join(saved)
        res["Заметка"] = f"цен на странице ~{page_px}"
    elif page_url or price_pages or cat_pages:
        pp = [page_url] if page_url else (price_pages or cat_pages)[0]
        res["Тип"] = "каталог?"
        res["URL прайса"] = pp[0]
        res["Заметка"] = "есть раздел прайс/каталог, явных цен на 1-й стр. нет (возможно JS)"
    else:
        res["Тип"] = "нет"
        res["Заметка"] = "прайс/каталог на главной не найден"
    return res


def pick_rows(args):
    rows = list(csv.DictReader(open(BAZA / "postavshiki_master.csv", encoding="utf-8-sig"),
                               delimiter=";"))
    supp = [r for r in rows
            if (r.get("Вердикт") or "").strip().lower() == "поставщик"
            and city_of(r).lower() in TARGET
            and (r.get("Сайт") or "").strip()]
    if args.inn:
        want = set(args.inn)
        return [r for r in supp if (r.get("ИНН") or "").strip() in want]
    if not args.all:
        supp = [r for r in supp if (r.get("Сайт: склад") or "").strip() == "да"]
        supp.sort(key=lambda r: -fnum(r.get("Выручка, млн")))
        supp = supp[args.offset:args.offset + args.limit]
    return supp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="все поставщики целевых городов с сайтом")
    ap.add_argument("--limit", type=int, default=25, help="размер пилота (топ по выручке)")
    ap.add_argument("--offset", type=int, default=0, help="пропустить первых N из топа")
    ap.add_argument("--append", action="store_true", help="дописать к существующему манифесту")
    ap.add_argument("--inn", nargs="*", default=[], help="конкретные ИНН")
    ap.add_argument("--city", nargs="*", default=[],
                    help="города вместо TARGET (например: --city Новосибирск)")
    args = ap.parse_args()
    if args.city:
        global TARGET
        TARGET = {c.strip().lower() for c in args.city}

    OUT.mkdir(parents=True, exist_ok=True)
    rows = pick_rows(args)
    print(f"Поставщиков к разведке: {len(rows)}\n")
    results = []
    for i, r in enumerate(rows, 1):
        res = discover(r)
        results.append(res)
        print(f"[{i}/{len(rows)}] {res['Тип']:10} {res['Поставщик'][:30]:32} "
              f"{(res['URL прайса'] or res['Заметка'])[:58]}", flush=True)
        time.sleep(random.uniform(3.0, 6.0))

    cols = ["ИНН", "Поставщик", "Сайт", "Тип", "URL прайса", "Файлы", "Заметка"]
    # манифест один — ждём, если другой процесс сейчас его переписывает
    mlock = BAZA / "prices_manifest.lock"
    for _ in range(60):
        try:
            fd = os.open(mlock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except (FileExistsError, OSError):
            time.sleep(5)
    if args.append and MANIFEST.exists():
        old = list(csv.DictReader(open(MANIFEST, encoding="utf-8-sig"), delimiter=";"))
        new_inns = {r["ИНН"] for r in results}
        results = [r for r in old if r["ИНН"] not in new_inns] + results
    # атомарная запись: temp в той же папке + replace — убитый прогон
    # больше не оставляет обрезанный манифест
    fd, tmp = tempfile.mkstemp(dir=str(MANIFEST.parent), prefix=".tmp_",
                               suffix=".csv")
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, delimiter=";")
            w.writeheader()
            w.writerows(results)
        os.replace(tmp, MANIFEST)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    try:
        mlock.unlink()
    except OSError:
        pass

    print("\nИтог по типам:", dict(Counter(r["Тип"] for r in results)))
    print("Манифест:", MANIFEST)
    print("Скачанное:", OUT)


if __name__ == "__main__":
    main()
