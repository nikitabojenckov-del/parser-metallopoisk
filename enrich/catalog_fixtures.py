#!/usr/bin/env python3
"""
Съём фикстур каталога: HTML страницы плюс «живые» структурные числа рядом с ней.

Зачем числа, а не только HTML. Фикстура перезагружается с file:// без сети,
поэтому внешний CSS не приезжает, а innerText зависит от вёрстки: скрытая
display:none ячейка в живой странице пуста, а в фикстуре — нет. Без «живого»
замера потом не отличить регресс правки от этого расхождения. Поэтому в момент
съёма, в том же браузере и теми же условиями, что у краулера, пишется .meta.json:
сколько в странице table/tr/td, сколько ячеек непусты, что отдаёт текущий GRAB_JS
и сколько строк даёт путь регулярок extract().

Условия повторяют crawl_supplier дословно: headless, user_agent V.UA,
locale ru-RU, viewport 1400x950, goto(domcontentloaded) + пауза 2200 мс —
столько получает страница из очереди обхода.

Запуск (из папки enrich):
  py -3 catalog_fixtures.py                 все четыре страницы Континенталя
  py -3 catalog_fixtures.py --only flanets  только совпадающие по имени
"""
import argparse
import csv
import io
import json
import re
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright

import general_catalog as G
import voronka as V
# Детектор структуры живёт в одном месте — в проверяющем скрипте. Если бы он
# был скопирован сюда, «живое» и «фикстурное» числа мерились бы двумя разными
# линейками, и расхождение между ними ничего не значило бы.
from catalog_structure_check import TRUTH_JS

HERE = Path(__file__).resolve().parent
OUT = HERE / "fixtures" / "kontinental"

# Четыре страницы из §7 ТЗ 0806. Каждая выбрана под конкретный замер, поэтому
# заменять их «похожими» нельзя: числа приёмки привязаны именно к этим.
PAGES = [
    ("flanets_ploskiy",
     "https://spb.kontinental.ru/catalog/elementy_truboprovodov/flanets_ploskiy/",
     "решающая: регулярки дают 16 имён, модель — 1"),
    ("shestigrannik_20kh13_2",
     "https://spb.kontinental.ru/catalog/sortovoy_prokat/shestigrannik_nerzhaveyushchiy/20kh13_2/",
     "23 строки, в имени стоит марка 20Х13"),
    ("rulony_nerzhaveyushchie",
     "https://spb.kontinental.ru/catalog/ploskiy_prokat/rulony_nerzhaveyushchie/",
     "29 строк рулонов названы «Круг нержавеющий»"),
    ("produkciya",
     "https://spb.kontinental.ru/produkciya",
     "таблиц нет — проверка запасной ветки и меню"),
]

# Структура страницы: считается по DOM, без оглядки на CSS, — поэтому число
# table/tr/td одинаково в живой странице и в фикстуре. Непустые ячейки и
# строки с двумя и более непустыми ячейками от CSS уже зависят: их и сверяем.
STRUCT_JS = r"""() => {
  const clean = s => (s||'').replace(/\s+/g,' ').trim();
  const tables = [...document.querySelectorAll('table')].map((t, i) => {
    const trs = [...t.querySelectorAll('tr')];
    const per = trs.map(tr => {
      const cs = [...tr.querySelectorAll('td,th')];
      return {cells: cs.length, nonempty: cs.filter(c => clean(c.innerText)).length};
    });
    return {
      i,
      rows: trs.length,
      cells: per.reduce((a, r) => a + r.cells, 0),
      nonempty_cells: per.reduce((a, r) => a + r.nonempty, 0),
      rows_ge2: per.filter(r => r.nonempty >= 2).length,
      th: t.querySelectorAll('th').length,
      per_row_cells: per.map(r => r.cells),
      per_row_nonempty: per.map(r => r.nonempty),
    };
  });
  return {
    tables,
    tables_n: tables.length,
    rows_total: tables.reduce((a, t) => a + t.rows, 0),
    cells_total: tables.reduce((a, t) => a + t.cells, 0),
    nonempty_total: tables.reduce((a, t) => a + t.nonempty_cells, 0),
    rows_ge2_total: tables.reduce((a, t) => a + t.rows_ge2, 0),
    // запасная ветка GRAB_JS — сколько узлов она вообще подхватывает
    fallback_nodes: document.querySelectorAll(
      '[class*=product],[class*=tovar],[class*=item],[class*=price],[class*=catalog] li,tr').length,
    title: document.title || "",
    h1: clean((document.querySelector('h1') || {}).innerText || ""),
  };
}"""


def catalog_pages():
    """Адреса из baza/catalog_items.csv: уникальные URL и число строк на каждом.

    Список берётся из данных, а не из ТЗ: страницу, которой нет в выгрузке,
    не с чем сверять. Порядок — по числу строк, чтобы крупные страницы
    снимались первыми и обрыв съёма был не так болезнен."""
    rows = list(csv.DictReader(io.open(G.OUT_CSV, encoding="utf-8-sig"), delimiter=";"))
    return Counter(r["URL"] for r in rows), len(rows)


