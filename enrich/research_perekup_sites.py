# -*- coding: utf-8 -*-
"""Исследование: чем САЙТЫ известных перекупов отличаются от сайтов поставщиков.

Берём размеченные строки мастер-базы (перекуп? / поставщик с сайтом),
сфетчиваем сайты (главная + служебные страницы), вытаскиваем признаки,
которые в analyze_site не считаются:
  - заявленное число позиций («более 50 000 позиций» и т.п.)
  - состав сортамента: какие группы, есть ли непрофиль (кабель/метизы/электрика)
  - цены: «по запросу»-маркеры, реальные цифры цен
  - заявленные склады и их число, перечень городов в подвале
  - шаблонность (длина текста, повторы)

Резюм: research_sites.jsonl (дозаписывается, перезапуск продолжает).
Потом: py -3 research_perekup_sites.py report — таблица сравнения.

Запуск:  py -3 research_perekup_sites.py [N]   — обработать ещё N сайтов
         py -3 research_perekup_sites.py report
"""
import csv, io, json, random, re, sys, time, urllib.parse
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import voronka as v

OUT = HERE / "research_sites.jsonl"
MASTER = HERE / "baza" / "postavshiki_master.csv"

MORE_HREF = re.compile(
    r'href="([^"]*(?:contact|kontakt|контакт|o-kompanii|about|o-nas|'
    r'sklady|склады|dostavka|delivery|доставка|catalog|каталог|prices?|прайс)[^"]*)"', re.I)

# заявленный объём: «более 50 000 позиций/наименований/товаров/позиции»
CLAIM_RE = re.compile(
    r"(?:более|свыше|от)\s*(\d[\d\s]{2,8})\s*(?:тыс\.?\s*)?"
    r"(?:позици|наименован|товар|артикул)", re.I)
# цена по запросу
ASK_RE = re.compile(r"цена[ы]?\s+по\s+запрос|по\s+запросу|запросить\s+цен|"
                    r"цены\s+уточня|стоимость\s+уточня|цена:\s*звоните", re.I)
# реальные цены на странице
PRICE_RE = re.compile(r"\d[\d\s]{2,8}(?:[.,]\d{1,2})?\s*(?:₽|руб)", re.I)
# непрофиль для металлосклада (признак «ресторана»)
NONCORE = {
    "кабель": r"\bкабел|\bпровод\b|\bввг\b|\bсип\b",
    "метизы": r"метиз|болт|гайк|саморез|шуруп|заклёпк|заклепк",
    "электрика": r"электрод|сварочн\w+ аппарат|удлинител|розетк|автомат\w* выключател",
    "инструмент": r"болгарк|дрель|перфоратор|диск\w* отрезн|круг\w* отрезн",
    "драгметаллы": r"золот|серебр|паллади|платин",
}
CITY_LIST_RE = re.compile(
    r"(москва|санкт-петербург|новосибирск|екатеринбург|казань|нижний новгород|"
    r"самара|омск|челябинск|ростов|уфа|красноярск|воронеж|пермь|волгоград)", re.I)


def fetch_text(domain):
    base = domain if domain.startswith("http") else "https://" + domain.strip("/ ")
    try:
        html = v._fetch(base)
    except Exception:
        try:
            html = v._fetch(base.replace("https://", "http://"))
        except Exception:
            return ""
    pages = [html]
    seen = set()
    host0 = urllib.parse.urlparse(base).netloc.lower().replace("www.", "")
    for m in MORE_HREF.finditer(html):
        href = m.group(1)
        if href in seen or href.startswith(("mailto:", "tel:", "javascript", "#")):
            continue
        seen.add(href)
        url = urllib.parse.urljoin(base + "/", href)
        if urllib.parse.urlparse(url).netloc.lower().replace("www.", "") != host0:
            continue
        try:
            pages.append(v._fetch(url))
        except Exception:
            continue
        if len(pages) >= 5:
            break
    return " ".join(v._text_of(p) for p in pages)


def features(text):
    f = {}
    f["len"] = len(text)
    claims = [int(m.group(1).replace(" ", "").replace("\xa0", "")) *
              (1000 if m.group(0).lower().find("тыс") >= 0 and
               int(m.group(1).replace(" ", "")) < 100 else 1)
              for m in CLAIM_RE.finditer(text)]
    f["claimed_positions"] = max(claims) if claims else 0
    f["ask_price"] = len(ASK_RE.findall(text))
    f["price_digits"] = len(PRICE_RE.findall(text))
    groups = [g for g, keys in v.ASSORT_GROUPS.items()
              if any(k in text for k in keys)]
    f["groups"] = groups
    f["n_groups"] = len(groups)
    f["noncore"] = [k for k, rx in NONCORE.items() if re.search(rx, text)]
    f["cities"] = len(set(CITY_LIST_RE.findall(text)))
    m_strong = re.search(
        r"адрес[а]? склада|схема проезда|ж/?д\.?\s?тупик|крытый склад|"
        r"складск\w+ (?:комплекс|терминал)|\bсмц\b|сталеметаллоцентр|металлобаза|"
        r"собственн\w+ склад|режим работы склада|склады?:", text)
    f["sklad_strong"] = m_strong.group(0)[:50] if m_strong else ""
    f["sklad_weak"] = bool(re.search(r"склад|самовывоз|в наличии", text))
    f["dropship"] = bool(re.search(
        r"под заказ|срок поставки|доставка от поставщика", text))
    return f


