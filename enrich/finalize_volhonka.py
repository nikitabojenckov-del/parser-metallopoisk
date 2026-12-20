#!/usr/bin/env python3
"""
Финализация Волхонки: ждёт конца volhonka_catalog.py (с авторестартом при
обрыве, до 4 попыток), затем:
  1) удаляет протухшие LLM-строки (pricelist.pdf 2022) из prices_items.csv
  2) пересобирает prices_export.csv и веб-витрину
  3) коммитит с цифрами
Запуск фоном через potok_driver (job volhonka_fin).
"""
import csv, json, shutil, subprocess, sys, time, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = str(HERE.parent / ".venv" / "Scripts" / "python.exe")
INN = "5402057207"
STATE = HERE / "baza" / "prices" / INN / "volhonka_state.json"
ITEMS = HERE / "baza" / "prices_items.csv"


def log(*a):
    print(datetime.datetime.now().strftime("[%H:%M:%S]"), *a, flush=True)


def crawl_done():
    try:
        s = json.load(open(STATE, encoding="utf-8"))
        return bool(s["cards"]) and len(set(s["done"])) >= len(s["cards"])
    except Exception:
        return False


def crawl_progress():
    try:
        s = json.load(open(STATE, encoding="utf-8"))
        return len(set(s["done"])), len(s["cards"])
    except Exception:
        return None, None


def proc_alive(pid):
    r = subprocess.run(
        ["powershell", "-Command",
         f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue) -ne $null"],
        capture_output=True, text=True)
    return "True" in r.stdout


def main():
    st = json.load(open(HERE / "potok_state.json", encoding="utf-8"))
    pid = st["current"].get("volhonka", {}).get("pid")

    for attempt in range(1, 5):
        waited = 0
        while not crawl_done():
            if pid and not proc_alive(pid):
                break
            time.sleep(60)
            waited += 1
            if waited % 15 == 0:
                d, t = crawl_progress()
                log(f"жду обход Волхонки: карточек {d}/{t} (попытка {attempt})")
        if crawl_done():
            break
        log(f"прогон умер/оборвался, рестарт #{attempt} (checkpoint цел)")
        subprocess.Popen([PY, "-X", "utf8", "-u", "volhonka_catalog.py"],
                         cwd=HERE,
                         stdout=open(HERE / "potok_logs" /
                                     f"volhonka_resume_{attempt}.log", "w",
                                     encoding="utf-8"),
                         stderr=subprocess.STDOUT)
        time.sleep(30)
        pid = None          # дальше следим только по state
    if not crawl_done():
        log("НЕ ДОЕХАЛО за 4 попытки — выхожу без финализации")
        sys.exit(2)

    # 1) purge LLM-строк 2022 года
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    shutil.copy(ITEMS, HERE / "baza" / "archive" / f"prices_items_{stamp}.csv")
    rows = list(csv.DictReader(open(ITEMS, encoding="utf-8-sig"),
                               delimiter=";"))
    keep = [r for r in rows
            if not (r["ИНН"] == INN and r["Файл"] == "pricelist.pdf")]
    log(f"prices_items: было {len(rows)}, убрано {len(rows) - len(keep)} "
        f"строк Волхонки-2022")
    with open(ITEMS, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys(), delimiter=";")
        w.writeheader()
        w.writerows(keep)

    # 2) пересборка выгрузки и витрины
    for script in ("build_prices_export.py", "export_pricebase_web.py"):
        log(f"запуск {script}")
        r = subprocess.run([PY, "-X", "utf8", script], cwd=HERE,
                           capture_output=True, text=True)
        print(r.stdout[-2000:], flush=True)
        if r.returncode != 0:
            log(f"ОШИБКА {script}: {r.stderr[-500:]}")
            sys.exit(1)

    # 3) коммит
    s = json.load(open(STATE, encoding="utf-8"))
    n = len(s["rows"])
    subprocess.run(["git", "add", "baza/prices_items.csv"], cwd=HERE)
    subprocess.run(["git", "commit", "-m",
                    f"волхонка: каталог вместо PDF-2022 — {n} позиций "
                    f"из {len(s['done'])} карточек; LLM-строки 2022 удалены"],
                   cwd=HERE)
    log("ГОТОВО: Волхонка в выгрузке, коммит сделан")


if __name__ == "__main__":
    main()
