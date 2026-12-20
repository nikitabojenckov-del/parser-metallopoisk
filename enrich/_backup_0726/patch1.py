# -*- coding: utf-8 -*-
import io, sys

P = "build_prices_export.py"
s = io.open(P, "r", encoding="utf-8", newline="").read()
E = "\r\n" if "\r\n" in s else "\n"

def rep(old, new, note):
    global s
    assert s.count(old) == 1, "якорь %r встречается %d раз" % (note, s.count(old))
    s = s.replace(old, new)

# --- 1. новые константы и хелперы после NOISE ---
old = E.join([
'NOISE = re.compile(r"^\\s*(итого|наименование|марка|цена|прайс|склад|раздел|поставк|отгруз|"',
'                   r"тел[:.]|адрес|контакт|www|http|₽|руб|корзин|фильтр|очистить)", re.I)',
])
new = old + E + E.join([
'',
'# Файл лежит в папке прайсов, но прайсом не является. У Континенталя это',
'# «Наш транспорт» — тариф на доставку; грузовики заезжали в CRM как товар',
'# по 13 440 ₽ за тонну.',
'NOT_A_PRICELIST = re.compile(r"transport|dostavka|перевозк|достав", re.I)',
'',
'# Контакты и сноски посреди таблицы. NOISE ловит такое только в начале строки,',
'# а в прайсах оно попадается и в середине: «Москва: Савченко Кирилл Петрович,',
'# доб.», «* стандартные цвета, RAL:».',
'JUNK = re.compile(r"(доб\\.|тел\\.?\\s*[:8+]|\\+7\\s*\\(|\\bRAL\\b|^\\*|@)", re.I)',
'',
'# Хотя бы одна буква. Строка «102 х 10» или «0,3» — это размер, а название',
'# товара осталось в заголовке раздела PDF, который парсер не донёс. Найти',
'# такую позицию в CRM невозможно, поэтому она едет в карантин, а не в выгрузку.',
'HAS_LETTER = re.compile(r"[A-Za-zА-Яа-яЁё]")',
'',
'# Ведущий номер строки прайса, приклеенный к наименованию:',
'# «13 АМг6 алюм. Швеллер 30х50х30х3х4 …».',
'ROW_NO = re.compile(r"^\\d{1,3}\\s+(?=[A-Za-zА-Яа-яЁё])")',
'',
'# Ниже этой цены «тонна» — заведомо выдумка парсера: проката дешевле',
'# 20 000 ₽/т не бывает. В таких строках единицу честнее стереть, чем',
'# ошибиться в 1000 раз в расчёте КП (та же логика, что в norm_unit).',
'TONNE_FLOOR = 20_000',
'',
'QUAR_CSV = BAZA / "prices_quarantine.csv"',
'QCOLS = ["ИНН", "Поставщик", "Файл", "Наименование", "Цена", "Ед", "Причина"]',
])
rep(old, new, "константы после NOISE")

# --- 2. счётчики в main ---
rep("    best, stat, skipped = {}, Counter(), Counter()",
    "    best, stat, skipped = {}, Counter(), Counter()" + E +
    "    quarantine, bad, weak_unit = [], Counter(), 0",
    "счётчики")

# --- 3. фильтр карантина после проверки по мастер-базе ---
old = E.join([
'            if master and inn not in master:',
'                skipped[inn] += 1          # не поставщик по мастер-базе — в CRM не везём',
'                continue',
])
new = old + E + E.join([
'',
'            fname = (r.get("Файл") or path.name).strip()',
'            name = ROW_NO.sub("", name)',
'            if NOT_A_PRICELIST.search(fname):',
'                reason = "файл не прайс, а тариф на перевозку"',
'            elif not HAS_LETTER.search(name):',
'                reason = "нет названия товара — в PDF потерялся заголовок раздела"',
'            elif JUNK.search(name):',
'                reason = "контакт или сноска, а не позиция"',
'            else:',
'                reason = ""',
'            if reason:',
'                quarantine.append({"ИНН": inn, "Поставщик": (r.get("Поставщик") or "").strip(),',
'                                   "Файл": fname, "Наименование": name,',
'                                   "Цена": f"{price:.2f}", "Ед": (r.get("Ед") or "").strip(),',
'                                   "Причина": reason})',
'                bad[reason] += 1',
'                continue',
])
rep(old, new, "фильтр карантина")

# --- 4. честная единица ---
old = E.join([
'            clist = cities_of(r.get("ГородСклада") or r.get("ГородПоставщика")) \\',
'                or cities_of(mcity) or [""]',
])
new = E.join([
'            unit = nunit or norm_unit(r.get("Ед"))',
'            if unit == "тонна" and price < TONNE_FLOOR:',
'                unit = ""            # единица недостоверна — лучше не показать никакой',
'                weak_unit += 1',
'            clist = cities_of(r.get("ГородСклада") or r.get("ГородПоставщика")) \\',
'                or cities_of(mcity) or [""]',
])
rep(old, new, "честная единица")

rep('                    "Ед": nunit or norm_unit(r.get("Ед")),',
    '                    "Ед": unit,', "поле Ед")
rep('                    "Файл": (r.get("Файл") or path.name).strip()[:120],',
    '                    "Файл": fname[:120],', "поле Файл")

# --- 5. запись карантина и отчёт ---
old = E.join([
'    print(f"\\nИтого позиций: {len(rows)}  →  {OUT_CSV}")',
])
new = E.join([
'    with io.open(QUAR_CSV, "w", encoding="utf-8-sig", newline="") as fh:',
'        w = csv.DictWriter(fh, fieldnames=QCOLS, delimiter=";")',
'        w.writeheader()',
'        w.writerows(quarantine)',
'',
'    print(f"\\nИтого позиций: {len(rows)}  →  {OUT_CSV}")',
])
rep(old, new, "запись карантина")

old = E.join([
'    if skipped:',
'        total = sum(skipped.values())',
])
new = E.join([
'    if quarantine:',
'        print(f"\\nВ карантин (не поедет в CRM): {len(quarantine)}  →  {QUAR_CSV}")',
'        for why, n in bad.most_common():',
'            print(f"  {why:58} {n}")',
'    if weak_unit:',
'        print(f"\\n⚠ «тонна» при цене ниже {TONNE_FLOOR} ₽ — единица стёрта как',
'недостоверная: {weak_unit}")',
'    if skipped:',
'        total = sum(skipped.values())',
])
# однострочный print — собираем без переноса
new = new.replace("недостоверная: {weak_unit}\")", 'недостоверная: {weak_unit}")')
new = new.replace(E + "недостоверная", " недостоверная")
rep(old, new, "отчёт по карантину")

io.open(P, "w", encoding="utf-8", newline="").write(s)
print("ok", len(s))
