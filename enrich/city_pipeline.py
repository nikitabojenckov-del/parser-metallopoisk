#!/usr/bin/env python3
"""
Городской конвейер — все шаги после выбора города из очереди, одним процессом.

Шаги (каждый логируется, код возврата и Traceback ловятся, статус пишется
в potok_logs/pipeline_<город>.status.json, отчёт — в potok_report.md):
  1. voronka            — воронка города (пропускается с --skip-voronka)
  2. resklad            — дожим складских маркеров с --write + ресинк мастера
  3. price_discovery    — разведка прайсов сайтов города (--all --append)
  4. llm_batch          — LLM-извлечение позиций (бюджет --llm-budget сек)
  5. rebuild            — build_prices_export + export_pricebase_web
  6. commit             — коммит данных после resklad и после rebuild
                          (отдельными коммитами — чтобы откатывать точечно)

Фатален только шаг 1: без воронки обрабатывать нечего. Остальные шаги при
ошибке помечаются в статусе/отчёте, конвейер идёт дальше.

Запуск (из папки enrich):
  py -3 city_pipeline.py --city Новосибирск --region "Новосибирская область"
  py -3 city_pipeline.py --city Новосибирск --skip-voronka --llm-budget 1800
"""
import argparse, csv, io, json, re, subprocess, sys, threading, time
from datetime import datetime
from pathlib import Path
from stateio import atomic_json_dump

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
LOGDIR = HERE / "potok_logs"
REPORT = HERE / "potok_report.md"