def slug_of(url):
    """Имя файла из адреса: два последних сегмента пути."""
    parts = [p for p in url.rstrip("/").split("/")[3:] if p]
    s = "_".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "index")
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", s)[:60]


def captured():
    """URL уже снятых фикстур. Сверка по адресу, а не по имени файла: первые
    четыре сняты с короткими именами, переименовывать их нельзя."""
    out = {}
    for m in OUT.glob("*.meta.json"):
        try:
            out[json.loads(io.open(m, encoding="utf-8").read())["url"]] = m.stem
        except Exception:
            pass
    return out


def measure(page, url):
    """Все замеры одной живой страницы."""
    st = page.evaluate(STRUCT_JS)
    st["pseudo"] = page.evaluate(TRUTH_JS)      # тем же детектором, что и проверка
    grab = page.evaluate(G.GRAB_JS)
    lines = [l for l in grab.split("\n") if l.strip()]
    rows = G.extract(page, url, V.site_dom(url))
    names = [r[0] for r in rows]
    return {
        "url": url,
        "structure": st,
        "grab_js": {"chars": len(grab), "lines": len(lines),
                    "truncated_at_6000": len(grab) == 6000,
                    "first_line_chars": len(lines[0]) if lines else 0},
        "regex_path": {"rows": len(rows), "unique_names": len(set(names)),
                       "sample_names": sorted(set(names))[:20]},
        "grid": grid_of(page),
    }


def grid_of(page):
    """Замер §3.0/§3.1 по живой странице: шапка, поля, незнакомые подписи.

    Незнакомые подписи считаются по этой странице отдельно, а не берутся из
    накопительного UNKNOWN_COLS: там сумма по всему прогону, а в отчёт нужно
    «чего не хватает словарю именно здесь»."""
    tables, _ = G.grid_tables(page)
    heads, unknown, fields = [], [], []
    for t in tables:
        heads.append(t["head"])
        fields.append(t["fields"])
        unknown += [h for h, f in zip(t["head"], t["fields"]) if f is None and h.strip()]
    return {
        "tables": len(tables),
        "rows": sum(len(t["rows"]) for t in tables),
        "heads": heads,
        "head_n": [len(h) for h in heads],
        "fields": fields,
        "has_name": any("name" in f for f in fields),
        "unknown_labels": sorted(set(unknown)),
        "sections": [t["section"] for t in tables],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="снять только страницы, чьё имя содержит подстроку")
    ap.add_argument("--from-catalog", action="store_true",
                    help="снять все URL из baza/catalog_items.csv, кроме уже снятых")
    ap.add_argument("--limit", type=int, default=0, help="ограничить число страниц")
    ap.add_argument("--remeasure", action="store_true",
                    help="дописать замер grid в .meta.json уже снятых фикстур, с диска")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if a.remeasure:
        return remeasure()
    if a.from_catalog:
        cnt, total = catalog_pages()
        done = captured()
        todo = [(slug_of(u), u, f"{n} строк в catalog_items.csv")
                for u, n in cnt.most_common() if u not in done]
        print(f"строк в catalog_items.csv: {total}, уникальных URL: {len(cnt)}")
        print(f"уже снято: {len(done)} фикстур, из них по этим URL — "
              f"{sum(1 for u in cnt if u in done)}")
        print(f"к съёму: {len(todo)} страниц, {sum(cnt[u] for _, u, _ in todo)} строк\n")
        for u, s in sorted(done.items()):
            if u not in cnt:
                print(f"   в списке URL нет: {s}  ({u}) — 0 строк в выгрузке, "
                      f"фикстура остаётся\n")
    else:
        todo = [p for p in PAGES if a.only.lower() in p[0].lower()]
    if a.limit:
        todo = todo[:a.limit]
    meta = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=V.UA, locale="ru-RU",
                                  viewport={"width": 1400, "height": 950})
        page = ctx.new_page()
        for i, (slug, url, why) in enumerate(todo, 1):
            print(f"[{i}/{len(todo)}] {slug}")
            print(f"   {url}")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                # Недоступную страницу пропускаем громко: молча пропущенная
                # страница потом читается как «на ней ничего не было».
                print(f"   НЕ ОТКРЫЛАСЬ: {str(e)[:70]}\n")
                continue
            page.wait_for_timeout(2200)
            m = measure(page, url)
            m["slug"], m["why"] = slug, why
            m["capture"] = {"wait_until": "domcontentloaded", "pause_ms": 2200,
                            "user_agent": V.UA, "locale": "ru-RU",
                            "viewport": {"width": 1400, "height": 950}, "headless": True}
            html = page.content()
            (OUT / f"{slug}.html").write_text(html, encoding="utf-8")
            m["html"] = {"file": f"{slug}.html", "chars": len(html)}
            io.open(OUT / f"{slug}.meta.json", "w", encoding="utf-8", newline="\n").write(
                json.dumps(m, ensure_ascii=False, indent=2) + "\n")
            s, g = m["structure"], m["grid"]
            print(f"   строк {g['rows']:4} (product-item-container "
                  f"{s['pseudo']['by_class']['product_item_container']}), таблиц {g['tables']}, "
                  f"колонка Наименование: {'ЕСТЬ' if g['has_name'] else 'НЕТ'}")
            for h, f in zip(g["heads"], g["fields"]):
                print(f"   шапка ({len(h)}): {' · '.join(h) if h else '—'}")
                print(f"   поля:  {f}")
            if g["unknown_labels"]:
                print(f"   нет в COLMAP: {g['unknown_labels']}")
            print(f"   раздел h1: «{s['h1']}»   HTML {len(html)} симв.\n")
            meta.append(m)
        browser.close()
    print(f"снято страниц: {len(meta)}  →  {OUT}")
    summarize()


