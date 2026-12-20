# -*- coding: utf-8 -*-
"""Собрать baza/sites_seed.csv (ИНН;Сайт) из финального добора.

Чтобы полный прогон воронки НЕ искал уже найденные сайты заново — он подхватит
их из сида по ИНН. Берём только строки с реальным сайтом (не пустые, не
«агрегатор убран»).

    py -3 build_sites_seed.py spb-final2.csv
    # можно несколько файлов — накопит по всем городам:
    py -3 build_sites_seed.py voronka_новосибирск.csv voronka_иркутск.csv spb-final2.csv
"""
import csv
import os
import sys

BAZA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baza")
OUT = os.path.join(BAZA, "sites_seed.csv")


def main():
    if len(sys.argv) < 2:
        print("usage: py -3 build_sites_seed.py <добор1.csv> [<добор2.csv> ...]")
        sys.exit(1)

    # существующий сид (накапливаем, не затираем прошлые города)
    seed = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8-sig", newline="") as fh:
            for rr in csv.reader(fh, delimiter=";"):
                if len(rr) >= 2 and rr[0] and rr[0] != "ИНН" and rr[1].strip():
                    seed[rr[0].strip()] = rr[1].strip()

    added = 0
    for path in sys.argv[1:]:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh, delimiter=";"):
                inn = (r.get("ИНН") or "").strip()
                site = (r.get("Сайт") or "").strip()
                if inn and site and (r.get("Сайт: добор") or "") != "агрегатор (убран)":
                    if seed.get(inn) != site:
                        seed[inn] = site
                        added += 1

    os.makedirs(BAZA, exist_ok=True)
    with open(OUT, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["ИНН", "Сайт"])
        for inn, site in sorted(seed.items()):
            w.writerow([inn, site])

    print(f"Готово: {OUT}")
    print(f"Всего сайтов в сиде: {len(seed)} (добавлено/обновлено {added})")


if __name__ == "__main__":
    main()
