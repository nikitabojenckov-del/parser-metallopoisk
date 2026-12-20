#!/usr/bin/env python3
"""
Драйвер потока: одна точка входа для плановой задачи.

Каждый тик (запуск планировщиком):
1. Если рабочий процесс ещё жив — докладывает прогресс (хвост лога).
2. Если свободен — берёт следующую созревшую задачу и запускает её
   отсоединённым процессом с логом (драйвер завершается за секунды).

Задачи и их периодичность — в JOBS ниже, очередь городов воронки —
в potok_cities.txt (формат «Город;Область», по строке на город).
Состояние — potok_state.json, логи — potok_logs/<job>_<дата>.log.

Ручной запуск (из папки enrich):
  py -3 potok_driver.py          # один тик
"""
import json, re, subprocess, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from stateio import atomic_json_dump

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"
STATE = HERE / "potok_state.json"
CITIES_Q = HERE / "potok_cities.txt"
CITIES_DONE = HERE / "potok_cities_done.txt"
LOGDIR = HERE / "potok_logs"

# периодичность в днях (когда задача «созревает» после прошлого финиша)
# track: внутри трека одновременно идёт не больше одной задачи,
# треки между собой работают параллельно.
JOBS = {
    "voronka": {
        "cmd": None,            # собирается из очереди городов
        "every_days": 0,        # цепочка: старт по остатку квоты DaData (см. ниже)
        "track": "city",
        "desc": "конвейер города (воронка → resklad → прайсы → пересборка)",
    },
    "prices": {
        "cmd": [str(PY), "-X", "utf8", "update_prices.py"],
        "every_days": 7,
        "track": "prices",
        "desc": "обновление цен сетей (Металлоторг, А-групп, СПК) + пересборка",
    },
    # «dogon» (порционная доразведка Москвы) снят 2026-12-03: Москва добрана
    # сплошным прогоном --all, новые города разведывает city_pipeline сам.
    "llm": {
        "cmd": [str(PY), "-X", "utf8", "llm_batch.py",
                "--max-seconds", "0"],   # без лимита: жуём, пока очередь не кончится
        "every_days": 0,        # всегда созрел: свой трек, крутится непрерывно
        "track": "llm",
        "desc": "LLM-извлечение позиций из скачанных прайсов (непрерывно)",
    },
}

DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def load_state():
    if STATE.exists():
        return json.load(open(STATE, encoding="utf-8"))
    return {"current": None, "history": []}


def save_state(st):
    atomic_json_dump(st, STATE, indent=1)


def pid_alive(pid):
    # tasklist отвечает в OEM-кодировке (cp866) — без неё utf-8 падает,
    # а падение НЕ должно трактоваться как «процесс умер»: при любой
    # ошибке считаем процесс живым (безопаснее, чем двойной запуск)
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, timeout=20).stdout.decode("cp866", "replace")
        if str(pid) not in out:
            return False
        # Windows переиспользует PID: если на месте нашего процесса уже
        # чужой образ (node и т.п.) — наш процесс умер. Все задачи
        # драйвера — python.exe (PY из .venv).
        return "python" in out.lower()
    except Exception:
        return True


def tail(path, n=6):
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        return [l for l in lines if l.strip()][-n:]
    except Exception:
        return []


def next_city():
    if not CITIES_Q.exists():
        return None
    lines = [l.strip() for l in open(CITIES_Q, encoding="utf-8")
             if l.strip() and not l.startswith("#")]
    if not lines:
        return None
    city, _, region = lines[0].partition(";")
    return city.strip(), region.strip()


def pop_city():
    lines = [l for l in open(CITIES_Q, encoding="utf-8")
             if l.strip() and not l.startswith("#")]
    rest = [l for l in open(CITIES_Q, encoding="utf-8")
            if not l.strip() or l.startswith("#")]
    with open(CITIES_Q, "w", encoding="utf-8") as fh:
        fh.writelines(rest + lines[1:])
    with open(CITIES_DONE, "a", encoding="utf-8") as fh:
        fh.write(lines[0])


# --- цепочка городов по квоте DaData -------------------------------------

# стартуем город, только если запросов DaData осталось на него с запасом;
# типичный город ест 2–4 тыс., Москва-гигант — ~8 тыс.
CITY_DADATA_RESERVE = 3000

MAX_FATAL_RETRIES = 2   # сколько раз возвращаем город после фатала воронки


def dadata_room():
    """Сколько запросов DaData осталось сегодня (лимит минус счётчик)."""
    try:
        import enrich_dadata as DD
        return DD.CFG.get("dadata_daily_limit", 9500) - DD.spent_today()
    except Exception:
        return 0