def remeasure():
    """Дописать блок grid в .meta.json уже снятых фикстур, читая их с диска.

    Нужен для четырёх фикстур этапа 1: они сняты до появления §3.0/§3.1, и в их
    meta замера по шапке нет. HTML не перекачивается и не перезаписывается —
    меняется только meta, чтобы свод считался по всем страницам одинаково.
    Замер идёт на фикстуре без CSS: строк это не меняет, а поля и подписи в
    шапке от CSS не зависят вовсе."""
    files = sorted(OUT.glob("*.html"))
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context(user_agent=V.UA, locale="ru-RU",
                            viewport={"width": 1400, "height": 950})
        ctx.set_offline(True)
        page = ctx.new_page()
        n = 0
        for f in files:
            mf = OUT / (f.stem + ".meta.json")
            if not mf.exists():
                continue
            m = json.loads(io.open(mf, encoding="utf-8").read())
            if "grid" in m:
                continue
            page.set_content(io.open(f, encoding="utf-8").read(), wait_until="commit",
                             timeout=30000)
            page.wait_for_timeout(800)
            m["grid"] = grid_of(page)
            m["grid"]["measured_on"] = "фикстура с диска, без сети"
            io.open(mf, "w", encoding="utf-8", newline="\n").write(
                json.dumps(m, ensure_ascii=False, indent=2) + "\n")
            g = m["grid"]
            print(f"   {f.stem:52} строк {g['rows']:4}  имя "
                  f"{'ЕСТЬ' if g['has_name'] else 'НЕТ '}  шапка {g['head_n']}")
            n += 1
        b.close()
    print(f"дописано meta: {n}")
    summarize()
    return 0


def summarize():
    """Свод по всем снятым фикстурам: где есть колонка имени и сколько строк.

    Это и есть факт для §6.5 вместо оценки: строки со страниц без колонки
    имени уйдут в карантин, и их число надо знать точно, а не примерно."""
    cnt, total = catalog_pages()
    metas = []
    for m in sorted(OUT.glob("*.meta.json")):
        try:
            metas.append(json.loads(io.open(m, encoding="utf-8").read()))
        except Exception:
            pass
    print(f"\n{'='*100}\nСВОД по {len(metas)} фикстурам "
          f"(уникальных URL в catalog_items.csv: {len(cnt)}, строк {total})\n{'='*100}")
    print(f"{'имя':>4} {'строк':>6} {'вcsv':>5}  {'шапка':>5}  страница")
    with_name = without = 0
    rows_with = rows_without = 0
    csv_with = csv_without = 0
    nocols = Counter()
    for m in sorted(metas, key=lambda x: -x["grid"]["rows"]):
        g, u = m["grid"], m["url"]
        incsv = cnt.get(u, 0)
        flag = "ЕСТЬ" if g["has_name"] else ("нет" if g["rows"] else "—")
        print(f"{flag:>4} {g['rows']:6} {incsv:5}  {str(g['head_n']):>5}  {m['slug']}")
        for lb in g["unknown_labels"]:
            nocols[lb] += 1
        if not g["rows"]:
            continue
        if g["has_name"]:
            with_name += 1
            rows_with += g["rows"]
            csv_with += incsv
        else:
            without += 1
            rows_without += g["rows"]
            csv_without += incsv
    empty = sum(1 for m in metas if not m["grid"]["rows"])
    print(f"\nстраниц с колонкой Наименование : {with_name:3}   строк на них {rows_with:5}"
          f"   в catalog_items.csv {csv_with:5}")
    print(f"страниц без колонки имени       : {without:3}   строк на них {rows_without:5}"
          f"   в catalog_items.csv {csv_without:5}")
    print(f"страниц без строк вовсе         : {empty:3}")
    print(f"итого фикстур                   : {len(metas):3}   строк {rows_with + rows_without:5}"
          f"   в catalog_items.csv {csv_with + csv_without:5} из {total}")
    if nocols:
        print(f"\nподписи, которых нет в COLMAP — {len(nocols)}, по числу страниц:")
        for lb, n in nocols.most_common():
            print(f"   «{lb}» — {n}")


if __name__ == "__main__":
    main()
