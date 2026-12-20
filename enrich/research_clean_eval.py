# -*- coding: utf-8 -*-
"""Чистый замер флагов перекупов: ручные метки vs подтверждённые поставщики.

В отличие от research_llm_eval (там «перекуп?» = подозрение классификатора,
а не факт), здесь:
  ПОЗИТИВЫ — истинные витрины: бренды labels/_global.csv, домен-перекупы
             из overrides.csv, строки «общий директор с витриной».
  НЕГАТИВЫ — подтверждённые поставщики: «сеть» в Почему, Е-Металл,
             именованные законы rules.md §6.

Для каждого домена: fetch текста → regex-фичи (research_perekup_sites)
+ LLM-вердикты (site_llm). Резюм research_clean.jsonl.

Запуск: py -3 research_clean_eval.py [N] / report
"""
import csv, io, json, random, sys, time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import voronka as v
from research_perekup_sites import fetch_text, features

OUT = HERE / "research_clean.jsonl"
MASTER = HERE / "baza" / "postavshiki_master.csv"
GLOBAL = HERE / "labels" / "_global.csv"
OVERRIDES = HERE / "baza" / "overrides.csv"

# именованные поставщики из rules.md §6 (подтверждены вручную)
NAMED_SUP = ("новосталь", "феррум", "всмб", "ммк", "демидов", "емт", "зсмк",
             "снабмет", "континенталь", "рмт", "мечел", "утк-сталь", "утк сталь")


def build_set():
    rows = list(csv.DictReader(io.open(MASTER, encoding="utf-8-sig"),
                               delimiter=";"))
    # 1. бренды-витрины из _global.csv
    vit_brands = []
    with GLOBAL.open(encoding="utf-8-sig") as fh:
        for rr in csv.reader(fh, delimiter=";"):
            if len(rr) >= 2 and rr[0] and rr[0] != "Бренд" and "перекуп" in rr[1]:
                vit_brands.append(rr[0].strip().upper())
    # 2. домен-перекупы из overrides
    vit_doms = set()
    sup_inns = set()
    with OVERRIDES.open(encoding="utf-8-sig") as fh:
        for rr in csv.reader(fh, delimiter=";"):
            if len(rr) >= 3 and rr[0] == "домен" and "перекуп" in rr[2]:
                vit_doms.add(rr[1].strip().lower())
            if len(rr) >= 3 and rr[0] == "инн" and rr[2] == "поставщик":
                sup_inns.add(rr[1].strip())

    pos, neg = {}, {}
    for r in rows:
        dom = v.site_dom(r.get("Сайт"))
        if not dom:
            continue
        nb = (r.get("Бренд") or "").upper()
        nm = (r.get("Название") or "").upper().replace(" ", "")
        why = (r.get("Почему") or "").lower()
        base_dom = dom.split(".", 1)[-1] if dom.count(".") > 1 else dom
        is_vit = (nb in vit_brands
                  or any(b and (b in nm) for b in vit_brands if len(b) >= 6)
                  or base_dom in vit_doms or dom in vit_doms
                  or "общий директор" in why
                  or ("ручная метка" in why and "перекуп" in why)
                  or ("глобальная метка" in why and "перекуп" in why))
        if is_vit:
            pos[dom] = {"d": dom, "cls": "витрина", "name": r.get("Название", "")}
            continue
        if r.get("Вердикт") != "поставщик":
            continue
        is_sup = ("сеть (" in why or (r.get("Е-Металл") or "") == "да"
                  or (r.get("ИНН") or "") in sup_inns
                  or any(k in nm for k in (s.upper().replace(" ", "") for s in NAMED_SUP)))
        if is_sup:
            neg[dom] = {"d": dom, "cls": "поставщик", "name": r.get("Название", "")}
    # домен не может быть в обоих классах — приоритет витрине
    for d in list(neg):
        if d in pos:
            del neg[d]
    return list(pos.values()) + list(neg.values())


