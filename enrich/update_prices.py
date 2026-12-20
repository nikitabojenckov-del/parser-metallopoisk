#!/usr/bin/env python3
"""
Поток обновления цен — один вход для ручного и планового запуска.

Гоняет по очереди готовые адаптеры сетей, затем пересборку витрины и,
если есть изменения, коммитит данные. Каждый шаг независим: упавший адаптер
не роняет остальные (пишем в лог и идём дальше).

  py -3 update_prices.py            # адаптеры + пересборка + коммит
  py -3 update_prices.py --no-commit
  py -3 update_prices.py --only ag,mt   # только перечисленные адаптеры
"""
import subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"
LOG = HERE / "update_prices.log"

# (ключ, скрипт, аргументы, таймаут_мин)
ADAPTERS = [
    ("mt",     "mt_prices.py",     [],                15),
    ("ag",     "ag_prices.py",     [],                20),
    ("ferrum", "ferrum_prices.py", [],                20),
    ("spk",    "spk_catalog.py",   [],                90),
]
REBUILD = [
    ("build",  "build_prices_export.py",  [], 15),
    ("export", "export_pricebase_web.py", [], 15),
]


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def run(script, args, timeout_min):
    cmd = [str(PY), "-X", "utf8", str(HERE / script), *args]
    try:
        p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout_min * 60)
        tail = "\n".join((p.stdout or "").strip().splitlines()[-4:])
        return p.returncode, tail + ("\nERR: " + p.stderr[-300:]
                                     if p.returncode else "")
    except subprocess.TimeoutExpired:
        return -1, f"ТАЙМАУТ {timeout_min} мин"


def main():
    only = None
    if "--only" in sys.argv:
        only = set(sys.argv[sys.argv.index("--only") + 1].split(","))
    no_commit = "--no-commit" in sys.argv

    log("=== update_prices старт ===")
    failed = []
    for key, script, args, tmo in ADAPTERS:
        if only and key not in only:
            continue
        log(f"адаптер {key} ({script}) ...")
        rc, tail = run(script, args, tmo)
        log(tail)
        if rc:
            failed.append(key)
            log(f"!! {key} завершился с кодом {rc}")
        else:
            log(f"адаптер {key} ок")

    for key, script, args, tmo in REBUILD:
        log(f"пересборка {key} ...")
        rc, tail = run(script, args, tmo)
        log(tail)
        if rc:
            failed.append(key)
            log(f"!! пересборка {key} код {rc}")
            break

    if not no_commit and not failed:
        rc, tail = subprocess.run and (0, "")
        add = subprocess.run(["git", "add", "enrich/baza/prices_export.csv",
                              "enrich/baza/prices_quarantine.csv",
                              "price-base/data.json"],
                             cwd=HERE.parent, capture_output=True, text=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"],
                              cwd=HERE.parent)
        if diff.returncode:
            cm = subprocess.run(
                ["git", "commit", "-m",
                 f"prices: плановое обновление сетей "
                 f"({time.strftime('%Y-%m-%d')})"],
                cwd=HERE.parent, capture_output=True, text=True,
                encoding="utf-8", errors="replace")
            log("коммит: " + (cm.stdout or cm.stderr).strip().splitlines()[-1]
                if (cm.stdout or cm.stderr) else "коммит: ?")
        else:
            log("изменений нет — коммит не нужен")

    log(f"=== update_prices финиш: "
        f"{'ОШИБКИ: ' + ','.join(failed) if failed else 'всё ок'} ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
