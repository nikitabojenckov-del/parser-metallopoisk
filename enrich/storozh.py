#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож — проверка здоровья системы обогащения; отчёт в файл enrich/storozh.log.

Следит за контуром воронки (enrich/): свежесть логов потока, ошибки в них,
расход квоты DaData, доступность SearXNG, возраст/размер мастер-базы,
очередь городов и старые задачи Планировщика Windows.
Чужие файлы только читает: ничего в них не меняет, парсеры не запускает,
ничего не удаляет. Пишет только собственный отчёт enrich/storozh.log.

Запуск (из папки enrich):
  ..\\.venv\\Scripts\\python.exe -X utf8 storozh.py          # отчёт → enrich/storozh.log (append)
  ..\\.venv\\Scripts\\python.exe -X utf8 storozh.py --test   # отчёт только в консоль, файл не трогаем

Формат записи в enrich/storozh.log (UTF-8, новые дописываются в конец, старые
не затираются) — дата и время в начале каждой записи:
  [2026-12-18 16:45:12]
  <текст отчёта>
  <пустая строка>
Telegram не используется; enrich/telegram.json скрипту не нужен.

Плановый запуск — storozh_run.bat (Планировщик Windows, ежедневно в 9:00).
Коды возврата: 0 — отчёт сформирован (записан в файл или напечатан в --test);
1 — не удалось записать enrich/storozh.log.

