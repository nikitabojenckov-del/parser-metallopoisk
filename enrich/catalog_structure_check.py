#!/usr/bin/env python3
"""
Структурная проверка съёма каталога: без сети и без модели.

Что проверяется: построчный текст, который уходит модели, обязан давать столько
же строк и ячеек, сколько их в разметке страницы. Это ловит регресс структуры
сразу и дёшево — модель для такой проверки не нужна вовсе.

Почему «псевдострока», а не `table tr`. На Континентале таблиц нет ни одной:
`document.querySelectorAll('table')` даёт 0 и после networkidle на десятой
секунде. Таблица свёрстана дивами (Bitrix + grid-template-columns), строка —
`div.article-page__table-body.product-item-container`, ячейки — её прямые `<p>`.
Поэтому эталон структуры ищется по форме, а не по тегу: строка — самый глубокий
элемент, у которого не меньше двух непустых детей и внутри которого есть цена с
рублём. Такой детектор одинаково работает и на дивах, и на настоящих `<table>`.

Сеть заблокирована жёстко: всё, кроме file://, обрывается на уровне route.
Поэтому проверка не может случайно уехать на живой сайт и намерить там.

Запуск (из папки enrich):
  py -3 catalog_structure_check.py            все фикстуры
  py -3 catalog_structure_check.py --only rulony
Код возврата 1, если хоть одна фикстура не сошлась.
"""
import argparse
import io
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

import general_catalog as G
import voronka as V

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "kontinental"

# Ожидание §6.1 ТЗ 0806 ред. 2 — 41 / 30 / 23 / 0. Числа здесь, а не в голове:
# если сайт переверстают, проверка обязана упасть, а не тихо согласиться.
EXPECT = {
    "flanets_ploskiy": 41,
    "rulony_nerzhaveyushchie": 30,
    "shestigrannik_20kh13_2": 23,
    "produkciya": 0,
}

# Эталон структуры. Ищем по форме разметки, а не по классам сайта: классы
# Bitrix («product-item-container») живут до первого редизайна, форма — дольше.
# Рядом считаем и по классам — как перекрёстную проверку самого детектора:
# если два способа дают одно число, детектору можно верить.
TRUTH_JS = r"""() => {
  const clean = s => (s||'').replace(/\s+/g,' ').trim();
  const NUM = /\d{1,3}(?:[\s ]\d{3})*[.,]\d{2}/;
  const CUR = /(РУБ|₽)/i;
  const textKids = e => [...e.children].filter(c => clean(c.innerText));
  const sig = e => e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className.trim()
    ? '.' + e.className.trim().split(/\s+/).join('.') : '');
  // Строка опознаётся по повторяемости, а не по глубине. Самый глубокий элемент
  // с ценой — это «p.cost» с мобильной подписью и суммой, всего две ячейки;
  // настоящая строка лежит выше и содержит все колонки. Отличает их то, что
  // строка стоит в ряду братьев с той же подписью тега и класса: таких 41, а
  // «p.cost» в своём родителе один.
  const repeated = e => {
    const p = e.parentElement;
    if (!p) return false;
    const s = sig(e);
    return [...p.children].filter(c => sig(c) === s).length >= 2;
  };
  const cand = [...document.querySelectorAll('body *')].filter(e => {
    const t = clean(e.innerText);
    return textKids(e).length >= 2 && NUM.test(t) && CUR.test(t) && repeated(e);
  });
  // из вложенных берём внешний: строка целиком, а не её ячейка
  const rows = cand.filter(e => !cand.some(o => o !== e && o.contains(e)));
  const bySig = {};
  rows.forEach(e => { const s = sig(e); bySig[s] = (bySig[s]||0) + 1; });

  // шапка: сосед строки без цены, с тем же порядком числа детей
  const heads = new Set();
  rows.forEach(r => {
    if (!r.parentElement) return;
    [...r.parentElement.children].forEach(s => {
      if (s === r) return;
      const t = clean(s.innerText);
      if (!t || NUM.test(t) || CUR.test(t)) return;
      if (textKids(s).length >= 2) heads.add(s);
    });
  });

  return {
    rows: rows.length,
    cells: rows.reduce((a, r) => a + textKids(r).length, 0),
    per_row_cells: rows.map(r => textKids(r).length),
    row_signatures: bySig,
    heads: heads.size,
    head_cells: [...heads].map(h => textKids(h).length),
    // перекрёстная проверка по классам сайта
    by_class: {
      product_item_container: document.querySelectorAll('.product-item-container').length,
      table_body: document.querySelectorAll('[class*=article-page__table-body]').length,
      table_head: document.querySelectorAll('[class*=article-page__table-head]').length,
      cost: document.querySelectorAll('p.cost').length,
    },
    tables: document.querySelectorAll('table').length,
    table_tr: document.querySelectorAll('table tr').length,
    first_row_cells_text: rows.length ? textKids(rows[0]).map(c => clean(c.innerText).slice(0, 40)) : [],
  };
}"""


