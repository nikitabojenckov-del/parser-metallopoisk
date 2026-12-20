# -*- coding: utf-8 -*-
"""Правка parse_prices.py: подпись цены, переписанная посреди листа.
Ничего не меняет, если якорь не найден ровно один раз."""
import sys, hashlib, io

P = sys.argv[1]
src = io.open(P, encoding="utf-8", newline="").read()
if "Подпись, переписанная посреди листа" in src:
    print("уже применено"); sys.exit(0)

OLD = '''                blocks, own_hdr = None, True
                continue
            # Единица, объявленная на весь лист: «Цена указана за 1 кг с НДС».'''

NEW = '''                blocks, own_hdr = None, True
                continue
            # Подпись, переписанная посреди листа. Когда таблицы стоят в ряд,
            # одна строка бывает шапкой для левой и данными для правой: у
            # Санесты на листе 8734 средняя таблица со строки 56 переходит на
            # «Цена руб/тн с НДС», но в этой же строке лежит цена 228000 из
            # правой таблицы, и вся строка отбраковывается как данные. Из-за
            # этого тонны ниже переключения оставались «метром» — 220 000 руб.
            # за метр трубы. Берём из такой строки только ячейки, где единица
            # написана словами; свою колонку они переобъявляют, чужие не трогают.
            if grid and own_hdr:
                cap = [c for c in cs
                       if MONEY.search(c["text"]) and not NUMCELL.match(c["text"])
                       and unit_from(c["text"])
                       and c["x1"] - c["x0"] <= page_w * 0.15]
                if cap:
                    anchors = apply_header(anchors, cap, page_w)
            # Единица, объявленная на весь лист: «Цена указана за 1 кг с НДС».'''

if src.count(OLD) != 1:
    print("ОТМЕНА: якорь найден %d раз" % src.count(OLD)); sys.exit(1)

src = src.replace(OLD, NEW, 1)
io.open(P, "w", encoding="utf-8", newline="").write(src)
print("готово, md5 =", hashlib.md5(src.encode("utf-8")).hexdigest())