Что и как проверяется (пороги — константы и флаги CLI ниже):
  1. Логи:    potok_logs/*.log|*.err — есть ли файлы моложе --days (14) дней.
  2. Ошибки:  свежие логи, regex ERROR|Exception|Traceback|Failed|timeout|
              Connection refused. Рутинный шум отфильтрован (битые прайсы
              PdfminerException, «недоступен X 503/403 … Error» в price_discovery,
              ретраи Playwright Page.goto: Timeout / net::ERR_…, «SSLError, повтор»);
              --strict-errors фильтр отключает.
  3. DaData:  state/dadata_<сегодня>.cnt против лимита из enrich/config.json
              (dadata_daily_limit, дефолт 9500); плюс поиск 429/Rate limit в логах.
  4. SearXNG: GET на --searx-url (localhost:8888), таймаут 3 с.
  5. Мастер:  baza/postavshiki_master.csv — возраст (макс. 30 дн.) и размер (мин. 1 МБ).
  6. Очередь: potok_cities.txt vs potok_cities_done.txt; пустая очередь +
              done не обновлялся дольше --done-stale-days (7).
  7. Планировщик: schtasks /query, имена с «сторож|storozh|kim», кроме --own-task
              (имя собственной задачи, чтобы не флажить себя).
"""
import argparse
import csv
import io
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
LOGDIR = HERE / "potok_logs"
STATE = HERE / "state"
BAZA = HERE / "baza"
CONFIG = HERE / "config.json"
LOGFILE = HERE / "storozh.log"
CITIES = HERE / "potok_cities.txt"
CITIES_DONE = HERE / "potok_cities_done.txt"
MASTER = BAZA / "postavshiki_master.csv"

ERROR_RE = re.compile(
    r"(error|exception|traceback|failed|timeout|connection\s+refused)",
    re.IGNORECASE,
)
# Рутинный шум, формально подпадающий под слова выше, но ошибкой не являющийся
# (проверено по реальным логам 2026-12-18; --strict-errors его НЕ отфильтровывает):
#  · битые PDF/xls в прайсах: «не читается buklet.pdf: PdfminerException …»;
#  · сайт поставщика не открылся при price_discovery: «недоступен X 503 Server Error: …»;
#  · ретраи краулера Playwright: «Page.goto: Timeout 35000ms exceeded», «net::ERR_…»;
#  · повтор запроса после сетевой ошибки: «! сеть: SSLError, повтор 1».
NOISE_RE = re.compile(
    r"не читается\s|PdfminerException|XLRDError|No CODEPAGE record"
    r"|\b[45]\d\d (?:Server|Client) Error:"
    r"|Page\.goto: Timeout|net::ERR_[A-Z_]+"
    r"|SSLError, повтор",
    re.IGNORECASE,
)
# Признаки исчерпания квоты DaData в логах. Голое «429» не годится: в логах это
# номера позиций/строк («[429]», «строк 429»). Ловим реальные фразы:
#  · ответ DaData: «429 Too Many Requests» / «Too Many Requests» / «rate limit»;
#  · стоп воронки: «[СТОП] Дневной лимит DaData исчерпан»;
#  · остывание 2ГИС/каталогов: «[429] лимит окна — остываю».
RATELIMIT_RE = re.compile(
    r"rate\s*limit|too\s+many\s+requests|дневной\s+лимит\s+dadata|лимит\s+dadata\s+исчерпан"
    r"|http[^\n]{0,16}\b429\b|\[429\]\s+лимит\s+окна",
    re.IGNORECASE,
)

DADATA_LIMIT_DEFAULT = 9500
MAX_ERR_FILES = 5         # сколько файлов с ошибками перечислять в отчёте
MAX_ERR_LINES = 3         # сколько номеров строк показывать на файл


# --------------------------------------------------------------------------- #
# Утилиты чтения (только чтение, ничего не пишем)
# --------------------------------------------------------------------------- #
def read_text(path):
    """Байты файла → текст: utf-8, иначе cp1251 с заменой (логи бывают в OEM)."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def load_json(path):
    """Файл json → объект или None (нет файла / битый)."""
    try:
        return json.loads(read_text(path))
    except ValueError:
        return None


def fmt_date(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def plural(n, one, few, many):
    """Число с согласованным словом: 1 город / 2 города / 5 городов."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} {few}"
    return f"{n} {many}"


def list_logs():
    """[(mtime, Path)] всех .log/.err в potok_logs (пустой список, если папки нет)."""
    out = []
    try:
        for p in LOGDIR.iterdir():
            if p.is_file() and p.suffix.lower() in (".log", ".err"):
                try:
                    out.append((p.stat().st_mtime, p))
                except OSError:
                    pass
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------- #
# Проверки: каждая возвращает (ok: bool, строка отчёта)
# --------------------------------------------------------------------------- #
def check_logs_fresh(days):
    """1. Свежесть логов: есть ли в potok_logs файлы моложе `days` дней."""
    files = list_logs()
    if not files:
        return False, f"Логи: в potok_logs/ нет ни одного .log/.err за {days} дн."
    newest = max(mt for mt, _ in files)
    cutoff = time.time() - days * 86400
    if newest >= cutoff:
        return True, f"Логи: свежие (последний: {fmt_date(newest)})"
    if days == 14:
        return False, f"Парсеры не запускались две недели (последний лог: {fmt_date(newest)})"
    return False, f"Парсеры не запускались {days} дн. (последний лог: {fmt_date(newest)})"


def _fmt_err_file(name, nums):
    shown = ", ".join(str(n) for n in nums[:MAX_ERR_LINES])
    if len(nums) > MAX_ERR_LINES:
        shown += "…"
    return f"{name} (строки {shown})"


def check_errors(days, strict=False):
    """2. Ошибки в свежих логах: список файлов и номеров строк."""
    cutoff = time.time() - days * 86400
    fresh = [(mt, p) for mt, p in list_logs() if mt >= cutoff]
    per_file = []
    total = 0
    for _mt, p in sorted(fresh, key=lambda x: x[1].name):
        text = read_text(p)
        if not text:
            continue
        lines = []
        for i, line in enumerate(text.splitlines(), 1):
            if not ERROR_RE.search(line):
                continue
            if not strict and NOISE_RE.search(line):
                continue
            lines.append(i)
        if lines:
            per_file.append((p.name, lines))
            total += len(lines)
    if not total:
        return True, "Ошибки: не найдены"

    per_file.sort(key=lambda x: -len(x[1]))
    shown = per_file[:MAX_ERR_FILES]
    more = len(per_file) - len(shown)
    if len(per_file) == 1:
        return False, f"Ошибки: найдено {total} в {_fmt_err_file(*shown[0])}"
    parts = "; ".join(_fmt_err_file(name, nums) for name, nums in shown)
    tail = f"; … и ещё {plural(more, 'файл', 'файла', 'файлов')}" if more else ""
    head = f"Ошибки: найдено {total} в {plural(len(per_file), 'файле', 'файлах', 'файлах')}: "
    return False, head + parts + tail


def check_dadata(warn_pct, days):
    """3. Квота DaData: сегодняшний счётчик против лимита + 429/Rate limit в логах."""
    limit = DADATA_LIMIT_DEFAULT
    cfg = load_json(CONFIG) or {}
    try:
        limit = int(cfg.get("dadata_daily_limit", limit))
    except (TypeError, ValueError, AttributeError):
        pass
    cnt_file = STATE / f"dadata_{date.today().isoformat()}.cnt"
    spent = 0
    try:
        spent = int(read_text(cnt_file).strip() or 0)
    except ValueError:
        spent = 0
    pct = (100.0 * spent / limit) if limit > 0 else 0.0

    # 429 / Rate limit в свежих логах
    cutoff = time.time() - days * 86400
    rl_files = 0
    rl_lines = 0
    for mt, p in list_logs():
        if mt < cutoff or p.suffix.lower() != ".log":
            continue
        text = read_text(p)
        n = sum(1 for line in text.splitlines() if RATELIMIT_RE.search(line))
        if n:
            rl_files += 1
            rl_lines += n

    if pct >= warn_pct:
        return False, (f"DaData: израсходовано {spent}/{limit} ({pct:.0f}%)"
                       f" — близко к лимиту")
    if rl_lines:
        return False, (f"DaData: израсходовано {spent}/{limit}, но в логах признак "
                       f"лимита (429/Rate limit) — {rl_lines} в {rl_files} "
                       f"{'файле' if rl_files == 1 else 'файлах'}")
    return True, f"DaData: израсходовано {spent}/{limit} запросов"


def check_searxng(url, timeout):
    """4. Доступность локального SearXNG (GET базового URL)."""
    try:
        r = requests.get(url, timeout=timeout)
    except requests.exceptions.Timeout:
        return False, "SearXNG: недоступен (таймаут)"
    except requests.exceptions.ConnectionError as e:
        reason = "Connection refused" if ("10061" in str(e) or "refused" in str(e).lower()) \
            else "нет соединения"
        return False, f"SearXNG: недоступен ({reason})"
    except requests.RequestException as e:
        return False, f"SearXNG: недоступен ({type(e).__name__})"
    if r.status_code >= 500:
        return False, f"SearXNG: недоступен (HTTP {r.status_code})"
    return True, "SearXNG: доступен"


def check_master(max_days, min_mb):
    """5. Мастер-база: когда обновлялась и не усохла ли."""
    try:
        st = MASTER.stat()
    except OSError:
        return False, "Мастер-база: файл не найден (baza/postavshiki_master.csv)"
    age_days = (time.time() - st.st_mtime) / 86400
    size_mb = st.st_size / (1024 * 1024)
    date_s = fmt_date(st.st_mtime)
    size_s = f"{size_mb:.2f} МБ"
    problems = []
    if age_days > max_days:
        problems.append(f"старая: обновлена {date_s} ({int(age_days)} дн. назад, порог {max_days})")
    if size_mb < min_mb:
        problems.append(f"слишком маленькая: {size_s} (порог {min_mb} МБ)")
    if problems:
        return False, "Мастер-база: " + "; ".join(problems)
    return True, f"Мастер-база: обновлена {date_s}, размер {size_s}"


def count_cities(path):
    """Непустые строки файла без комментариев (строки, начинающиеся с #)."""
    n = 0
    for line in read_text(path).lstrip("\ufeff").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            n += 1
    return n


def check_queue(stale_days):
    """6. Очередь городов: сколько ждёт и когда последний раз двигалась."""
    queue = count_cities(CITIES)
    done = count_cities(CITIES_DONE)
    try:
        done_mtime = CITIES_DONE.stat().st_mtime
        done_age = (time.time() - done_mtime) / 86400
    except OSError:
        done_mtime, done_age = None, None

    if queue > 0:
        return True, (f"Очередь: {plural(queue, 'город', 'города', 'городов')} "
                      f"в работе, {done} обработано")
    if done_age is None:
        return False, f"Очередь: пуста, файла potok_cities_done.txt нет (обработано {done})"
    if done_age > stale_days:
        return False, (f"Очередь: пуста, done не обновлялся с {fmt_date(done_mtime)} "
                       f"({int(done_age)} дн.), обработано {done}")
    return True, (f"Очередь: 0 городов в работе, {done} обработано "
                  f"(done от {fmt_date(done_mtime)})")


def check_scheduler(own_task):
    """7. Старые задачи Планировщика: «сторож|storozh|kim» (кроме собственной)."""
    try:
        out = subprocess.run(
            ["schtasks", "/query", "/fo", "csv", "/nh"],
            capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Планировщик: проверка недоступна ({type(e).__name__})"
    if out.returncode != 0:
        return False, f"Планировщик: schtasks вернул код {out.returncode}"

    text = out.stdout.decode("cp866", errors="replace")
    own = (own_task or "").strip().lower()
    names = []
    seen = set()
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        name = row[0].strip()
        if not name:
            continue
        base = name.rsplit("\\", 1)[-1]          # без папки Планировщика
        low = base.lower()
        if own and own in low:                   # собственная задача — не флажим
            continue
        if "сторож" in low or "storozh" in low or "kim" in low:
            if name not in seen:
                seen.add(name)
                names.append(name)

    if not names:
        return True, "Планировщик: старых задач не найдено"
    shown = ", ".join(f"«{n}»" for n in names[:5])
    tail = f" и ещё {len(names) - 5}" if len(names) > 5 else ""
    return False, f"Планировщик: найдена старая задача {shown}{tail} (возможно, конфликтует)"


# --------------------------------------------------------------------------- #
# Отчёт и отправка
# --------------------------------------------------------------------------- #
def build_report(args):
    """Прогнать все проверки и собрать текст сообщения. → (текст, всё_ок)."""
    checks = [
        check_logs_fresh(args.days),
        check_errors(args.days, strict=args.strict_errors),
        check_dadata(args.dadata_warn_pct, args.days),
        check_searxng(args.searx_url, args.searx_timeout),
        check_master(args.master_max_days, args.master_min_mb),
        check_queue(args.done_stale_days),
    ]
    if not args.no_scheduler:
        checks.append(check_scheduler(args.own_task))

    ok_all = all(ok for ok, _ in checks)
    header = "🔍 Сторож — проверка системы" if ok_all else "⚠️ Сторож — найдены проблемы"
    lines = [header, ""]
    for ok, text in checks:
        lines.append(("✅ " if ok else "❌ ") + text)
    lines.append("")
    lines.append("Всё ОК!" if ok_all else "Требуется вмешательство!")
    msg = "\n".join(lines)
    return msg, ok_all


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Сторож: проверка здоровья системы обогащения, отчёт в enrich/storozh.log")
    ap.add_argument("--test", action="store_true",
                    help="напечатать отчёт только в консоль (файл не трогать)")
    ap.add_argument("--days", type=int, default=14,
                    help="окно свежести логов и поиска ошибок, дней (14)")
    ap.add_argument("--searx-url", default="http://localhost:8888",
                    help="базовый URL SearXNG (http://localhost:8888)")
    ap.add_argument("--searx-timeout", type=float, default=3.0,
                    help="таймаут проверки SearXNG, сек (3)")
    ap.add_argument("--master-max-days", type=int, default=30,
                    help="мастер-база старше N дней = проблема (30)")
    ap.add_argument("--master-min-mb", type=float, default=1.0,
                    help="мастер-база меньше N МБ = проблема (1)")
    ap.add_argument("--dadata-warn-pct", type=float, default=90.0,
                    help="порог расхода DaData, процентов лимита (90)")
    ap.add_argument("--done-stale-days", type=int, default=7,
                    help="пустая очередь + done старше N дней = проблема (7)")
    ap.add_argument("--own-task", default="Storozh Daily",
                    help="имя собственной задачи Планировщика — её не флажим")
    ap.add_argument("--strict-errors", action="store_true",
                    help="не отфильтровывать рутинный шум (битые прайсы PdfminerException)")
    ap.add_argument("--no-scheduler", action="store_true",
                    help="пропустить проверку Планировщика")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    msg, ok_all = build_report(args)

    if args.test:
        print(msg)
        return 0

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"[{stamp}]\n{msg}\n\n"
    try:
        with open(LOGFILE, "a", encoding="utf-8") as fh:
            fh.write(entry)
    except OSError as e:
        print(f"[ошибка] не удалось записать {LOGFILE}: {e}", file=sys.stderr)
        return 1
    status = "всё ок" if ok_all else "есть проблемы"
    print(f"[ok] отчёт дописан в {LOGFILE} ({stamp}), статус: {status}")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — старые/нестандартные потоки не критичны
        pass
    sys.exit(main())