def gis_ok():
    """Суммарный лимит 2ГИС-ключа ещё не выбран? При исчерпании воронка
    стоит на паузе (города не жгутся впустую), пока Никита не положит
    новый ключ в config.json и не сбросит state/gis_total.cnt."""
    try:
        import enrich_2gis as G
        return G.total_spent() < G.CFG.get("gis_total_limit", 950)
    except Exception:
        return True


def pipeline_log_tail(proc, n=6000):
    """Хвост pipeline-лога города этого прогона. Вывод шага voronka идёт
    туда (в job-лог попадает только «ФАТАЛЬНО»), поэтому причины стопов
    — «лимит DaData исчерпан», «лимит 2ГИС-ключа исчерпан» — ищем там."""
    city = proc.get("note", "").split(" ")[0].strip().lower()
    if not city:
        return ""
    logs = sorted(LOGDIR.glob(f"pipeline_{city}_*.log"),
                  key=lambda p: p.stat().st_mtime)
    if not logs:
        return ""
    try:
        return open(logs[-1], encoding="utf-8", errors="replace").read()[-n:]
    except OSError:
        return ""


def requeue_if_dadata_stop(job, proc, st):
    """Возвращаем город первым в очередь, если конвейер оборвался:
    — воронка уперлась в дневной лимит DaData: завтра продолжит по кэшам;
    — воронка уперлась в суммарный лимит 2ГИС-ключа: ждёт нового ключа
      (старт воронки дополнительно блокирует gis_ok() в tick);
    — фатальный сбой воронки (обрыв связи, падение): повтор с места останова,
      не больше MAX_FATAL_RETRIES повторов, чтобы багованный город не крутился
      вечно. Город уже снят с очереди (pop_city при старте) — вернуть его же."""
    if job != "voronka":
        return
    try:
        logtext = open(proc["log"], encoding="utf-8", errors="replace").read()
    except OSError:
        return
    dadata_stop = "Дневной лимит DaData исчерпан" in logtext
    gis_stop = "лимит 2ГИС-ключа исчерпан" in logtext
    if not (dadata_stop or gis_stop):
        extra = pipeline_log_tail(proc)
        dadata_stop = "Дневной лимит DaData исчерпан" in extra
        gis_stop = "лимит 2ГИС-ключа исчерпан" in extra
    fatal = "ФАТАЛЬНО: voronka" in logtext
    if not (dadata_stop or gis_stop or fatal):
        return
    if not CITIES_DONE.exists():
        return
    done = [l for l in open(CITIES_DONE, encoding="utf-8") if l.strip()]
    if not done:
        return
    last = done[-1]
    city = last.split(";")[0].strip()
    if city not in proc.get("note", ""):
        return
    if fatal and not (dadata_stop or gis_stop):
        tries = st.setdefault("city_retries", {})
        tries[city] = tries.get(city, 0) + 1
        if tries[city] > MAX_FATAL_RETRIES:
            print(f"!! {city}: воронка упала {tries[city]} раза — "
                  f"в очередь НЕ возвращаю, нужна ручная разборка")
            return
    with open(CITIES_DONE, "w", encoding="utf-8") as fh:
        fh.writelines(done[:-1])
    q = open(CITIES_Q, encoding="utf-8").read() if CITIES_Q.exists() else ""
    with open(CITIES_Q, "w", encoding="utf-8") as fh:
        fh.write(last if last.endswith("\n") else last + "\n")
        fh.write(q)


def llm_busy():
    """llm_batch уже идёт (вручную/из конвейера) — state-файл один.
    Проверка по lock-файлу: WMI-запросы на этой машине зависают на 90+ с."""
    lock = HERE / "baza" / "llm_batch.lock"
    if not lock.exists():
        return False
    try:
        return pid_alive(int(lock.read_text().strip()))
    except Exception:
        return False


def last_finish(st, job):
    dates = [h["finished"] for h in st["history"]
             if h.get("job") == job and h.get("finished")]
    return max(dates) if dates else None


def due(st, job, cfg):
    if job == "voronka" and not next_city():
        return False
    lf = last_finish(st, job)
    if not lf:
        return True
    return datetime.fromisoformat(lf) < datetime.now() - timedelta(
        days=cfg["every_days"])


def start_job(job, cmd, note=""):
    LOGDIR.mkdir(exist_ok=True)
    log = LOGDIR / f"{job}_{datetime.now():%Y%m%d_%H%M}.log"
    fh = open(log, "w", encoding="utf-8")
    p = subprocess.Popen(cmd, cwd=HERE, stdout=fh,
                         stderr=subprocess.STDOUT,
                         creationflags=DETACHED)
    return {"job": job, "pid": p.pid, "log": str(log), "note": note,
            "started": datetime.now().isoformat(timespec="seconds")}


