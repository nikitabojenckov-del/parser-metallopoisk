# -*- coding: utf-8 -*-
"""Проверка принадлежности сайта компании — три уровня по нарастанию цены.

1. ИНН: ищем ИНН юрлица в тексте главной и страниц реквизитов/контактов.
   Совпал — абсолютное подтверждение, бесплатно.
2. Телефон: совпадение телефона из карточки (2ГИС/каталог/seeds) с телефоном
   на сайте. Тоже бесплатно.
3. LLM-вердикт: только для добор'нных сайтов с conf «средняя — сверить»
   и ниже, если уровни 1–2 не сработали. Модель получает карточку компании
   и текст главной, отвечает да/нет + одной фразой обоснования.

Результат — колонка «Сайт: проверка»: «ИНН», «телефон», «llm: да/нет (…)',
«нет данных». Кэш по домену в baza/site_verify_cache.jsonl — повторы бесплатны.

Использование:
  - как этап воронки: из voronka.py вызывается stage(rows) после stage_sites;
  - самостоятельно: py -3 verify_sites.py baza/voronka_москва.csv
"""
import csv, io, json, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

import requests as _rq
_rq.packages.urllib3.disable_warnings()  # для фолбэка verify=False

HERE = Path(__file__).parent
BAZA = HERE / "baza"
CACHE = BAZA / "site_verify_cache.jsonl"
CONFIG = HERE / "config.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# страницы, где обычно живут реквизиты
REQ_HREF = re.compile(
    r'href="([^"]*(?:rekvizit|реквизит|contact|kontakt|контакт|o-kompanii|'
    r'about|о-nas|о-comp)[^"]*)"', re.I)
PHONE_RE = re.compile(
    r"(?:\+7|8)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}")


def _fetch(url, timeout=15, _retried=False):
    """requests (certifi) → фолбэк без проверки цепочки (напр. mc.ru).
    Антибот-заглушка (document.cookie + reload) — повторяем с кукой."""
    headers = {"User-Agent": UA}
    try:
        r = _rq.get(url, headers=headers, timeout=timeout)
    except _rq.exceptions.SSLError:
        r = _rq.get(url, headers=headers, timeout=timeout,
                    verify=False)
    r.raise_for_status()
    raw = r.content[:900_000]
    enc = r.encoding or "utf-8"
    text = None
    for e in (enc, "utf-8", "cp1251"):
        try:
            text = raw.decode(e, errors="ignore")
            break
        except Exception:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="ignore")
    if not _retried and len(text) < 3000 and "document.cookie" in text:
        m = re.search(r'document\.cookie="([^=";]+)=([^";]+)', text)
        if m:
            try:
                r2 = _rq.get(url, headers={**headers,
                                           "Cookie": f"{m.group(1)}={m.group(2)}"},
                             timeout=timeout)
                if r2.status_code == 200 and len(r2.content) > len(raw):
                    raw2 = r2.content[:900_000]
                    enc2 = r2.encoding or "utf-8"
                    for e in (enc2, "utf-8", "cp1251"):
                        try:
                            return raw2.decode(e, errors="ignore")
                        except Exception:
                            continue
            except Exception:
                pass
    return text


def _text_of(html):
    html = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html,
                  flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def fetch_site_text(domain, max_pages=4):
    """Главная + страницы реквизитов/контактов → (текст, сырой html-пул)."""
    base = domain if domain.startswith("http") else "https://" + domain.strip("/ ")
    pages, raw = [], []
    try:
        html = _fetch(base)
    except Exception:
        try:
            html = _fetch(base.replace("https://", "http://"))
        except Exception:
            return "", ""
    pages.append(_text_of(html))
    raw.append(html)
    seen = set()
    for m in REQ_HREF.finditer(html):
        href = m.group(1)
        if href in seen or href.startswith(("mailto:", "tel:", "javascript")):
            continue
        seen.add(href)
        try:
            h2 = _fetch(urllib.parse.urljoin(base + "/", href))
            pages.append(_text_of(h2))
            raw.append(h2)
        except Exception:
            continue
        if len(seen) >= max_pages - 1:
            break
    return " ".join(pages), " ".join(raw)


def digits(phone):
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("8") and len(d) == 11:
        d = "7" + d[1:]
    return d[-10:] if len(d) >= 10 else ""


# ── уровень 3: LLM ───────────────────────────────────────────────────────────

LLM_SYSTEM = (
    "Ты проверяешь, принадлежит ли сайт компании. Ответь СТРОГО одной строкой "
    "в формате: ВЕРДИКТ<TAB>обоснование (до 15 слов). "
    "ВЕРДИКТ — одно из: ДА / НЕТ / НЕЯСНО. "
    "ДА — если на странице видны признаки именно этой компании: её название "
    "или бренд, ИНН, телефон, адрес, совпадающий профиль. "
    "ВАЖНО: для федеральных сетей главная страница может показывать "
    "головной офис или другой регион (например Москву вместо города "
    "компании) — это НЕ повод для НЕТ, если совпадают название и профиль. "
    "НЕТ — если это агрегатор, каталог, доска объявлений, явно другая "
    "компания или сайт не по профилю. НЕЯСНО — если доказательств "
    "недостаточно.")


