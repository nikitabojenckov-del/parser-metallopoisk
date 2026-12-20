#!/usr/bin/env python3
"""
Пилот: извлечение позиций из прайсов (pdf/xls/xlsx/html) через LLM API.

Идея: вместо наращивания эвристик parse_prices.py отдаём текст страницы/листа
дешёвой модели и забираем позиции в нашей схеме. Модель читает таблицу «как
человек» — формат страницы для неё не проблема.

Провайдер по умолчанию — Yandex AI Studio (OpenAI-совместимый API, оплата в
рублях). Ключи в enrich/config.json (НЕ коммитятся):
  "yandex_api_key":  "AQVN...",
  "yandex_folder_id": "b1g...",
  "llm_model": "deepseek-v4.1-flash",          # необязательно, есть дефолт
  "llm_base_url": "https://llm.api.cloud.yandex.net/v1"   # необязательно

Запуск (из папки enrich):
  py -3 llm_price_extract.py --inn 5402057207 --file pricelist.pdf --max-pages 3
  py -3 llm_price_extract.py --inn 7813280396 --file sanesta.xlsx --max-sheets 2
Выход: baza/prices_items_llm.csv (дозапись; поле «Модель» и «Стр» — откуда позиция).
"""
import argparse, csv, io, json, re, sys, time
from pathlib import Path
from stateio import atomic_json_dump

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
PRICES = BAZA / "prices"
OUT_CSV = BAZA / "prices_items_llm.csv"
CONFIG = Path(__file__).resolve().parent / "config.json"

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_BASE = "https://llm.api.cloud.yandex.net/v1"
# Бюджет на страницу/лист: у Волхонки страница ~3-4 тыс. слов — хватает с запасом.
CHUNK_CHARS = 11000

SYSTEM = """Ты извлекаешь позиции металлопроката из текста страницы прайс-листа.
Верни ТОЛЬКО строки TSV: поля через табуляцию, без заголовка, без пояснений,
без markdown-разметки. Поля строки:
name<TAB>mark<TAB>size<TAB>price<TAB>unit<TAB>price2<TAB>unit2
Нет значения — оставь поле пустым (две табуляции подряд).

Правила:
- Бери только реальные товарные позиции с ценой-числом. Реквизиты, телефоны,
  условия («при покупке…», «скидка…»), итоги, заголовки разделов без цены —
  пропускай. Если позиций нет — верни пустой ответ.
- name — наименование как в прайсе (вид проката + ГОСТ/ТУ, без цены).
  Если товар назван только в заголовке раздела, а в строке лишь размер —
  подставь заголовок раздела в начало name.
- mark — марка стали/сплава (Ст3, 09Г2С, AISI 304, 12Х18Н10Т, АД31, Л63…),
  если есть; не выдумывай.
- size — сечение/размер («20х20х1,5», «108х4», «1,0х1250х2500»).
- Если в одной строке прайса перечислено НЕСКОЛЬКО размеров с общей ценой
  («толщина 14; 18; 20», «10, 12, 16 мм») — разверни их: каждый размер
  отдельной строкой, в name подставь этот размер, цену продублируй.
- price — розничная цена, если есть шкала опт/розница; иначе единственная.
  Число без пробелов и «руб», десятичный разделитель точка.
- unit — единица цены строго из списка: тонна|метр|шт|кг|м2|лист|упак.
  По подписи колонки или контексту («руб/т» → тонна, «руб/м» → метр).
  Не определить — пусто, не угадывай.
- price2/unit2 — та же позиция во второй единице (цена за метр рядом с ценой
  за тонну), иначе пусто."""


def load_config():
    c = json.load(open(CONFIG, encoding="utf-8"))
    return (c.get("yandex_api_key") or "", c.get("yandex_folder_id") or "",
            c.get("llm_model") or DEFAULT_MODEL, c.get("llm_base_url") or DEFAULT_BASE)


# ── превращение файла в текстовые чанки ─────────────────────────────────────