def check(page, meta, path):
    """Одна фикстура: эталон из разметки против того, что даёт детектор §3.1."""
    truth = page.evaluate(TRUTH_JS)
    tables, raw = G.grid_tables(page)
    got = {"lines": sum(len(t["rows"]) for t in tables),
           "cells": sum(len(r) for t in tables for r in t["rows"]),
           "tables": len(tables)}
    # Старый путь печатаем рядом: с ним сравнивают «до» и «после», и без него
    # непонятно, от чего именно ушли.
    grab = page.evaluate(G.GRAB_JS)
    glines = [l for l in grab.split("\n") if l.strip()]

    live = (meta or {}).get("structure", {})
    print(f"── {path.name} ──")
    print(f"   эталон разметки:  строк {truth['rows']:4}  ячеек {truth['cells']:5}  "
          f"шапок {truth['heads']}  (ячеек в шапке {truth['head_cells']})")
    print(f"   по классам сайта: product-item-container {truth['by_class']['product_item_container']:4}  "
          f"table-body {truth['by_class']['table_body']}  "
          f"table-head {truth['by_class']['table_head']}  p.cost {truth['by_class']['cost']}")
    print(f"   <table> в фикстуре: {truth['tables']}, <table tr>: {truth['table_tr']}"
          f"   в живой странице было: {live.get('tables_n', '?')} / {live.get('rows_total', '?')}")
    print(f"   детектор §3.1:    строк {got['lines']:4}  ячеек {got['cells']:5}  "
          f"таблиц {got['tables']}")
    print(f"   старый GRAB_JS:   строк {len(glines):4}  ячеек {len(glines):5}  "
          f"разделителей « | » {sum(1 for l in glines if ' | ' in l)}  ({len(grab)} симв.)")
    if truth["per_row_cells"]:
        u = sorted(set(truth["per_row_cells"]))
        print(f"   ячеек в строке: {u} (мода {max(u, key=truth['per_row_cells'].count)})")
    for t in tables:
        pd = sorted(set(t["p_direct"]))
        print(f"   шапка ({len(t['head'])}): {t['head']}")
        print(f"   поля по колонкам: {t['fields']}")
        print(f"   раздел h1: «{t['section']}»   подпись строки: {t['row_sig'][:60]}")
        print(f"   прямых <p> в строке: {pd}  (ячеек с непустым текстом: "
              f"{sorted(set(len(r) for r in t['rows']))})")
        if t["rows"]:
            print(f"   первая строка после снятия подписи: {t['rows'][0]}")

    # §6.2: подпись колонки не должна оставаться в значении. Проверяется по всем
    # строкам всех таблиц, а не на первой: «РегионСПб» ловится глазом, а
    # «ГОСТГОСТ 2879-06» в двадцать третьей строке — нет.
    #
    # Буквальная формулировка «значение не начинается с имени своей колонки»
    # даёт ложные срабатывания: в колонке «ГОСТ» законное значение «ГОСТ 2879-06»
    # тоже начинается со слова ГОСТ. Склейку от совпадения отличает разделитель:
    # подписи на этом сайте приклеены к значению без пробела («РегионСПб»,
    # «Диаметр22», «ГОСТГОСТ»), а настоящее значение отделено пробелом. Поэтому
    # считаем оба числа и печатаем оба.
    leaks, literal = [], 0
    for t in tables:
        for ri, r in enumerate(t["rows"]):
            for ci, val in enumerate(r):
                h = t["head"][ci] if ci < len(t["head"]) else ""
                nv, nh = G.norm_label(val), G.norm_label(h)
                if not (h and val and nv.startswith(nh) and nv != nh):
                    continue
                literal += 1
                if not val[len(h):].startswith((" ", " ")):
                    leaks.append((ri, h, val))
    print(f"   значений со склеенной подписью: {len(leaks)}"
          f"{' — ' + str(leaks[:3]) if leaks else ''}")
    print(f"   по буквальному критерию §6.2 (любое совпадение начала): {literal}")
    # Дрейф фикстуры. Строк должно быть столько же, сколько на живой странице:
    # это чистая разметка. Ячеек в фикстуре больше — на живой странице часть
    # ячеек скрыта CSS, и innerText отдаёт по ним пустоту. Поэтому сверять
    # GRAB_JS с эталоном можно только внутри одной среды: и то и другое здесь
    # мерится на фикстуре без CSS. Живое число печатаем рядом, чтобы потом
    # не принять этот дрейф за регресс правки.
    lp = live.get("pseudo") or {}
    if lp:
        dr = "ОК" if lp.get("rows") == truth["rows"] else "РАСХОЖДЕНИЕ"
        print(f"   дрейф фикстуры: строк живьём {lp.get('rows')} → в фикстуре {truth['rows']} "
              f"({dr}), ячеек {lp.get('cells')} → {truth['cells']} "
              f"(+{truth['cells'] - lp.get('cells', 0)} — без CSS видно скрытые)")

    # Страница без табличных строк не даёт «ОК»: сверять нечего, и зелёный свет
    # на пустом сравнении — это ровно тот молчаливый успех, из-за которого
    # регресс потом ищут неделю. Такая фикстура считается непроверяемой.
    if truth["rows"] == 0:
        print(f"   табличных строк в разметке нет — сверять нечего, критерий "
              f"для этой страницы даёт §3.1 (сужение запасной ветки)")
        print(f"   ИТОГ: НЕ ПРОВЕРЯЕТСЯ\n")
        return None, truth, got

    # Сверять детектор с TRUTH_JS смысла нет: правило в них одно и то же, и
    # сравнение было бы тавтологией. Поэтому оба критерия независимы от
    # детектора: число строк — из классов вёрстки сайта (§3.1 требует именно
    # такую сверку) и из ожидания ТЗ; число ячеек — из числа непустых подписей
    # в шапке, которую детектор читает отдельно от строк.
    want = EXPECT.get(path.stem)
    cls = truth["by_class"]["product_item_container"]
    ok_rows = got["lines"] == cls and (want is None or got["lines"] == want)
    per_row = sorted(set(len(r) for t in tables for r in t["rows"]))
    heads_n = sorted(set(len(t["head"]) for t in tables))
    ok_cells = per_row == heads_n
    # Выравнивание колонок. Фикстура сама по себе этот дефект не ловит: без CSS
    # видны все ячейки, и позиционное сопоставление кажется верным. На живой
    # странице часть ячеек скрыта, ячеек становится меньше, чем подписей в
    # шапке, и цена читалась из чужой — на прогоне это дало 4728 строк в
    # карантине из 4728 найденных. Поэтому проверяем не «поля есть», а
    # «поле каждой ячейки совпадает с полем её собственной подписи».
    # Съезд — это когда в шапке колонка цены есть, а ни одна ячейка строки её
    # поля не получила. Пустая цена в правильной ячейке съездом НЕ является:
    # это «УТОЧНИТЬ НАЛИЧИЕ», и такие строки уходят в карантин по §3.1.
    misaligned = 0
    for t in tables:
        if "price" not in t["fields"]:
            continue
        for rf in t["rowfields"]:
            if "price" not in rf:
                misaligned += 1
    print(f"   строк без поля цены при наличии её в шапке (съезд колонок): {misaligned}")
    ok_leak = not leaks and not misaligned
    print(f"   строк: детектор {got['lines']}, product-item-container {cls}, "
          f"ожидание ТЗ {want} — {'ОК' if ok_rows else 'НЕТ'}")
    print(f"   ячеек в строке {per_row} против подписей в шапке {heads_n} — "
          f"{'ОК' if ok_cells else 'НЕТ'}")
    print(f"   подпись снята полностью — {'ОК' if ok_leak else 'НЕТ'}")
    good = ok_rows and ok_cells and ok_leak
    print(f"   ИТОГ: {'СОШЛОСЬ' if good else 'РАСХОЖДЕНИЕ'}\n")
    return good, truth, got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    files = sorted(p for p in FIX.glob("*.html") if a.only.lower() in p.name.lower())
    if not files:
        print(f"нет фикстур в {FIX} — сначала py -3 catalog_fixtures.py")
        return 1
    bad = 0
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context(user_agent=V.UA, locale="ru-RU",
                            viewport={"width": 1400, "height": 950})
        # Никакой сети: контекст в офлайне, а фикстура не открывается по адресу,
        # а вставляется в страницу с диска. Через goto она не грузится вовсе —
        # скрипты Bitrix в сохранённом DOM ждут сети и вешают domcontentloaded
        # на все 30 секунд таймаута. set_content отдаёт разметку сразу, а ждать
        # скрипты нам и не нужно: вся структура уже в сохранённом HTML.
        ctx.set_offline(True)
        page = ctx.new_page()
        skip = 0
        for f in files:
            mfile = FIX / (f.stem + ".meta.json")
            meta = json.loads(io.open(mfile, encoding="utf-8").read()) if mfile.exists() else {}
            page.set_content(io.open(f, encoding="utf-8").read(), wait_until="commit",
                             timeout=30000)
            page.wait_for_timeout(800)
            ok, _, _ = check(page, meta, f)
            if ok is None:
                skip += 1
            elif not ok:
                bad += 1
        b.close()
    print(f"фикстур {len(files)}: сошлось {len(files) - bad - skip}, "
          f"не сошлось {bad}, не проверяется {skip}")
    print(f"\nсловарь §3.0: {len(G.COLMAP)} подписей → "
          f"{sorted(set(G.COLMAP.values()))}")
    G.report_unknown_cols()
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
