#!/usr/bin/env python3
"""Пакетное LLM-извлечение позиций по манифесту разведки прайсов.

Обходит все компании из baza/prices_manifest.csv (или выбранные --inn),
для каждого файла из колонки «Файлы» гоняет llm_price_extract по фрагментам.
Резюмируемость — на уровне фрагментов (общий state с llm_price_extract):
обрыв/таймаут ничего не теряет, повторный запуск продолжает с места.

Запуск (из папки enrich):
  py -3 llm_batch.py                          # всё по манифесту
  py -3 llm_batch.py --inn 7810561960         # одна компания
  py -3 llm_batch.py --max-seconds 270        # стоп-бюджет по времени
  py -3 llm_batch.py --test                   # сухой прогон: что будет обработано,
                                              # без вызова LLM, без записи state/CSV
"""
import argparse, csv, io, json, sys, time
from pathlib import Path

csv.field_size_limit(sys.maxsize)   # в HTML/CSV бывают ячейки >128 КБ

import llm_price_extract as X
from stateio import atomic_json_dump

BAZA = X.BAZA
OUT_CSV = X.OUT_CSV
STATE = BAZA / "prices_items_llm_state.json"
COLS = ["ИНН", "Поставщик", "Файл", "Стр", "rawName", "Марка", "Размер",
        "Цена", "Ед", "Цена2", "Ед2", "Модель"]

# Реальная цена в HTML: ≥3 цифр + руб/₽, без заглушек «0 руб.»/«по запросу».
import re as _re
PRICE_RE = _re.compile(r"(?<![\d.,])(?!0(?:[.,]0+)?\s*(?:руб|₽))"
                       r"\d{3}[\d\s]{0,8}(?:[.,]\d+)?\s*(?:руб|₽)")

# Сети с детерминированными адаптерами: их каталоги/прайсы уже собраны
# бесплатно и полнее, чем любой LLM-проход. LLM по их файлам — чистый расход
# (2026-12-03: Металлсервис съел 2699 вызовов = 80% всего бюджета LLM).
ADAPTER_FILES = {"mc_catalog.csv", "ag_price.csv", "mt_price.csv",
                 "spk_catalog.csv", "ferrum_price.csv"}

# Сохранённые карточки товаров краулера mc.ru: структурированные данные из них
# уже в mc_catalog.csv, а каждая карточка — отдельный вызов LLM. Пропускаем.
LEAF_RE = _re.compile(r"^mc_leaf_.*\.html$", _re.I)

# Потолок фрагментов на файл: страницы-каталоги на сотни экранов — работа для
# краулера/адаптера, а не LLM. ХОРТС (188 фрагментов одним xlsx) — легитимный
# потолок, под него и взят запас.
# 2026-12-18: было 200 — файлы с total > 200 (Хопёр 1003, ХОРТС 603) застревали
# навсегда (len(done)=200 < len(chunks) — никогда не «готов»), каждый прогон
# снова печатал «берём первые 200» и крутился вхолостую (Токены: вход 0).
# Теперь 500, и потолок применяется ДО проверки завершения (см. eff ниже):
# файл готов, когда обработаны первые MAX_CHUNKS фрагментов.
MAX_CHUNKS = 500