def health(proc):
    """Тревоги по живому процессу: лог не растёт, Traceback в хвосте.
    Конвейер города (voronka) пишет в лог только между шагами, а шаг
    воронки идёт до ~90 мин — для него порог тишины выше."""
    alarms = []
    try:
        p = Path(proc["log"])
        age = time.time() - p.stat().st_mtime
        limit = 130 * 60 if proc.get("job") == "voronka" else 45 * 60
        if age > limit:
            # конвейеры, запущенные до стриминга шагов (54cf5bf), пишут
            # pipeline-лог только в конце шага — лог молчит часами при
            # живой работе. Воронка на каждом шаге пишет рабочие кэши,
            # а price_discovery — скачанные файлы в baza/prices/<ИНН>/:
            # свежий кэш или свежая закачка = процесс работает, тревоги нет.
            hot = [HERE / "cache" / "gis_cache.jsonl",
                   HERE / "cache" / "dadata_cache.jsonl",
                   HERE / "cache" / "site_cache.jsonl",
                   HERE / "baza" / "site_verify_cache.jsonl"]

            def fresh_downloads():
                root = HERE / "baza" / "prices"
                if not root.exists():
                    return False
                for p in root.rglob("*"):
                    if p.is_file():
                        try:
                            if time.time() - p.stat().st_mtime < limit:
                                return True
                        except OSError:
                            pass
                return False

            working = proc.get("job") == "voronka" and (
                any(f.exists() and time.time() - f.stat().st_mtime < limit
                    for f in hot) or fresh_downloads())
            if not working:
                alarms.append(f"лог не обновлялся {int(age // 60)} мин")
        tail50 = tail(p, 50)
        tb = [l for l in tail50 if "Traceback" in l or "ФАТАЛЬНО" in l]
        if tb:
            alarms.append(tb[-1].strip()[:150])
    except Exception:
        pass
    return alarms


def tick():
    st = load_state()
    cur = st.get("current")
    # миграция старого формата: одиночный job → словарь по трекам
    if cur and "job" in cur:
        cur = {cur["job"]: cur}
    if not isinstance(cur, dict):
        cur = {}
    st["current"] = cur

    # 1. закрываем завершившиеся процессы
    finished = []
    for job, proc in list(cur.items()):
        if pid_alive(proc.get("pid", -1)):
            continue
        proc["finished"] = datetime.now().isoformat(timespec="seconds")
        proc["log_tail"] = tail(proc["log"])
        requeue_if_dadata_stop(job, proc, st)
        st["history"].append(proc)
        del cur[job]
        finished.append(f"{job} ({proc.get('note', '')}) завершён")
    st["history"] = st["history"][-50:]

    # 2. живые процессы — просто докладываем (и идём искать работу
    #    для свободных треков)
    busy_tracks = {JOBS[j]["track"] for j in cur if j in JOBS}
    # задачи, снятые из JOBS, но ещё бегущие (запущены вручную/до снятия),
    # держат свой исторический трек занятым
    busy_tracks |= {"prices" for j in cur if j in ("dogon", "mc_all")}
    started = []

    # 3. ищем созревшие задачи по свободным трекам
    for job, cfg in JOBS.items():
        if cfg["track"] in busy_tracks:
            continue
        if not due(st, job, cfg):
            continue
        if job == "llm":
            if (HERE / "baza" / "llm_disabled.flag").exists():
                continue        # аварийный стоп LLM (баланс) — трек на паузе
            if llm_busy():
                continue        # llm_batch занят — придём на следующем тике
        if job == "voronka":
            if dadata_room() < CITY_DADATA_RESERVE:
                continue        # квота DaData на сегодня выбрана — завтра продолжим
            if not gis_ok():
                # лимит 2ГИС-ключа исчерпан: воронка встанет на первом же
                # запросе — ждём нового ключа, город из очереди не берём.
                # Печатаем ОДИН раз на всю паузу (2026-12-05, Никита): иначе
                # сторож видел «!!» в каждом тике и доносил одно и то же
                # каждые 40 минут. Флаг снимается сам, когда ключ обновят.
                if not st.get("gis_pause_noted"):
                    print("!! voronka на паузе: лимит 2ГИС-ключа исчерпан — "
                          "нужен новый ключ в config.json "
                          "(и сброс state/gis_total.cnt)")
                    st["gis_pause_noted"] = True
                continue
            st.pop("gis_pause_noted", None)     # ключ обновили — снять флаг
        if job == "voronka":
            nxt = next_city()
            if not nxt:
                continue
            city, region = nxt
            cmd = [str(PY), "-X", "utf8", "city_pipeline.py",
                   "--city", city, "--region", region]
            note = f"{city} ({region})"
            pop_city()
        else:
            cmd, note = cfg["cmd"], cfg["desc"]
        cur[job] = start_job(job, cmd, note)
        busy_tracks.add(cfg["track"])
        started.append(f"{job} ({note})")

    save_state(st)
    running = [f"{j} ({p.get('note', '')})" for j, p in cur.items()
               if j not in [s.split(" ")[0] for s in started]]
    if started:
        return {"status": "started", "job": started[0].split(" ")[0],
                "note": "; ".join(started), "after": "; ".join(finished),
                "also_running": running,
                "log": cur[started[0].split(" ")[0]]["log"]}
    if running:
        first = next(iter(cur))
        proc = cur[first]
        return {"status": "running", "job": first, "note": proc.get("note"),
                "started": proc["started"], "after": "; ".join(finished),
                "also_running": running[1:], "log_tail": tail(proc["log"])}
    return {"status": "idle", "after": "; ".join(finished),
            "next_city": next_city(),
            "prices_last": last_finish(st, "prices"),
            "voronka_last": last_finish(st, "voronka")}


