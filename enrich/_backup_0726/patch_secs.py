# -*- coding: utf-8 -*-
"""Правка заголовков разделов в parse_prices.py.

Запуск:  py -3 _backup_0726\patch_secs.py
Скрипт меняет файл только если все пять кусков найдены ровно по одному разу.
"""
import io, os, sys, hashlib, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "parse_prices.py")
BAK = os.path.join(HERE, "parse_prices.py.bak_secs")
WANT_BEFORE = "2152cb621d0ff94cb06c112ea6cd7b26"
WANT_AFTER = "acf5041e25c54ce87d057feca408915d"

PATCHES = [
(
'''SECNUM = re.compile(r"\\s*[<>]\\s*[\\d.,]+\\s*т?\\s*(?:до\\s*[\\d.,]+\\s*т?)?\\s*$", re.I)
''',
'''SECNUM = re.compile(r"\\s*[<>]\\s*[\\d.,]+\\s*т?\\s*(?:до\\s*[\\d.,]+\\s*т?)?\\s*$", re.I)
# «Цены на ТРУБУ электросварную профильную ASTM A554 от 13.09.2022» — в названии
# товара ни «цены на», ни дата прайса не нужны: это подпись самой таблицы.
SECLEAD = re.compile(r"^\\s*цен[аы]?\\s+на\\s+", re.I)
SECDATE = re.compile(r"\\s+от\\s+\\d{1,2}\\.\\d{1,2}\\.\\d{2,4}\\s*$")


def sec_norm(t):
    """Приводит заголовок раздела к виду, годному для названия товара."""
    t = SECNUM.sub("", t)
    t = SECDATE.sub("", t)
    t = SECLEAD.sub("", t)
    return SECTAIL.sub("", t).strip(" ,;.:-")[:120]
'''
),
(
'''                blocks, own_hdr = None, True
                continue
''',
'''                # Строка-шапка из одной ячейки, отцентрованная по листу, —
                # это ещё и заголовок раздела: «Цены на ТРУБУ электросварную
                # AISI 304 EN 10217-7» на стр. 55 у Волхонки. is_header_row
                # забирает её себе, потому что в ней есть слово «цены», и без
                # этого раздел со стр. 52 тянулся на следующие две страницы.
                if len(cs) == 1:
                    t = re.sub(r"\\s+", " ", cs[0]["text"]).strip()
                    mid = (cs[0]["x0"] + cs[0]["x1"]) / 2
                    if (page_w and abs(mid - page_w / 2) <= 8
                            and WORD.search(t) and 4 <= len(t) <= 110
                            and len(t.split()) <= 12 and not JUNKHDR.search(t)
                            and not PROSE.search(t)):
                        sh = sec_slot(secs, cs[0]["x0"])
                        sh["lines"], sh["fresh"] = [t], False
                        sh["text"] = sec_norm(t)
                        seq += 1
                        sh["seq"] = seq
                blocks, own_hdr = None, True
                continue
'''
),
(
'''                    wide["text"] = SECNUM.sub("", " ".join(wide["lines"]))
                    wide["text"] = SECTAIL.sub("", wide["text"]).strip(" ,;.:-")[:120]
''',
'''                    wide["text"] = sec_norm(" ".join(wide["lines"]))
'''
),
(
'''                    if min(c["x0"] for c in lst) > blocks[k]["x0"] + 0.35 * (pbx0 - blocks[k]["x0"]):
                        continue
''',
'''                    x0min = min(c["x0"] for c in lst)
                    # Строка из одной-единственной ячейки — кандидат в заголовок
                    # раздела: у него нет соседей по строке. Такой заголовок
                    # либо прижат к левому краю таблицы, либо отцентрован по
                    # листу («СОРТ НЕРЖАВЕЮЩИЙ», «Доска», «Гибкие связи»).
                    # Подпись колонки («Включает НДС» над ценой, «под сварку»
                    # над своим столбцом) не делает ни того, ни другого.
                    solo = len(cs) == 1
                    frac = 0.5 if solo else 0.35
                    left = x0min <= blocks[k]["x0"] + frac * (pbx0 - blocks[k]["x0"])
                    mid = (x0min + max(c["x1"] for c in lst)) / 2
                    center = solo and page_w and abs(mid - page_w / 2) <= 8
                    if not left and not center:
                        continue
'''
),
(
'''                    if (WORD.search(t) and 4 <= len(t) <= 90
                            and len(words) <= 8 and not JUNKHDR.search(t)
''',
'''                    # Одинокая строка-заголовок бывает длиннее обычной подписи:
                    # «Труба бесшовная холоднодеформированная ст. 08Х18Н10Т /
                    # 12Х18Н10Т, ГОСТ 9941-81» — 11 слов.
                    lim, wlim = (110, 12) if solo else (90, 8)
                    if (WORD.search(t) and 4 <= len(t) <= lim
                            and len(words) <= wlim and not JUNKHDR.search(t)
'''
),
(
'''                        s["text"] = SECNUM.sub("", " ".join(s["lines"]))
                        s["text"] = SECTAIL.sub("", s["text"]).strip(" ,;.:-")[:120]
''',
'''                        s["text"] = sec_norm(" ".join(s["lines"]))
'''
),
]


def main():
    data = io.open(SRC, "rb").read()
    before = hashlib.md5(data).hexdigest()
    print("parse_prices.py: %dбайт, md5 %s" % (len(data), before))
    if before != WANT_BEFORE:
        print("✗ файл не тот, который ждали (ожидался %s). Ничего не меняю." % WANT_BEFORE)
        return 1
    s = data.decode("utf-8")
    if "\r" in s:
        print("✗ в файле есть CR. Ничего не меняю.")
        return 1
    for i, (old, new) in enumerate(PATCHES, 1):
        n = s.count(old)
        if n != 1:
            print("✗ кусок %d найден %d раз вместо одного. Ничего не меняю." % (i, n))
            return 1
        s = s.replace(old, new)
        print("  кусок %d — ok" % i)
    out = s.encode("utf-8")
    after = hashlib.md5(out).hexdigest()
    print("получилось: %dбайт, md5 %s" % (len(out), after))
    if after != WANT_AFTER:
        print("✗ не совпало с проверенным вариантом (%s). Ничего не меняю." % WANT_AFTER)
        return 1
    if "--dry" in sys.argv:
        print("✓ проверка прошла, файл не тронут (--dry)")
        return 0
    shutil.copyfile(SRC, BAK)
    io.open(SRC, "wb").write(out)
    print("✓ готово. Копия прежнего файла: %s" % BAK)
    return 0


if __name__ == "__main__":
    sys.exit(main())