def llm_verify(row, text):
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    key, folder = cfg.get("yandex_api_key"), cfg.get("yandex_folder_id")
    if not key:
        return None
    import requests
    user = (
        f"Компания: {row.get('Название','')}\n"
        f"ИНН: {row.get('ИНН','')}\nГород: {row.get('Город','')}\n"
        f"ОКВЭД: {row.get('Осн.ОКВЭД','')}\n"
        f"Сайт: {row.get('Сайт','')}\n\n"
        f"Текст главной страницы сайта (фрагмент):\n{text[:4000]}")
    r = requests.post(
        "https://llm.api.cloud.yandex.net/v1/chat/completions",
        headers={"Authorization": f"Api-Key {key}"},
        json={"model": f"gpt://{folder}/deepseek-v4.1-flash",
              "messages": [{"role": "system", "content": LLM_SYSTEM},
                           {"role": "user", "content": user}],
              "temperature": 0, "max_tokens": 100,
              "thinking": {"type": "disabled"}},
        timeout=120)
    if r.status_code != 200:
        return None
    content = (r.json()["choices"][0]["message"]["content"] or "").strip()
    # разбор с терпимостью к ':', '—' и склейкам flash-модели («НЕТejasно»)
    s = content.strip()
    m = re.match(r"^(НЕЯСНО|НЕТ|ДА)\s*[:—\-\t ]*", s, re.I)
    if not m:
        return None
    return m.group(1).upper(), s[m.end():].strip()


# ── кэш ──────────────────────────────────────────────────────────────────────

def cache_load():
    c = {}
    if CACHE.exists():
        for line in CACHE.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                c[o["k"]] = o["v"]
            except Exception:
                pass
    return c


def cache_append(key, value):
    with CACHE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"k": key, "v": value}, ensure_ascii=False) + "\n")


# ── основной проход ──────────────────────────────────────────────────────────

# проверяем все сайты, но LLM — только добор'нные с сомнительным conf
LLM_CONFS = {"средняя — сверить", "низкая", "?", ""}


def verify_row(r, cache, use_llm=True):
    dom = re.sub(r"^https?://|/.*$", "", (r.get("Сайт") or "").strip().lower())
    if not dom:
        return ""
    conf = (r.get("Сайт: добор") or "").strip()
    inn = (r.get("ИНН") or "").strip()
    need_llm = conf in LLM_CONFS

    ck = f"{dom}|{inn}|{int(need_llm)}"
    if ck in cache:
        return cache[ck]

    text, raw = fetch_site_text(dom)
    if not text:
        # обрыв связи/антибот — НЕ кэшируем: на следующем прогоне повторим,
        # иначе сайт навсегда застревал «недоступен» в кэше вердиктов
        return "сайт недоступен (повторим)"
    else:
        res = ""
        # уровень 1: ИНН в тексте (реквизиты) — в т.ч. с пробелами/тире
        if inn and len(inn) >= 10:
            flat = re.sub(r"\D", "", raw)
            if inn in flat:
                res = "ИНН"
        # уровень 2: телефон из карточки совпал с телефоном на сайте
        if not res:
            row_phones = {digits(p) for p in
                          re.split(r"[,;]", r.get("Телефоны") or "")}
            row_phones.discard("")
            site_phones = {digits(p) for p in PHONE_RE.findall(raw)}
            site_phones.discard("")
            if row_phones and row_phones & site_phones:
                res = "телефон"
        # уровень 3: LLM — только для сомнительных добор'нных сайтов
        if not res and need_llm and use_llm:
            try:
                v = llm_verify(r, text)
            except Exception:
                # сбой API (обрыв/баланс) — не кэшируем, повторим позже
                return "llm: неясно (ошибка запроса, повторим)"
            if v:
                res = f"llm: {v[0].lower()} ({v[1]})"
        if not res:
            res = "не подтверждён" if need_llm else "не проверен"
    cache[ck] = res
    cache_append(ck, res)
    return res


def stage(rows, use_llm=True):
    """Этап воронки: проставить «Сайт: проверка» всем, у кого есть сайт."""
    targets = [r for r in rows if (r.get("Сайт") or "").strip()]
    if not targets:
        return
    cache = cache_load()
    n_new = 0
    print(f"[6в/7] Проверка принадлежности сайтов: {len(targets)}")
    for i, r in enumerate(targets, 1):
        ck_done = r.get("Сайт: проверка")
        if ck_done:
            continue
        r["Сайт: проверка"] = verify_row(r, cache, use_llm=use_llm)
        n_new += 1
        if n_new % 25 == 0:
            print(f"      {i}/{len(targets)}", flush=True)
    from collections import Counter
    print("      итог проверки:", dict(Counter(
        (r.get("Сайт: проверка") or "").split(" (")[0] for r in targets)))


def main():
    if len(sys.argv) < 2:
        sys.exit("py -3 verify_sites.py <voronka_город.csv>")
    path = Path(sys.argv[1])
    rows = list(csv.DictReader(io.open(path, encoding="utf-8-sig"),
                               delimiter=";"))
    for r in rows:
        r.setdefault("Сайт: проверка", "")
    stage(rows)
    cols = list(rows[0].keys())
    if "Сайт: проверка" not in cols:
        cols.append("Сайт: проверка")
    with io.open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", restval="")
        w.writeheader()
        w.writerows(rows)
    print(f"→ {path}")


if __name__ == "__main__":
    main()
