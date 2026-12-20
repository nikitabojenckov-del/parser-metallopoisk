# -*- coding: utf-8 -*-
"""Дожим складских маркеров на готовой воронке города (после смены analyze_site).

Зачем. Воронка, собранная старым кодом, имеет «Сайт: склад» = да/"" по слабому
regex («склад|самовывоз|в наличии|прайс» — есть почти у каждой витрины).
Новые маркеры делят сигнал на «да» (доказанный склад: адрес/площадь/режим,
ж/д тупик, СМЦ, металлобаза, кран-балка…), «возможно» (слабые слова) и "".
От этого зависят четыре правила классификатора (rules.md §5, §8):
  1. витрина: сортамент≥5 + городов≥8 + нет ДОКАЗАННОГО склада;
  2. повышение перекуп?/кандидат → поставщик (склад + сортамент≥3);
  3. прощение монтаж-маркеров торговцу (демоция в клиенты);
  4. витрина, посаженная старым кодом, при доказанном складе снимается.

Что делает:
1. Читает voronka_<город>.csv, выбирает строки, где новый маркер может
   качнуть вердикт: старое «да» + сортамент≥3  ИЛИ  сортамент≥5 и городов≥8.
2. Перезапрашивает только эти сайты новым analyze_site (вежливо, 1.5–3.5 с),
   обновляет сайт-колонки и дозаписывает новый формат в cache/site_cache.jsonl
   (дозапись = override, старые строки кэша не трогаем).
3. Применяет четыре правила к обновлённым строкам и печатает/пишет diff
   против текущих вердиктов — НИЧЕГО не переклассирует молча.
4. С --write: применяет флипы к CSV (Вердикт/Почему с пометкой «resklad»).

Запуск:  py -3 resklad.py москва            — только отчёт
         py -3 resklad.py москва --write    — применить флипы к voronka_москва.csv
         py -3 resklad.py москва --max 50   — ограничить число refetch (тест)

⚠ НЕ запускать параллельно с работающей воронкой того же города:
общий cache/site_cache.jsonl и voronka_<город>.csv.
"""
import csv, io, json, random, sys, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import voronka as v

NAME_SUPP = ("МЕТАЛЛОПРОКАТ", "МЕТАЛЛОБАЗА", "МЕТАЛЛОТОРГ", "ПРОКАТ",
             "МЕТАЛЛСЕРВИС", "МЕТАЛЛОСЕРВИС")
PROTECTED_WHY = ("ревизия", "ручная метка", "глобальная", "общий директор")


def _int(x, default=0):
    try:
        return int(x)
    except (ValueError, TypeError):
        return default


def _site_blocked(r):
    """Сайт признан чужим (verify_sites «llm: нет») — сигналы не применяем."""
    return (r.get("Сайт: проверка") or "").lower().startswith("llm: нет")


def needs_refetch(r):
    """Строки, где новый маркер может изменить решение."""
    if not (r.get("Сайт") or "").strip() or _site_blocked(r):
        return False
    if (r.get("Сайт: маркер") or "").strip() == "недоступен":
        return True                      # сгоревшие при обрыве/антиботе — повторить
    sort = _int(r.get("Сайт: сортамент"))
    cities = _int(r.get("Сайт: городов"))
    sklad = (r.get("Сайт: склад") or "").strip()
    if sort >= 4 and cities >= 4 and sklad != "да":
        return True                      # витрина-зона: regex-порог + LLM серая
    if v._is_builder(v.site_dom(r.get("Сайт"))) and cities >= 4:
        return True                      # конструктор-многогородник
    if sklad == "да" and sort >= 3:
        return True                      # старое «да» могло повысить/простить
    return False


