#!/usr/bin/env python3
"""СПК — обход всех живых городских поддоменов (2026-12-03).

Все позиции пишем на головной ИНН сети (7810880589, «поставщик» в мастере),
город — в «ГородСклада» (подход Феррума). У каждого города свой csv/checkpoint
(spk_catalog_<sub>.csv) — обрыв ничего не теряет, повтор продолжит.

Запуск (из папки enrich):  py -3 spk_all.py [--max-seconds 0]
"""
import subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"
HEAD_INN = "7810880589"

# (поддомен, город) — проверены живыми 2026-12-03
# 2026-12-05: spb в списке первым — полный пересбор v2 (добор «по запросу»
# из карточек), старые срезы в baza/archive/spk_20261205/
CITIES = [
    ("spb", "Санкт-Петербург"),
    ("novosibirsk", "Новосибирск"), ("kazan", "Казань"), ("samara", "Самара"),
    ("rostov", "Ростов-на-Дону"), ("chelyabinsk", "Челябинск"), ("perm", "Пермь"),
    ("ufa", "Уфа"), ("krasnoyarsk", "Красноярск"), ("voronezh", "Воронеж"),
    ("omsk", "Омск"), ("tyumen", "Тюмень"), ("tula", "Тула"),
    ("kemerovo", "Кемерово"), ("krasnodar", "Краснодар"), ("izhevsk", "Ижевск"),
    ("saratov", "Саратов"), ("volgograd", "Волгоград"), ("sochi", "Сочи"),
    ("surgut", "Сургут"), ("habarovsk", "Хабаровск"),
    ("vladivostok", "Владивосток"), ("astrahan", "Астрахань"),
    ("belgorod", "Белгород"), ("stavropol", "Ставрополь"), ("barnaul", "Барнаул"),
    ("irkutsk", "Иркутск"), ("tomsk", "Томск"), ("ryazan", "Рязань"),
    ("penza", "Пенза"), ("lipetsk", "Липецк"), ("cheboksary", "Чебоксары"),
    ("yaroslavl", "Ярославль"), ("abakan", "Абакан"), ("miass", "Миасс"),
    ("tagil", "Нижний Тагил"),
]


def main():
    max_s = float(sys.argv[sys.argv.index("--max-seconds") + 1]) \
        if "--max-seconds" in sys.argv else 0
    t0 = time.time()
    for i, (sub, city) in enumerate(CITIES, 1):
        print(f"\n===== [{i}/{len(CITIES)}] {city} ({sub}.spk.ru) =====", flush=True)
        cmd = [str(PY), "-X", "utf8", "-u", str(HERE / "spk_catalog.py"),
               "--host", f"{sub}.spk.ru", "--inn", HEAD_INN, "--city", city]
        rc = subprocess.call(cmd, cwd=HERE)
        print(f"===== {city}: rc={rc} =====", flush=True)
        if max_s and time.time() - t0 > max_s:
            print("стоп-бюджет — повторный запуск продолжит с этого города")
            return 0
    print("\nВСЕ ГОРОДА СПК ОБОЙДЕНЫ — запусти build_prices_export + "
          "export_pricebase_web", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
