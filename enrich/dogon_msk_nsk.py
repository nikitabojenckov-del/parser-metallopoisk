#!/usr/bin/env python3
"""Догон разведки прайсов: Новосибирск (все) + Москва (порции) -> llm -> rebuild.
Запуск: ..\.venv\Scripts\python.exe -X utf8 dogon_msk_nsk.py
"""
import subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"


def run(name, cmd, timeout_min):
    print(f"--- {name} {time.strftime('%H:%M:%S')} ---", flush=True)
    p = subprocess.run([str(PY), "-X", "utf8"] + cmd, cwd=HERE,
                       timeout=timeout_min * 60)
    print(f"--- {name} rc={p.returncode} {time.strftime('%H:%M:%S')} ---",
          flush=True)
    return p.returncode


def main():
    msk_offset = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    run("discovery_nsk", ["price_discovery.py", "--city", "Новосибирск",
                          "--all", "--append"], 180)
    run("discovery_msk", ["price_discovery.py", "--city", "Москва",
                          "--limit", "60", "--offset", str(msk_offset),
                          "--append"], 180)
    run("llm_batch", ["llm_batch.py", "--max-seconds", "5400"], 120)
    run("build_export", ["build_prices_export.py"], 30)
    run("export_web", ["export_pricebase_web.py"], 30)
    print("=== dogon done ===", flush=True)


if __name__ == "__main__":
    main()