def apply_rules(r, shared_doms):
    """Четыре правила на новых маркерах → (новый вердикт, почему) или None."""
    verdict = r.get("Вердикт") or ""
    why = r.get("Почему") or ""
    if why.startswith(PROTECTED_WHY) or _site_blocked(r):
        return None                      # метки/ревизии неприкосновенны, чужой сайт — тоже
    sort = _int(r.get("Сайт: сортамент"))
    cities = _int(r.get("Сайт: городов"))
    sklad = (r.get("Сайт: склад") or "").strip()     # уже НОВЫЙ уровень
    uslugi = (r.get("Сайт: услуги") or "").strip()
    dom = v.site_dom(r.get("Сайт"))
    own_dom = bool(dom) and dom not in shared_doms
    skelet = (r.get("В скелете 46.72") or "").strip()
    bliznec = "близнец" in (r.get("Сайт: маркер") or "")
    has_net = "сеть (" in why or _int(r.get("Филиалов сети")) >= 5
    nmn = v.nrm(r.get("Название") or "")
    supp_name = any(k in nmn for k in NAME_SUPP)

    # 4. витрина снимается доказанным складом
    if "сайт-витрина" in why and sklad == "да":
        return ("перекуп?", f"resklad: витрина снята — доказанный склад "
                            f"({r.get('Сайт: склад-маркер') or 'маркер'})")
    # 1. новая витрина: regex-порог ИЛИ конструктор-многогородник ИЛИ llm-вердикт
    llm_vitr = (r.get("Сайт: витрина") or "") == "да"
    regex_vitr = (sort >= 5 and cities >= 8) \
        or ((r.get("Сайт: конструктор") or "") == "да" and cities >= 4)
    if (regex_vitr or llm_vitr) and sklad != "да" \
            and not has_net and not (skelet and not bliznec) \
            and verdict not in ("не то", "обработка") and "сайт-витрина" not in why:
        if llm_vitr and not regex_vitr:
            return ("перекуп?", "resklad: сайт-витрина (llm) — перекуп-прокладка, "
                                "доказанного склада нет")
        if (r.get("Сайт: конструктор") or "") == "да" and not (sort >= 5 and cities >= 8):
            return ("перекуп?", f"resklad: сайт на бесплатном конструкторе, "
                                f"{cities} городов, доказанного склада нет")
        return ("перекуп?", f"resklad: сайт-витрина: {sort} групп, {cities} городов, "
                            f"доказанного склада нет (уровень «{sklad or '—'}»)")
    # 2/3. флипы внутри поставщик/кандидат/перекуп?
    stroy_forgiven = sklad == "да" and sort >= 3
    if verdict in ("поставщик", "кандидат"):
        # старое повышение по складу, которое новый маркер не подтвердил
        if "торговля со склада" in why and sklad != "да":
            return ("кандидат", f"resklad: повышение снято — склад не доказан "
                                f"(уровень «{sklad or '—'}»)")
        # монтаж/стройка без доказанного склада → клиент
        if (uslugi == "монтаж/стройка" and not stroy_forgiven and own_dom
                and not has_net and not supp_name
                and (r.get("Е-Металл") or "") != "да"):
            return ("не то", "resklad: сайт: монтаж/стройка, склад не доказан "
                             "— потенциальный клиент")
    if verdict in ("перекуп?", "кандидат"):
        why_l = why.lower()
        if not any(k in why_l for k in ("метка", "директор", "витрин", "ревизия", "глобальн")) \
                and not llm_vitr:
            if own_dom and sklad == "да" and sort >= 3 and uslugi != "монтаж/стройка":
                return ("поставщик", f"resklad: склад доказан "
                                     f"({r.get('Сайт: склад-маркер') or 'маркер'}) "
                                     f"+ сортамент {sort} групп — торговля со склада")
    return None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    city = args[0].lower()
    write = "--write" in sys.argv
    maxn = None
    if "--max" in sys.argv:
        maxn = int(sys.argv[sys.argv.index("--max") + 1])

    path = HERE / f"voronka_{city}.csv"
    if not path.exists():
        sys.exit(f"нет файла {path}")
    rows = list(csv.DictReader(io.open(path, encoding="utf-8-sig"), delimiter=";"))
    cols = list(rows[0].keys())
    for c in ("Сайт: склад-маркер", "Сайт: дропшип", "Сайт: витрина", "Сайт: конструктор"):
        if c not in cols:
            cols.append(c)
            for r in rows:
                r.setdefault(c, "")
    # флаг конструктора — доменный, проставляем всем без fetch
    for r in rows:
        if (r.get("Сайт") or "").strip() and not r.get("Сайт: конструктор") \
                and v._is_builder(v.site_dom(r.get("Сайт"))):
            r["Сайт: конструктор"] = "да"

    targets = [r for r in rows if needs_refetch(r)]
    print(f"{path.name}: {len(rows)} строк, refetch-кандидатов: {len(targets)}")

    cache = {}
    if v.SITE_CACHE.exists():
        for line in v.SITE_CACHE.open(encoding="utf-8"):
            try:
                o = json.loads(line)
                cache[o["k"]] = o["v"]
            except Exception:
                pass

    n_fetch = 0
    refreshed = set()
    for i, r in enumerate(targets, 1):
        dom = v.site_dom(r.get("Сайт"))
        if not dom:
            continue
        sig = cache.get(dom)
        if sig is None or "sklad_level" not in sig or v._needs_llm(sig):
            if maxn and n_fetch >= maxn:
                print(f"  --max {maxn}: остальные без refetch (старые маркеры)")
                break
            sig = v.analyze_site(dom)
            if not sig.get("err"):
                # err не кэшируем — иначе сайт застревал «недоступен» навсегда
                cache[dom] = sig
                with v.SITE_CACHE.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"k": dom, "v": sig}, ensure_ascii=False) + "\n")
            n_fetch += 1
            time.sleep(random.uniform(1.5, 3.5))
        if sig.get("err"):
            continue
        # восстановление сгоревших строк: снимаем маркер и подтягиваем
        # сортамент/города — без них строка навсегда «недоступен»
        if (r.get("Сайт: маркер") or "").strip() == "недоступен":
            r["Сайт: маркер"] = ""
            r["Сайт: сортамент"] = sig["n_groups"]
            r["Сайт: городов"] = sig["cities"]
        lvl, proof = v.sklad_final(sig)
        r["Сайт: склад"] = lvl
        r["Сайт: склад-маркер"] = proof
        r["Сайт: дропшип"] = "под заказ" if sig.get("dropship") else ""
        r["Сайт: витрина"] = v.vitrina_llm(sig)
        if sig.get("builder") or v._is_builder(dom):
            r["Сайт: конструктор"] = "да"
        r["Сайт: услуги"] = "монтаж/стройка" if sig.get("stroy") else ""
        refreshed.add(id(r))
        if i % 25 == 0:
            print(f"  {i}/{len(targets)} (refetch {n_fetch})", flush=True)
    print(f"refetch выполнено: {n_fetch}")

    shared_doms = v.shared_site_domains(rows)
    flips = []
    for r in targets:
        if id(r) not in refreshed:
            continue  # --max обрезал цикл: маркеры старые, правила не применяем
        res = apply_rules(r, shared_doms)
        if res and res[0] != r.get("Вердикт"):
            flips.append((r, res))

    rep = HERE / f"resklad_{city}.txt"
    with rep.open("w", encoding="utf-8") as f:
        f.write(f"resklad {city}: {len(rows)} строк, целей {len(targets)}, "
                f"refetch {n_fetch}, флипов {len(flips)}\n\n")
        by_new = {}
        for r, (nv, _) in flips:
            by_new.setdefault((r["Вердикт"], nv), []).append((r, nv))
        for (old_v, nv), lst in sorted(by_new.items(), key=lambda x: -len(x[1])):
            f.write(f"== {old_v} → {nv}: {len(lst)} ==\n")
            for r, _ in lst:
                f.write(f"  {r.get('Название','')} | {r.get('Сайт','')} | "
                        f"склад «{r.get('Сайт: склад') or '—'}» "
                        f"{r.get('Сайт: склад-маркер') or ''} | "
                        f"сортамент {r.get('Сайт: сортамент')}, городов {r.get('Сайт: городов')}\n")
            f.write("\n")
    print(f"отчёт: {rep.name} — флипов {len(flips)}")
    for r, (nv, why) in flips[:40]:
        print(f"  {r['Вердикт']:>10} → {nv:<10} | {r.get('Название','')[:50]} | {why[:70]}")

    if write:
        for r, (nv, why) in flips:
            r["Вердикт"], r["Почему"] = nv, why
        with io.open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", restval="")
            w.writeheader()
            w.writerows(rows)
        print(f"применено → {path.name}")
    else:
        print("dry-run: CSV не трогал (применить: --write)")


if __name__ == "__main__":
    main()