# Быстрый отсев явно нетоварных строк (контакты, реквизиты, подвал сайта):
# минус ~10–20% входных токенов. Строки с ценой/сечением не трогаем никогда.
NOISE_LINE = re.compile(r"(?i)^\s*(тел\.?[: ]|факс|e-?mail|почта|инн\b|кпп\b|огрн\b|"
                        r"банк\b|расч[её]тный|реквизит|©|copyright|политика|"
                        r"все права|адрес\b)")
PRICEISH_LINE = re.compile(r"\d\s*[хx*]\s*\d|\d{3,}\s*(?:руб|₽)|\b\d{4,}(?:[.,]\d+)?\b")


def _triage(lines):
    return [ln for ln in lines
            if not (NOISE_LINE.search(ln) and not PRICEISH_LINE.search(ln))]

def pdf_chunks(path, max_pages=0):
    import pdfplumber
    out = []
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            if max_pages and pno > max_pages:
                break
            # layout=True сохраняет колонки пробелами — модель видит таблицу.
            t = page.extract_text(layout=True) or ""
            t = re.sub(r"[ \t]{4,}", "   ", t).strip()
            t = "\n".join(_triage(t.splitlines()))
            if t:
                out.append((f"стр. {pno}", t[:CHUNK_CHARS]))
    return out


def _load_xlsx(data):
    """openpyxl, а если XML внутри битый (сайты генерируют control-символы) —
    чистим недопустимые для XML 1.0 символы во всех частях и повторяем."""
    import openpyxl
    try:
        return openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        import zipfile
        BAD_XML = re.compile(
            "[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
        # обрезанные теги генератора сайта: «<s<si>», «<<t>» → «<si>», «<t>»
        TRUNC_TAG = re.compile(r"<[a-zA-Z]{0,2}<")
        MIN_STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="1"><xf/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>')
        fixed = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as zin, \
             zipfile.ZipFile(fixed, "w", zipfile.ZIP_DEFLATED) as zout:
            parts = {item.filename: zin.read(item.filename)
                     for item in zin.infolist()}

            def esc(s):
                # сначала разворачиваем сущности, потом экранируем
                # заново — иначе «&amp;» задвоится
                for a, b in (("&amp;", "&"), ("&lt;", "<"),
                             ("&gt;", ">"), ("&quot;", '"'),
                             ("&apos;", "'")):
                    s = s.replace(a, b)
                return (s.replace("&", "&amp;").replace("<", "&lt;")
                         .replace(">", "&gt;"))

            def clean_xml(part):
                s = BAD_XML.sub("", part.decode("utf-8", "replace"))
                return TRUNC_TAG.sub("<", s)

            # 1) sharedStrings пересобираем по блокам <si>…</si> (у <si> может
            # быть несколько <t> — rich text; склеиваем, чтобы не съехали
            # индексы), затем дополняем пустыми до максимального индекса,
            # который реально запрашивают листы (конец файла бывает усечён).
            sst_name = next((n for n in parts if "sharedStrings" in n), None)
            sst_texts = None
            if sst_name:
                fixed_s = clean_xml(parts[sst_name])
                blocks = re.findall(r"<si>(.*?)</si>", fixed_s, re.S)
                if blocks:
                    sst_texts = ["".join(re.findall(r"<t[^>]*>(.*?)</t>", b, re.S))
                                 for b in blocks]
                else:  # совсем битый — плоский список <t>
                    sst_texts = re.findall(r"<t[^>]*>(.*?)</t>", fixed_s, re.S)
                max_idx = -1
                for n, p in parts.items():
                    if "/worksheets/" in n or n.startswith("xl/worksheets"):
                        ws = clean_xml(p)
                        for attrs, v in re.findall(
                                r'<c r="[A-Z]+\d+"([^>]*)>(?:<v>(\d+)</v>)?</c>', ws):
                            if 't="s"' in attrs and v:
                                max_idx = max(max_idx, int(v))
                if len(sst_texts) <= max_idx:
                    sst_texts += [""] * (max_idx + 1 - len(sst_texts))

            for name, part in parts.items():
                if name.endswith("styles.xml") and not part.strip():
                    part = MIN_STYLES.encode("utf-8")  # сайт отдал пустой styles.xml
                if name.endswith((".xml", ".rels")):
                    fixed_s = clean_xml(part)
                    if name == sst_name and sst_texts is not None:
                        head = fixed_s[:fixed_s.find("<si>")] if "<si>" in fixed_s \
                            else '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' \
                                 '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                        fixed_s = head + "".join(
                            f"<si><t>{esc(t)}</t></si>" for t in sst_texts) + "</sst>"
                    elif "/worksheets/" in name or name.startswith("xl/worksheets"):
                        # та же идея для листа: плоский поток <c r="A1" ...><v>..</v></c>
                        import xml.etree.ElementTree as ET
                        try:
                            ET.fromstring(fixed_s)
                        except ET.ParseError:
                            head = fixed_s[:fixed_s.find("<sheetData>") + 11] \
                                if "<sheetData>" in fixed_s else \
                                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' \
                                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                            cells = re.findall(
                                r'<c r="([A-Z]+)(\d+)"([^>]*)>(?:<v>([^<]*)</v>)?</c>',
                                fixed_s, re.S)
                            rows = {}
                            for col, rn, attrs, v in cells:
                                rows.setdefault(int(rn), []).append((col, attrs, v))
                            out = [head]
                            for rn in sorted(rows):
                                out.append(f'<row r="{rn}">')
                                for col, attrs, v in rows[rn]:
                                    vv = f"<v>{v}</v>" if v else ""
                                    out.append(f'<c r="{col}{rn}"{attrs}>{vv}</c>')
                                out.append('</row>')
                            out.append('</sheetData></worksheet>')
                            fixed_s = "".join(out)
                    part = fixed_s.encode("utf-8")
                zout.writestr(name, part)
        fixed.seek(0)
        return openpyxl.load_workbook(fixed, read_only=True, data_only=True)