def run(ctx=None):
    """Точка входа для плановой задачи (Automation, runtime python)."""
    r = tick()
    tail_txt = "\n".join(r.get("log_tail", [])[-4:])
    st = load_state()
    queue = []
    if CITIES_Q.exists():
        queue = [l.strip().split(";")[0] for l in open(CITIES_Q, encoding="utf-8")
                 if l.strip() and not l.startswith("#")][:4]
    cities_done = 0
    if CITIES_DONE.exists():
        cities_done = sum(1 for l in open(CITIES_DONE, encoding="utf-8")
                          if l.strip() and not l.startswith("#"))
    # сторож: тревоги по живым процессам (лог завис / Traceback в хвосте)
    alarms = {}
    cur = st.get("current") or {}
    if isinstance(cur, dict):
        for j, p in cur.items():
            if isinstance(p, dict) and p.get("log"):
                a = health(p)
                if a:
                    alarms[j] = a
    running = [{"job": j, "note": p.get("note", ""),
                "started": p.get("started", "")}
               for j, p in cur.items() if isinstance(p, dict)] \
        if isinstance(cur, dict) else []

    # статус последнего городского конвейера (ошибки/факты) — для виджета
    pipeline = None
    logs = sorted(LOGDIR.glob("pipeline_*.status.json"),
                  key=lambda p: p.stat().st_mtime)
    if logs:
        try:
            pl = json.load(open(logs[-1], encoding="utf-8"))
            pipeline = {
                "city": pl.get("city", ""),
                "ok": pl.get("ok", False),
                "errors": pl.get("errors", [])[:3],
                "finished": pl.get("finished", ""),
                "facts": {k: v for k, v in
                          (pl.get("facts") or {}).items()
                          if k in ("воронка", "мастер", "витрина", "llm",
                                   "добор")},
            }
        except Exception:
            pass

    # база: живой счёт мастера + последние числа витрины (держим в state)
    base = dict(st.get("base_last") or {})
    try:
        import csv as _csv
        _csv.field_size_limit(sys.maxsize)
        with open(HERE / "baza" / "postavshiki_master.csv",
                  encoding="utf-8-sig") as f:
            base["мастер"] = sum(1 for _ in _csv.DictReader(f, delimiter=";"))
    except Exception:
        pass
    if pipeline:
        m = re.search(r"позиций: (\d+).*?ключей: (\d+) \| поставщиков: (\d+)",
                      (pipeline.get("facts") or {}).get("витрина", ""))
        if m:
            base.update({"позиций": int(m.group(1)), "ключей": int(m.group(2)),
                         "поставщиков": int(m.group(3))})
    if base != st.get("base_last"):
        st["base_last"] = base
        save_state(st)

    summary = {
        "status": r["status"],
        "job": r.get("job", ""),
        "note": r.get("note", ""),
        "detail": tail_txt,
        "ts": datetime.now().isoformat(timespec="seconds"),
        "queue": queue,
        "cities_done": cities_done,
        "running": running,
        "alarms": alarms,
        "base": base,
        "also_running": r.get("also_running", []),
        "prices_last": last_finish(st, "prices"),
        "voronka_last": last_finish(st, "voronka"),
    }
    if pipeline:
        summary["pipeline"] = pipeline
    return {"artifact": summary}


if __name__ == "__main__":
    r = tick()
    print(json.dumps(r, ensure_ascii=False, indent=1))
