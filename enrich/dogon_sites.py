# -*- coding: utf-8 -*-
"""Догоняющий прогон сайт-классификатора (§8г) без пересбора города.

Берёт готовый добор (spb-loop.csv — вердикты уже проставлены, сайты добраны),
прогоняет ТОЛЬКО анализ сайтов (analyze_site из воронки, с IP пользователя) и
применяет точечно правило §8г: если на сайте монтаж/стройка/изготовление и это не
явная торговля со склада — уводим поставщика/кандидата в «не то (клиент)».
Остальные вердикты берём как есть — их пересчёт тут не нужен.

    py -3 dogon_sites.py spb-loop.csv voronka_санкт-петербург.csv

Требуется поднятый доступ к сайтам (твой IP) — тот же, что и для добора.
"""
import csv
import sys

import voronka as v

# иммунитет §8г — имя явного поставщика (из rules.md / воронки)
NAME_SUPP = ("МЕТАЛЛОПРОКАТ", "МЕТАЛЛОБАЗА", "МЕТАЛЛОТОРГ", "ПРОКАТ",
             "МЕТАЛЛСЕРВИС", "МЕТАЛЛОСЕРВИС")
SITE_COLS = ("Сайт: сортамент", "Сайт: городов", "Сайт: склад", "Сайт: склад-маркер",
             "Сайт: дропшип", "Сайт: услуги", "Сайт: маркер", "E-mail (сайт)")


def main():
    if len(sys.argv) < 3:
        print("usage: py -3 dogon_sites.py <вход.csv> <выход.csv>")
        sys.exit(1)
    src, out = sys.argv[1], sys.argv[2]

    with open(src, encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh, delimiter=";")
        cols = rd.fieldnames[:]
        rows = list(rd)
    for c in SITE_COLS:
        if c not in cols:
            cols.append(c)
    for r in rows:
        for c in SITE_COLS:
            r.setdefault(c, "")

    # анализ сайтов — переиспользуем воронку (её кэш, её analyze_site)
    v.stage_sites(rows)

    # общие/сетевые сайты (≥3 разных ИНН на домен) — не свой сайт, §8г их пропускает
    shared_doms = v.shared_site_domains(rows)

    # §8г точечно: монтаж/стройка → клиент
    demoted = []
    for r in rows:
        if (r.get("Почему") or "").startswith(("ревизия", "ручная метка", "глобальная", "общий директор")):
            continue
        if r.get("Вердикт") not in ("поставщик", "кандидат"):
            continue
        nmn = v.nrm(r.get("Название") or "")
        if r.get("Города сети") or "сеть (" in (r.get("Почему") or "") \
                or r.get("Е-Металл") == "да" or any(k in nmn for k in NAME_SUPP):
            continue
        try:
            _sort = int(r.get("Сайт: сортамент") or 0)
        except (ValueError, TypeError):
            _sort = 0
        site_stroy = r.get("Сайт: услуги") == "монтаж/стройка" \
            and not (r.get("Сайт: склад") == "да" and _sort >= 3) \
            and v.site_dom(r.get("Сайт")) not in shared_doms
        if site_stroy:
            demoted.append((r.get("Вердикт"), r.get("Название") or ""))
            r["Вердикт"] = "не то"
            r["Почему"] = "сайт: монтаж/стройка/изготовление, не торговля — потенциальный клиент"

    # ПОВЫШЕНИЕ ПО САЙТУ (симметрия §8г): свой склад-сайт → поставщик
    promoted = []
    for r in rows:
        if r.get("Вердикт") not in ("перекуп?", "кандидат"):
            continue
        why_l = (r.get("Почему") or "").lower()
        if any(k in why_l for k in ("метка", "директор", "витрин", "ревизия", "глобальн")):
            continue
        dom = v.site_dom(r.get("Сайт") or "")
        if not dom or dom in shared_doms:
            continue
        try:
            _srt = int(r.get("Сайт: сортамент") or 0)
        except (ValueError, TypeError):
            _srt = 0
        if r.get("Сайт: склад") == "да" and _srt >= 3 and r.get("Сайт: услуги") != "монтаж/стройка":
            promoted.append((r.get("Вердикт"), r.get("Название") or ""))
            r["Вердикт"] = "поставщик"
            r["Почему"] = f"сайт: склад + сортамент {_srt} групп — торговля со склада"

    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    print(f"\nГотово: {out}")
    print(f"Сайт-классификатор увёл в клиенты: {len(demoted)}")
    for verdict, name in demoted[:50]:
        print(f"   {verdict:10} -> не то | {name}")
    print(f"Повышено до поставщика (свой склад-сайт): {len(promoted)}")
    for verdict, name in promoted[:50]:
        print(f"   {verdict:10} -> поставщик | {name}")


if __name__ == "__main__":
    main()