def sheet_chunks(path, max_sheets=0):
    data = open(path, "rb").read()
    out = []
    if data[:4] == b"\xd0\xcf\x11\xe0":
        import xlrd
        wb = xlrd.open_workbook(file_contents=data)
        sheets = [(sh.name, [[sh.cell_value(i, j) for j in range(sh.ncols)]
                             for i in range(sh.nrows)]) for sh in wb.sheets()]
    else:
        wb = _load_xlsx(data)
        sheets = [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)])
                  for ws in wb.worksheets]
        wb.close()
    for name, rows in sheets[:max_sheets or None]:
        lines = []
        for r in rows:
            cells = []
            for v in r:
                if v is None:
                    cells.append("")
                elif isinstance(v, float) and v == int(v):
                    cells.append(str(int(v)))
                else:
                    cells.append(str(v).replace("\n", " ").strip())
            line = "\t".join(cells).rstrip("\t").strip()
            if line.strip("\t "):
                lines.append(line)
        lines = _triage(lines)
        if lines:
            text = "\n".join(lines)
            # Лист может быть огромным — режем на части по CHUNK_CHARS на границе строки.
            while text:
                out.append((f"лист {name}", text[:CHUNK_CHARS]))
                text = text[CHUNK_CHARS:]
    return out


def html_chunks(path):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(open(path, encoding="utf-8", errors="replace").read(), "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n")).strip()
    text = "\n".join(_triage(text.splitlines()))
    out = []
    while text:
        out.append(("html", text[:CHUNK_CHARS]))
        text = text[CHUNK_CHARS:]
    return out


# ── вызов LLM ────────────────────────────────────────────────────────────────

UNIT_NORM = {"т": "тонна", "тн": "тонна", "тонн": "тонна", "тонна": "тонна",
             "м": "метр", "мп": "метр", "м.п.": "метр", "пог.м": "метр",
             "метр": "метр", "шт": "шт", "шт.": "шт", "кг": "кг",
             "м2": "м2", "м²": "м2", "кв.м": "м2",
             "лист": "лист", "упак": "упак", "упаковка": "упак"}


SIZE_RE = re.compile(r"\d\s*[хx*]\s*\d")