def collect(n_batch=None):
    items = build_set()
    done = set()
    if OUT.exists():
        for line in OUT.open(encoding="utf-8"):
            try:
                done.add(json.loads(line)["d"])
            except Exception:
                pass
    todo = [it for it in items if it["d"] not in done]
    if n_batch:
        todo = todo[:n_batch]
    print(f"чистый сет: {sum(1 for i in items if i['cls']=='витрина')} витрин / "
          f"{sum(1 for i in items if i['cls']=='поставщик')} поставщиков, "
          f"в работе {len(todo)}")
    for i, it in enumerate(todo, 1):
        text = fetch_text(it["d"])
        out = dict(it)
        if text:
            out.update(features(text))
            res = v.site_llm(text, True, True)
            out["llm_склад"] = res.get("склад")
            out["llm_витрина"] = res.get("витрина")
        else:
            out["err"] = "недоступен"
        with OUT.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(out, ensure_ascii=False) + "\n")
        vit = (out.get("llm_витрина") or ("—",))[0]
        print(f"  {i}/{len(todo)} {it['d']} [{it['cls']}]: llm-витрина={vit}",
              flush=True)
        time.sleep(random.uniform(0.5, 1.0))


def report():
    recs = [json.loads(l) for l in OUT.open(encoding="utf-8")]
    recs = [r for r in recs if "err" not in r]
    vit = [r for r in recs if r["cls"] == "витрина"]
    sup = [r for r in recs if r["cls"] == "поставщик"]
    print(f"записей: {len(recs)} (витрин {len(vit)}, поставщиков {len(sup)})\n")

    def stat(name, fn):
        hv = sum(1 for r in vit if fn(r))
        hs = sum(1 for r in sup if fn(r))
        tot = hv + hs
        prec = hv / tot * 100 if tot else 0
        cov = hv / len(vit) * 100 if vit else 0
        print(f"{name:<46}{hv:>3}/{len(vit):<3} вит  {hs:>3}/{len(sup):<3} пос"
              f"   точность {prec:>3.0f}% | покрытие {cov:>3.0f}%")

    print(f"{'признак':<46}{'витрины':>10}{'поставщики':>12}")
    stat("LLM-витрина ДА", lambda r: (r.get("llm_витрина") or ("",))[0] == "ДА")
    stat("LLM-склад НЕТ", lambda r: (r.get("llm_склад") or ("",))[0] == "НЕТ")
    stat("клейм позиций >= 3000", lambda r: r.get("claimed_positions", 0) >= 3000)
    stat("клейм позиций >= 10000", lambda r: r.get("claimed_positions", 0) >= 10000)
    stat("непрофиль >=2 категорий", lambda r: len(r.get("noncore", [])) >= 2)
    stat("непрофиль: кабель ИЛИ метизы", lambda r: any(x in ("кабель", "метизы") for x in r.get("noncore", [])))
    stat("драгметаллы", lambda r: "драгметаллы" in r.get("noncore", []))
    stat("групп >=5", lambda r: r.get("n_groups", 0) >= 5)
    stat("городов >=8", lambda r: r.get("cities", 0) >= 8)
    stat("г>=5 И городов>=8", lambda r: r.get("n_groups", 0) >= 5 and r.get("cities", 0) >= 8)
    stat("дропшип-маркеры", lambda r: r.get("dropship"))
    stat("нет сильного склад-маркера", lambda r: not r.get("sklad_strong"))
    stat("«ресторан»: г>=5+непроф+нет склада",
         lambda r: r.get("n_groups", 0) >= 5 and r.get("noncore") and not r.get("sklad_strong"))
    stat("клейм>=3000 И нет склада",
         lambda r: r.get("claimed_positions", 0) >= 3000 and not r.get("sklad_strong"))

    print("\nвитрины, которых LLM оправдала (НЕТ/НЕЯСНО):")
    for r in vit:
        lv = (r.get("llm_витрина") or ("",))[0]
        if lv != "ДА":
            print(f"  {r['d']} | {r.get('name','')[:40]} | {lv} | {(r.get('llm_витрина') or ['',''])[1][:60]}")
    print("поставщики, которых LLM осудила (ДА):")
    for r in sup:
        lv = (r.get("llm_витрина") or ("",))[0]
        if lv == "ДА":
            print(f"  {r['d']} | {r.get('name','')[:40]} | {(r.get('llm_витрина') or ['',''])[1][:60]}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        report()
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else None
        collect(n)