def chunks_of(path):
    ext = path.suffix.lower()
    if ext == ".pdf":
        return X.pdf_chunks(path)
    if ext in (".xls", ".xlsx"):
        return X.sheet_chunks(path)
    if ext == ".html":
        return X.html_chunks(path)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", nargs="*", default=[], help="только эти ИНН")
    ap.add_argument("--max-seconds", type=float, default=0,
                    help="остановиться по бюджету времени (продолжит при повторе)")
    ap.add_argument("--test", action="store_true",
                    help="сухой прогон: показать, что будет обработано; LLM не зовём, "
                         "state/CSV не пишем, lock не берём")
    args = ap.parse_args()
    dry = bool(args.test)   # --test: только диагностика, никаких побочных эффектов

    # аварийный стоп (баланс LLM на нуле и т.п.): флаг-файл → тихий выход,
    # state не трогаем, драйвер и конвейеры пропускают шаг без ошибок
    if not dry and (BAZA / "llm_disabled.flag").exists():
        print("LLM отключён флагом baza/llm_disabled.flag — выхожу")
        sys.exit(0)

    key = folder = model = base = None
    if not dry:
        key, folder, model, base = X.load_config()
        if not key or not folder:
            sys.exit("Нет yandex_api_key/yandex_folder_id в enrich/config.json")

    # один писатель state-файла на машину: повторный запуск тихо выходит
    lock = BAZA / "llm_batch.lock"
    if not dry:
        if lock.exists():
            try:
                pid = int(lock.read_text().strip())
                out = __import__("subprocess").run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                    capture_output=True, timeout=20).stdout.decode("cp866", "replace")
                if str(pid) in out:
                    print(f"llm_batch уже идёт (pid {pid}) — выхожу")
                    sys.exit(0)
            except Exception:
                pass
        lock.write_text(str(__import__("os").getpid()))
        import atexit
        atexit.register(lambda: lock.exists() and lock.unlink())

    rows = list(csv.DictReader(io.open(BAZA / "prices_manifest.csv",
                                       encoding="utf-8-sig"), delimiter=";"))
    if args.inn:
        want = set(args.inn)
        rows = [r for r in rows if (r.get("ИНН") or "") in want]

    state = json.load(open(STATE, encoding="utf-8")) if STATE.exists() else {}
    if dry:
        fh = None
        w = None
    else:
        fh = io.open(OUT_CSV, "a", encoding="utf-8-sig", newline="")
        w = csv.DictWriter(fh, fieldnames=COLS, delimiter=";", restval="")
        if OUT_CSV.stat().st_size == 0:
            w.writeheader()

    t_start = time.time()
    tot = {"prompt": 0, "completion": 0}
    rows_n = files_n = skipped = 0
    dry_chunks = dry_capped = 0
    stopped = False

    for r in rows:
        inn = (r.get("ИНН") or "").strip()
        sup = (r.get("Поставщик") or "").strip()
        files = [f.strip() for f in (r.get("Файлы") or "").split("|") if f.strip()]
        if not files:
            skipped += 1
            continue
        # сеть покрыта адаптером — LLM по её файлам не нужен вообще
        pdir = BAZA / "prices" / inn
        if pdir.is_dir() and any((pdir / f).exists() for f in ADAPTER_FILES):
            print(f"\n{sup[:40]} — покрыт адаптером сети, LLM пропуск")
            continue
        for rel in files:
            path = BAZA / rel
            if not path.exists():
                continue
            if LEAF_RE.search(path.name):
                continue
            chunks = None
            try:
                chunks = chunks_of(path)
            except Exception as e:
                print(f"  ! не читается {path.name}: {type(e).__name__} "
                      f"{str(e)[:80]}", file=sys.stderr)
                continue
            if chunks is None:
                continue
            fkey = f"{inn}/{path.name}"
            done = set(state.get(fkey, []))
            # Потолок — ДО проверки завершения (баг 2026-12-18): раньше файл с
            # total > MAX_CHUNKS сравнивался целиком (200 >= 1003 — никогда),
            # каждый прогон снова «брал первые 200» и крутился вхолостую.
            capped = len(chunks) > MAX_CHUNKS
            eff = chunks[:MAX_CHUNKS] if capped else chunks
            left = sum(1 for ci in range(len(eff)) if ci not in done)
            if left == 0:
                continue
            # HTML-страница без единой реальной цены — LLM не зовём,
            # помечаем обработанной (экономия токенов на пустых каталогах).
            if path.suffix.lower() == ".html" and not PRICE_RE.search(
                    path.read_text(encoding="utf-8", errors="replace")):
                if not dry:
                    state[fkey] = list(range(len(eff)))
                    atomic_json_dump(state, STATE, indent=1)
                    print(f"\n{sup[:40]} · {path.name} — цен нет, пропуск без LLM")
                continue
            if dry:
                files_n += 1
                dry_chunks += left
                dry_capped += 1 if capped else 0
                cap = f"(потолок {MAX_CHUNKS})" if capped else ""
                print(f"[test] {sup[:38]:38} · {path.name[:44]:44} фрагментов "
                      f"{len(chunks):5} {cap:14} сделано {len(eff) - left:4}/{len(eff):4}"
                      f" | к обработке {left:4}", flush=True)
                continue
            files_n += 1
            if capped:
                print(f"\n{sup[:40]} · {path.name} — фрагментов {len(chunks)}, "
                      f"берём первые {MAX_CHUNKS} (потолок)", flush=True)
            else:
                print(f"\n{sup[:40]} · {path.name} — фрагментов {len(chunks)}",
                      flush=True)
            fails = 0
            for ci, (label, text) in enumerate(eff):
                if ci in done:
                    continue
                if args.max_seconds and time.time() - t_start > args.max_seconds:
                    stopped = True
                    break
                t0 = time.time()
                items, usage, status = X.ask_llm(key, folder, model, base,
                                                 label, text)
                if status == "billing":
                    atomic_json_dump(state, STATE, indent=1)
                    print("\nБИЛЛИНГ/ПРАВА LLM недоступны — стоп, "
                          "ничего не помечено. Код 42.", flush=True)
                    sys.exit(42)
                if status != "ok":
                    fails += 1
                    print(f"  {label}: сбой, фрагмент НЕ помечен", flush=True)
                    if fails >= 3:
                        stopped = True
                        print("3 сбоя подряд — стоп, продолжим позже", flush=True)
                        break
                    continue
                fails = 0
                tot["prompt"] += usage.get("prompt_tokens", 0)
                tot["completion"] += usage.get("completion_tokens", 0)
                good = 0
                for it in items:
                    if not isinstance(it, dict) or not X.PRICE_OK(it.get("price")):
                        continue
                    nm = " ".join(str(it.get("name") or "").split())
                    if len(nm) < 3:
                        continue
                    w.writerow({"ИНН": inn, "Поставщик": sup or inn,
                                "Файл": path.name, "Стр": label,
                                "rawName": nm[:120],
                                "Марка": str(it.get("mark") or ""),
                                "Размер": str(it.get("size") or ""),
                                "Цена": f"{float(it['price']):.2f}",
                                "Ед": str(it.get("unit") or ""),
                                "Цена2": f"{float(it['price2']):.2f}"
                                         if X.PRICE_OK(it.get("price2")) else "",
                                "Ед2": str(it.get("unit2") or ""),
                                "Модель": model})
                    good += 1
                fh.flush()
                rows_n += good
                done.add(ci)
                state[fkey] = sorted(done)
                atomic_json_dump(state, STATE, indent=1)
                print(f"  {label}: позиций {good}/{len(items)}, "
                      f"{time.time()-t0:.0f} с, "
                      f"токены {usage.get('prompt_tokens','?')}+{usage.get('completion_tokens','?')}",
                      flush=True)
            if stopped:
                break
        if stopped:
            break
    if fh is not None:
        fh.close()

    if dry:
        print(f"\n[test] MAX_CHUNKS = {MAX_CHUNKS}: файлов к обработке {files_n}, "
              f"фрагментов {dry_chunks} (из них на потолке: {dry_capped} файлов); "
              f"компаний без файлов {skipped}")
        return 0

    # накопительный учёт токенов — видно фактический расход за всё время
    if tot["prompt"] or tot["completion"]:
        state = json.load(open(STATE, encoding="utf-8")) if STATE.exists() else {}
        u = state.get("__usage__", {"prompt": 0, "completion": 0})
        u["prompt"] += tot["prompt"]
        u["completion"] += tot["completion"]
        state["__usage__"] = u
        atomic_json_dump(state, STATE, indent=1)

    print(f"\n{'ОСТАНОВ по таймеру (запусти ещё раз — продолжит)' if stopped else 'ГОТОВО'}")
    print(f"Файлов обработано: {files_n}, позиций добавлено: {rows_n}, "
          f"компаний без файлов: {skipped}")
    print(f"Токены: вход {tot['prompt']:,}, выход {tot['completion']:,}".replace(",", " "))


if __name__ == "__main__":
    main()