def parse_tsv(content):
    """TSV-ответ модели → позиции. Колонки ищем по смыслу, а не жёстко
    по позиции: модель иногда сдвигает поля (пропускает mark/size) —
    цена = первое числовое поле после наименования, единица = следующее
    поле-единица, размер = поле с «х» (или одиночное число-толщина),
    марка = оставшееся буквенное поле между именем и ценой."""
    def num(s):
        s = (s or "").replace(" ", "").replace(",", ".")
        try:
            return float(s)
        except ValueError:
            return None

    def unit(s):
        return UNIT_NORM.get((s or "").strip().lower(), None)

    items = []
    for line in (content or "").splitlines():
        line = line.strip(" \t|")
        if not line or "\t" not in line:
            continue
        f = [x.strip() for x in line.split("\t")]
        if len(f) < 2 or not f[0]:
            continue
        # цена — первое числовое поле после наименования
        pi = next((i for i in range(1, len(f)) if num(f[i]) is not None), None)
        if pi is None:
            continue
        price = num(f[pi])
        u1 = unit(f[pi + 1]) if pi + 1 < len(f) else None
        price2, unit2 = None, None
        if pi + 2 < len(f) and num(f[pi + 2]) is not None:
            price2 = num(f[pi + 2])
            unit2 = unit(f[pi + 3]) if pi + 3 < len(f) else None
        pre = f[1:pi]  # между именем и ценой: марка/размер в любом порядке
        size = next((x for x in pre if x and SIZE_RE.search(x)), None)
        if size is None:
            size = next((x for x in pre
                         if x and re.fullmatch(r"\d+(?:[.,]\d+)?", x)), None)
        mark = next((x for x in pre
                     if x and x != size and re.search(r"[А-Яа-яA-Za-z]", x)),
                    None)
        items.append({"name": f[0],
                      "mark": mark,
                      "size": size,
                      "price": price,
                      "unit": u1,
                      "price2": price2,
                      "unit2": unit2})
    return items


