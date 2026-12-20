#!/usr/bin/env python3
"""Металлсервис: обход каталога по всем живым региональным URL (мультигород).

Проверка 2026-12-04 показала: ассортимент и цены региональных каталогов
разные (мск категория дала 7 строк против 1 в спб) — мультигород из карточек
не полон. Каждый регион проходит полный краул с чекпоинтом (mc_state_<slug>),
уже сохранённые SKU-карточки пропускаются (таблица складов у них общая).

СПб пропускаем — его полный краул завершён 20.11 (6186/6186).
Запуск (из папки enrich):  py -3 mc_all.py
"""
import subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"

# живые /region/<slug>/ (пробены 2026-12-04, 404 отсеклись), спб уже пройден
REGIONS = [
    ("msk", "Москва"), ("novosibirsk", "Новосибирск"),
    ("ekaterinburg", "Екатеринбург"), ("perm", "Пермь"),
    ("chelyabinsk", "Челябинск"), ("nnovgorod", "Нижний Новгород"),
    ("bryansk", "Брянск"), ("samara", "Самара"),
    ("krasnodar", "Краснодар"), ("barnaul", "Барнаул"),
    ("kursk", "Курск"), ("krasnoyarsk", "Красноярск"),
    ("izhevsk", "Ижевск"), ("taganrog", "Таганрог"),
    ("kemerovo", "Кемерово"), ("penza", "Пенза"),
    ("omsk", "Омск"), ("cheboksary", "Чебоксары"),
    ("ufa", "Уфа"), ("stavropol", "Ставрополь"),
    ("balakovo", "Балаково"), ("belgorod", "Белгород"),
]

for n, (slug, city) in enumerate(REGIONS, 1):
    print(f"\n===== [{n}/{len(REGIONS)}] {city} ({slug}) =====", flush=True)
    t0 = time.time()
    rc = 0
    # даём до трёх подходов на регион (чекпоинт продолжает, не пересчитывает):
    # rc=2 — «не закончено» (таймаут/обрыв), rc=1 — падение на старте
    # (2026-12-05: DNS-обрыв mc.ru косил регионы по одному без ретраев)
    for attempt in range(3):
        p = subprocess.run([str(PY), "-X", "utf8", "mc_catalog.py",
                            "--region", slug, "--city", city], cwd=HERE)
        rc = p.returncode
        if rc == 0:
            break
        if attempt < 2:
            time.sleep(60)   # краткий обрыв сети/DNS успеет восстановиться
    print(f"===== {city}: rc={rc}, {int((time.time()-t0)//60)} мин =====", flush=True)

print("\nВСЕ РЕГИОНЫ МС ОБОЙДЕНЫ — запусти build_prices_export + export_pricebase_web")
