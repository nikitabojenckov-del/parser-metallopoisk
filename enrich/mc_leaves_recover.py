# -*- coding: utf-8 -*-
"""Добор карточек mc.ru, которые обходчик пропустил с +0 до появления
сохранения карточек в mc_catalog.py.

Логика: все посещённые страницы (mc_state.json: seen − queue) минус страницы,
давшие строки (URL в mc_rows.jsonl), минус уже сохранённые карточки
(mc_leaf_*.html) = страницы-кандидаты. Рендерим каждую; если на странице
есть реальная цена — сохраняем HTML для llm_batch.

Запуск (из папки enrich):
  py -3 mc_leaves_recover.py --max-seconds 250
"""
import argparse, io, json, re, time
from pathlib import Path

import mc_catalog as M  # MC_PRICE_RE, OUTDIR, RBASE

OUTDIR = M.OUTDIR
STATE = OUTDIR / "mc_state.json"
ROWS = OUTDIR / "mc_rows.jsonl"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-seconds", type=float, default=250)
    args = ap.parse_args()
    t0 = time.time()

    ck = json.load(open(STATE, encoding="utf-8"))
    seen = set(ck["seen"]) - set(ck["queue"])
    have_rows = set()
    if ROWS.exists():
        for line in io.open(ROWS, encoding="utf-8"):
            try:
                u = json.loads(line).get("URL") or ""
            except Exception:
                continue
            if u:
                have_rows.add(u.rstrip("/").split("/")[-1])
    todo = [s for s in sorted(seen - have_rows)
            if not (OUTDIR / M.leaf_name(s)).exists()]
    print(f"кандидатов на досмотр: {len(todo)}")

    from playwright.sync_api import sync_playwright
    done_n = saved_n = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="ru-RU",
                                   ignore_https_errors=True).new_page()
        for s in todo:
            if time.time() - t0 > args.max_seconds:
                print("  … стоп по таймеру, запусти ещё раз")
                break
            u = f"{M.RBASE}/metalloprokat/{s}"
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                html = page.content()
            except Exception as e:
                print(f"  ! {s[:40]}: {type(e).__name__}")
                continue
            done_n += 1
            if M.MC_PRICE_RE.search(html):
                (OUTDIR / M.leaf_name(s)).write_text(html,
                                                     encoding="utf-8")
                saved_n += 1
            if done_n % 20 == 0:
                print(f"  досмотрено {done_n}/{len(todo)}, сохранено {saved_n}",
                      flush=True)
        browser.close()
    print(f"\nГотово: досмотрено {done_n}, сохранено карточек {saved_n}")


if __name__ == "__main__":
    main()