def ask_llm(key, folder, model, base, page_label, text):
    """Возвращает (items, usage, status).

    status: "ok" — ответ модели получен (даже если позиций 0 — это честный
    результат, фрагмент можно помечать обработанным); "fail" — сеть/5xx/прочее,
    фрагмент НЕ обработан, помечать done нельзя; "billing" — 402/403, деньги
    или права кончились: всем запускам надо немедленно остановиться, иначе
    вся очередь помечается done с нулём позиций (случай 2026-12-03).
    """
    import requests
    url = base.rstrip("/") + "/chat/completions"
    model_uri = model if "/" in model else f"gpt://{folder}/{model}"
    body = {
        "model": model_uri,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Фрагмент прайса ({page_label}):\n\n{text}"},
        ],
        "temperature": 0,
        # Запас под длинные прайсы: ~130 позиций в JSON — это 15-20 тыс. токенов.
        # Обрезка по лимиту превращает весь ответ в непарсящийся мусор.
        "max_tokens": 32000,
        # Рассуждения отключаем: на механическом извлечении таблиц они только
        # жгут токены и могут съесть весь лимит ответа (content=None).
        "thinking": {"type": "disabled"},
    }
    for attempt in range(4):
        try:
            r = requests.post(url, headers={"Authorization": f"Api-Key {key}"},
                              json=body, timeout=240)
        except requests.RequestException as e:
            # Таймаут/обрыв сети — это не ответ модели, а повод повторить.
            print(f"  ! сеть: {type(e).__name__}, повтор {attempt+1}", file=sys.stderr)
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code in (401, 402, 403):
            print(f"  ! LLM {r.status_code} (биллинг/права): {r.text[:150]}",
                  file=sys.stderr)
            return [], {}, "billing"
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(10 * (attempt + 1))
            continue
        break
    else:
        return [], {}, "fail"
    if r.status_code != 200:
        print(f"  ! LLM {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return [], {}, "fail"
    j = r.json()
    content = j["choices"][0]["message"]["content"] or ""
    items = parse_tsv(content)
    if not items and content.strip():
        print(f"  ! LLM: позиций не распознано: {content[:120]}", file=sys.stderr)
    return items, j.get("usage", {}), "ok"


PRICE_OK = lambda v: isinstance(v, (int, float)) and 1 <= v <= 5_000_000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", required=True)
    ap.add_argument("--file", required=True, help="имя файла в baza/prices/<ИНН>/")
    ap.add_argument("--supplier", default="")
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--max-sheets", type=int, default=0)
    args = ap.parse_args()

    key, folder, model, base = load_config()
    if not key or not folder:
        sys.exit("Нет yandex_api_key/yandex_folder_id в enrich/config.json")

    path = PRICES / args.inn / args.file
    if not path.exists():
        sys.exit(f"Нет файла {path}")
    ext = path.suffix.lower()
    if ext == ".pdf":
        chunks = pdf_chunks(path, args.max_pages)
    elif ext in (".xls", ".xlsx"):
        chunks = sheet_chunks(path, args.max_sheets)
    elif ext == ".html":
        chunks = html_chunks(path)
    else:
        sys.exit(f"Не умею читать {ext}")

    print(f"{path.name}: фрагментов к разбору {len(chunks)}, модель {model}")
    # Возобновляемость: обработанные фрагменты помечаем в state-файле, а строки
    # дописываем в CSV сразу после каждого фрагмента — обрыв ничего не теряет.
    state_path = BAZA / "prices_items_llm_state.json"
    state = json.load(open(state_path, encoding="utf-8")) if state_path.exists() else {}
    file_key = f"{args.inn}/{path.name}"
    done = set(state.get(file_key, []))
    cols = ["ИНН", "Поставщик", "Файл", "Стр", "rawName", "Марка", "Размер",
            "Цена", "Ед", "Цена2", "Ед2", "Модель"]
    fh = io.open(OUT_CSV, "a", encoding="utf-8-sig", newline="")
    w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", restval="")
    if not OUT_CSV.exists() or OUT_CSV.stat().st_size == 0:
        w.writeheader()

    rows_n, tot = 0, {"prompt": 0, "completion": 0}
    fails = 0
    for ci, (label, text) in enumerate(chunks):
        if ci in done:
            print(f"  {label}: уже обработан ранее, пропуск")
            continue
        t0 = time.time()
        items, usage, status = ask_llm(key, folder, model, base, label, text)
        if status == "billing":
            print("БИЛЛИНГ/ПРАВА LLM недоступны — фрагмент НЕ помечен, "
                  "продолжим после пополнения", file=sys.stderr)
            sys.exit(42)
        if status != "ok":
            fails += 1
            print(f"  {label}: сбой, фрагмент НЕ помечен — повторим позже")
            if fails >= 3:
                print("3 сбоя подряд — выхожу, запуск продолжит с этого места")
                break
            continue
        fails = 0
        tot["prompt"] += usage.get("prompt_tokens", 0)
        tot["completion"] += usage.get("completion_tokens", 0)
        good = 0
        for it in items:
            if not isinstance(it, dict) or not PRICE_OK(it.get("price")):
                continue
            nm = re.sub(r"\s+", " ", str(it.get("name") or "")).strip()
            if len(nm) < 3:
                continue
            w.writerow({"ИНН": args.inn, "Поставщик": args.supplier or args.inn,
                        "Файл": path.name, "Стр": label,
                        "rawName": nm[:120],
                        "Марка": str(it.get("mark") or ""),
                        "Размер": str(it.get("size") or ""),
                        "Цена": f"{float(it['price']):.2f}",
                        "Ед": str(it.get("unit") or ""),
                        "Цена2": f"{float(it['price2']):.2f}" if PRICE_OK(it.get("price2")) else "",
                        "Ед2": str(it.get("unit2") or ""),
                        "Модель": model})
            good += 1
        fh.flush()
        rows_n += good
        done.add(ci)
        state[file_key] = sorted(done)
        atomic_json_dump(state, state_path, indent=1)
        print(f"  {label}: позиций {good}/{len(items)}, "
              f"{time.time()-t0:.0f} с, токены {usage.get('prompt_tokens','?')}+{usage.get('completion_tokens','?')}")
    fh.close()
    print(f"Всего позиций за этот запуск: {rows_n} → {OUT_CSV}")
    print(f"Токены: вход {tot['prompt']}, выход {tot['completion']}")


if __name__ == "__main__":
    main()