def collect(n_batch):
    rows = list(csv.DictReader(io.open(MASTER, encoding="utf-8-sig"),
                               delimiter=";"))
    done = set()
    if OUT.exists():
        for line in OUT.open(encoding="utf-8"):
            try:
                done.add(json.loads(line)["d"])
            except Exception:
                pass
    pool = []
    for r in rows:
        if r.get("Вердикт") not in ("перекуп?", "поставщик"):
            continue
        dom = v.site_dom(r.get("Сайт"))
        if not dom or dom in done:
            continue
        pool.append({"d": dom, "verdict": r["Вердикт"],
                     "name": r.get("Название", ""), "why": r.get("Почему", "")})
    # баланс классов: чередуем перекуп/поставщик
    per = [p for p in pool if p["verdict"] == "перекуп?"]
    sup = [p for p in pool if p["verdict"] == "поставщик"]
    mixed, i, j = [], 0, 0
    while i < len(per) or j < len(sup):
        if i < len(per):
            mixed.append(per[i]); i += 1
        if j < len(sup):
            mixed.append(sup[j]); j += 1
    todo = mixed[:n_batch]
    print(f"пул: {len(per)} перекуп / {len(sup)} поставщик, в работе {len(todo)}")
    for k, item in enumerate(todo, 1):
        text = fetch_text(item["d"])
        if text:
            item.update(features(text))
        else:
            item["err"] = "недоступен"
        with OUT.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"  {k}/{len(todo)} {item['d']} "
              f"{'ERR' if not text else 'ok'}", flush=True)
        time.sleep(random.uniform(0.7, 1.5))


def report():
    recs = [json.loads(l) for l in OUT.open(encoding="utf-8")]
    recs = [r for r in recs if "err" not in r]
    print(f"записей: {len(recs)} "
          f"(перекуп {sum(1 for r in recs if r['verdict']=='перекуп?')}, "
          f"поставщик {sum(1 for r in recs if r['verdict']=='поставщик')})\n")

    def stat(name, fn):
        p = [r for r in recs if r["verdict"] == "перекуп?"]
        s = [r for r in recs if r["verdict"] == "поставщик"]
        hp = sum(1 for r in p if fn(r))
        hs = sum(1 for r in s if fn(r))
        tot = hp + hs
        prec = hp / tot * 100 if tot else 0
        print(f"{name:<52}{hp:>3}/{len(p):<3} пер  {hs:>3}/{len(s):<3} пос"
              f"{'':>4}точность {prec:.0f}%")

    print(f"{'признак':<52}{'перекуп':>10}{'поставщик':>12}")
    stat("заявлено позиций >= 10000", lambda r: r.get("claimed_positions", 0) >= 10000)
    stat("заявлено позиций >= 3000", lambda r: r.get("claimed_positions", 0) >= 3000)
    stat("«по запросу» и нет цифр цен", lambda r: r.get("ask_price", 0) >= 2 and r.get("price_digits", 0) == 0)
    stat("непрофиль: кабель ИЛИ метизы", lambda r: any(x in ("кабель", "метизы") for x in r.get("noncore", [])))
    stat("непрофиль >=2 категорий", lambda r: len(r.get("noncore", [])) >= 2)
    stat("драгметаллы в ассортименте", lambda r: "драгметаллы" in r.get("noncore", []))
    stat("групп >=6", lambda r: r.get("n_groups", 0) >= 6)
    stat("городов в тексте >=8", lambda r: r.get("cities", 0) >= 8)
    stat("дропшип-маркеры", lambda r: r.get("dropship"))
    stat("нет сильного склад-маркера", lambda r: not r.get("sklad_strong"))
    stat("«ресторан»: г>=5 + непрофиль + нет склада",
         lambda r: r.get("n_groups", 0) >= 5 and r.get("noncore") and not r.get("sklad_strong"))
    stat("«ресторан+»: г>=4, непроф.>=1, гор.>=4, нет скл.",
         lambda r: r.get("n_groups", 0) >= 4 and r.get("noncore")
         and r.get("cities", 0) >= 4 and not r.get("sklad_strong"))
    stat("клейм >=3000 И нет склада",
         lambda r: r.get("claimed_positions", 0) >= 3000 and not r.get("sklad_strong"))

    print("\nнепрофильные категории у перекупов:")
    cnt = Counter()
    for r in recs:
        if r["verdict"] == "перекуп?":
            for x in r.get("noncore", []):
                cnt[x] += 1
    for k, n in cnt.most_common():
        print(f"  {n:>3}  {k}")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        report()
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
        collect(n)


if __name__ == "__main__":
    main()
