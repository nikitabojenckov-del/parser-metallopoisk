#!/usr/bin/env python3
"""
Финализация СПК v2: ждёт конца spk_all.py, затем:
  1) сверяет счёты по городам с эталоном baza/archive/spk_20261205/old_counts.json
  2) пересобирает prices_export.csv и веб-витрину
  3) коммитит с таблицей «было → стало»
Просадки >25% по городу помечаются в комментарии коммита (не блокируют:
ассортимент меняется, но сигнал для глаз).
Запуск фоном через potok_driver (job spk_fin).
"""
import csv, json, subprocess, sys, time, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = str(HERE.parent / ".venv" / "Scripts" / "python.exe")
HEAD_INN = "7810880589"
OLD = HERE / "baza" / "archive" / "spk_20261205" / "old_counts.json"

from spk_all import CITIES          # (sub, city)


def log(*a):
    print(datetime.datetime.now().strftime("[%H:%M:%S]"), *a, flush=True)


def proc_alive(pid):
    r = subprocess.run(
        ["powershell", "-Command",
         f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue) -ne $null"],
        capture_output=True, text=True)
    return "True" in r.stdout


def count_rows(path):
    if not path.exists():
        return None
    with open(path, encoding="utf-8-sig") as fh:
        return max(0, sum(1 for _ in fh) - 1)


def main():
    st = json.load(open(HERE / "potok_state.json", encoding="utf-8"))
    pid = st["current"].get("spk_all", {}).get("pid")
    while pid and proc_alive(pid):
        time.sleep(120)
    log("spk_all завершился, сверяю счёты")

    old = json.load(open(OLD, encoding="utf-8"))
    lines, warns, total_new, total_old = [], [], 0, 0
    for sub, city in CITIES:
        suffix = "" if sub == "spb" else f"_{sub}"
        new = count_rows(HERE / "baza" / "prices" / HEAD_INN /
                         f"spk_catalog{suffix}.csv")
        o = old.get(city, 0)
        total_old += o
        if new is None:
            warns.append(f"{city}: csv НЕТ (было {o})")
            continue
        total_new += new
        mark = ""
        if o and new < o * 0.75:
            mark = "  <-- просадка"
            warns.append(f"{city}: {o} -> {new}")
        lines.append(f"{city}: {o} -> {new}{mark}")
    report = "\n".join(lines)
    print(report, flush=True)
    log(f"ИТОГО: {total_old} -> {total_new}")

    for script in ("build_prices_export.py", "export_pricebase_web.py"):
        log(f"запуск {script}")
        r = subprocess.run([PY, "-X", "utf8", script], cwd=HERE,
                           capture_output=True, text=True)
        print(r.stdout[-1500:], flush=True)
        if r.returncode != 0:
            log(f"ОШИБКА {script}: {r.stderr[-500:]}")
            sys.exit(1)

    msg = (f"спк v2: пересбор 36 городов — {total_old} -> {total_new} позиций"
           + (f"; просадки: {'; '.join(warns[:6])}" if warns else ""))
    subprocess.run(["git", "add", "audit_adapterov.md"], cwd=HERE)
    subprocess.run(["git", "commit", "--allow-empty", "-m", msg], cwd=HERE)
    log("ГОТОВО: СПК в выгрузке, коммит сделан")
    if warns:
        log("ВНИМАНИЕ, просадки:\n" + "\n".join(warns))


if __name__ == "__main__":
    main()