# отслеживаемые git'ом данные, которые коммитим после шагов
TRACKED = [
    "enrich/baza/postavshiki_master.csv",
    "enrich/baza/directors_black.csv",
    "enrich/baza/nomenklatura_master.csv",
    "enrich/baza/prices_export.csv",
    "enrich/baza/prices_quarantine.csv",
    "enrich/labels",
    "price-base/data.json",
]


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def git_commit(msg):
    add = subprocess.run(["git", "add", *TRACKED], cwd=ROOT,
                         capture_output=True, text=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if not diff.returncode:
        return "нет изменений"
    cm = subprocess.run(["git", "commit", "-m", msg], cwd=ROOT,
                        capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    out = (cm.stdout or cm.stderr or "").strip().splitlines()
    return out[-1] if out else "?"


class Step:
    def __init__(self, name, cmd, timeout_min, fatal=False):
        self.name, self.cmd, self.timeout_min, self.fatal = \
            name, cmd, timeout_min, fatal
        self.rc = None
        self.out = ""
        self.error = ""
        self.facts = {}

    def run(self, logfh):
        log(f"--- шаг {self.name} ---")
        logfh.write(f"\n=== {self.name} ===\n")
        # -u у дочернего python, чтобы вывод не задерживался в буфере:
        # сторож потока смотрит на свежесть лога
        cmd = self.cmd
        if len(cmd) > 2 and cmd[1] == "-X" and cmd[2] == "utf8":
            cmd = cmd[:3] + ["-u"] + cmd[3:]
        # стримим stdout/stderr шага в лог построчно (а не после завершения),
        # параллельно копим в буфер для разбора фактов и Traceback
        p = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", bufsize=1)
        buf = []

        def _pump():
            for line in p.stdout:
                buf.append(line)
                logfh.write(line)
                logfh.flush()

        t = threading.Thread(target=_pump, daemon=True)
        t.start()
        try:
            p.wait(timeout=self.timeout_min * 60)
            self.rc = p.returncode
        except subprocess.TimeoutExpired:
            p.kill()
            self.rc = -1
            buf.append(f"ТАЙМАУТ {self.timeout_min} мин\n")
        t.join(timeout=10)
        self.out = "".join(buf)
        if self.rc:
            self.error = f"код {self.rc}"
            if "Traceback" in self.out:
                tb = self.out.rfind("Traceback")
                self.error += ": " + self.out[tb:].splitlines()[-1][:120]
        return self.rc == 0


def grab(out, *patterns):
    """Достаёт первое совпадение из вывода шага для отчёта."""
    for pat in patterns:
        m = re.search(pat, out)
        if m:
            return m.group(0).strip()
    return ""


def llm_running():
    """llm_batch уже идёт (вручную или из другого конвейера)?
    Общий state-файл не терпит двух писателей — тогда шаг пропускаем.
    Проверка по lock-файлу: WMI-запросы на этой машине зависают на 90+ с."""
    lock = HERE / "baza" / "llm_batch.lock"
    if not lock.exists():
        return False
    try:
        pid = int(lock.read_text().strip())
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, timeout=20).stdout.decode("cp866", "replace")
        return str(pid) in out
    except Exception:
        return False


def sync_master(city):
    """Ресинк мастер-базы после resklad --write (resklad правит только CSV)."""
    sys.path.insert(0, str(HERE))
    import voronka as v
    f = HERE / f"voronka_{city.lower()}.csv"
    rows = list(csv.DictReader(io.open(f, encoding="utf-8-sig"), delimiter=";"))
    cols = list(rows[0].keys()) if rows else []
    master = v.load_master()
    v.master_save(master, rows, cols, city)
    m2 = v.load_master()
    return len(m2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--region", default="")
    ap.add_argument("--skip-voronka", action="store_true")
    ap.add_argument("--llm-budget", type=int, default=3600,
                    help="секунд на llm_batch (резюмируемо)")
    args = ap.parse_args()
    city = args.city
    LOGDIR.mkdir(exist_ok=True)
    logf = LOGDIR / f"pipeline_{city.lower()}_{datetime.now():%Y%m%d_%H%M}.log"
    status_f = LOGDIR / f"pipeline_{city.lower()}.status.json"

    py = str(PY)
    steps = []
    if not args.skip_voronka:
        steps.append(Step("voronka",
                          [py, "-X", "utf8", "voronka.py",
                           "--city", city, "--region", args.region],
                          timeout_min=60 * 20, fatal=True))
    steps += [
        Step("resklad", [py, "-X", "utf8", "resklad.py", city.lower(),
                         "--write"], timeout_min=180),
        # Москва: 500+ сайтов × вежливый темп — в 180 мин не умещается,
        # а манифест пишется в конце → убитый по таймауту прогон теряется весь
        Step("price_discovery", [py, "-X", "utf8", "price_discovery.py",
                                 "--city", city, "--all", "--append"],
             timeout_min=60 * 8),
    ]
    if llm_running():
        log("llm_batch уже идёт где-то — шаг LLM пропускаю "
            "(общий state-файл, двух писателей нельзя)")
    else:
        steps.append(
            Step("llm_batch", [py, "-X", "utf8", "llm_batch.py",
                               "--max-seconds", str(args.llm_budget)],
                 timeout_min=args.llm_budget // 60 + 30))
    steps += [
        Step("build_prices_export", [py, "-X", "utf8",
                                     "build_prices_export.py"], timeout_min=30),
        Step("export_pricebase_web", [py, "-X", "utf8",
                                      "export_pricebase_web.py"], timeout_min=30),
    ]

    log(f"=== конвейер {city} ({args.region}) старт ===")
    status = {"city": city, "region": args.region,
              "started": datetime.now().isoformat(timespec="seconds"),
              "steps": [], "errors": [], "ok": True}
    facts = {}

    with open(logf, "w", encoding="utf-8") as logfh:
        for st in steps:
            t0 = time.time()
            ok = st.run(logfh)
            if st.name == "voronka" and not ok and "2ГИС не знает город" in st.out:
                log("2ГИС не знает город (протух ключ?) — "
                    "повтор воронки в режиме --no-gis (только реестр)")
                logfh.write("\n=== voronka retry --no-gis ===\n")
                st.cmd = st.cmd + ["--no-gis"]
                st.error = ""
                ok = st.run(logfh)
                if ok:
                    facts["2гис"] = ("⚠️ воронка прошла без 2ГИС "
                                     "(ключ протух? перевыпустить на dev.2gis.ru)")
            rec = {"name": st.name, "ok": ok, "sec": int(time.time() - t0)}
            if st.error:
                rec["error"] = st.error
                status["errors"].append(f"{st.name}: {st.error}")
            status["steps"].append(rec)

            # факты для отчёта из вывода шагов
            if st.name == "voronka":
                facts["воронка"] = grab(st.out, r"Готово: .*",
                                        r"Мастер-база: \d+ строк.*")
                facts["мастер"] = grab(st.out, r"Мастер-база: \d+ строк.*")
                facts["добор"] = grab(st.out, r"добрано сайтов: .*",
                                      r"⚠️ добор оборван.*",
                                      r"⚠️ SearXNG жив, но.*",
                                      r"Добор пропущен.*")
                if "Добор пропущен: SearXNG не отвечает" in st.out:
                    status["errors"].append("добор: SearXNG не отвечает")
            if st.name == "resklad":
                facts["resklad"] = grab(st.out, r"флипов: \d+.*",
                                        r"применено.*", r"dry-run.*")
                if ok:
                    try:
                        facts["мастер"] = f"Мастер-база: {sync_master(city)} строк (после resklad)"
                        log(facts["мастер"])
                    except Exception as e:
                        status["errors"].append(f"sync_master: {e}")
                cm = git_commit(f"воронка+resklad: {city} — "
                                f"{facts.get('мастер', 'синк мастера')}")
                log("коммит: " + cm)
                facts["коммит1"] = cm
            if st.name == "price_discovery":
                facts["разведка"] = grab(st.out,
                                         r"Поставщиков к разведке: \d+")
            if st.name == "llm_batch":
                facts["llm"] = grab(st.out,
                                    r"позиций добавлено: \d+",
                                    r"ГОТОВО|ОСТАНОВ.*")
            if st.name == "export_pricebase_web":
                facts["витрина"] = grab(st.out, r"позиций: \d+.*поставщиков: \d+")

            if st.fatal and not ok:
                status["ok"] = False
                log(f"ФАТАЛЬНО: {st.name} — конвейер стоп")
                break

    cm = git_commit(f"prices+витрина: {city} — "
                    f"{facts.get('витрина', 'пересборка')}")
    log("коммит: " + cm)
    facts["коммит2"] = cm

    status["finished"] = datetime.now().isoformat(timespec="seconds")
    status["facts"] = facts
    status["log"] = str(logf)
    if status["errors"]:
        status["ok"] = False
    atomic_json_dump(status, status_f, indent=1)

    # отчёт-аппендикс
    with open(REPORT, "a", encoding="utf-8") as fh:
        fh.write(f"\n## {datetime.now():%Y-%m-%d %H:%M} — {city}\n\n")
        for s in status["steps"]:
            mark = "✅" if s["ok"] else "❌"
            fh.write(f"- {mark} {s['name']} ({s['sec']} с)"
                     + (f" — {s.get('error')}" if s.get("error") else "")
                     + "\n")
        for k, v in facts.items():
            fh.write(f"- {k}: {v}\n")
        fh.write(f"- лог: `{logf.name}`\n")

    log(f"=== конвейер {city} финиш: "
        f"{'ок' if not status['errors'] else 'с ошибками: ' + '; '.join(status['errors'])} ===")
    return 0 if not status["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
