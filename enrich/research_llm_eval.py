# -*- coding: utf-8 -*-
"""Замер F4: точность LLM-витрины на размеченной выборке (research_sites.jsonl).

Для каждого сайта выборки: fetch текста → site_llm (склад+витрина) →
сверка вердикта ВИТРИНА с меткой мастер-базы. Резюм в research_llm.jsonl.

Запуск:  py -3 research_llm_eval.py [N]   — обработать ещё N (по умолч. все)
         py -3 research_llm_eval.py report — confusion matrix
"""
import json, random, sys, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import voronka as v
from research_perekup_sites import fetch_text

SRC = HERE / "research_sites.jsonl"
OUT = HERE / "research_llm.jsonl"


def collect(n_batch=None):
    recs = [json.loads(l) for l in SRC.open(encoding="utf-8")]
    done = set()
    if OUT.exists():
        for line in OUT.open(encoding="utf-8"):
            try:
                done.add(json.loads(line)["d"])
            except Exception:
                pass
    todo = [r for r in recs if r["d"] not in done]
    if n_batch:
        todo = todo[:n_batch]
    print(f"в работе {len(todo)} (готово {len(done)})")
    for i, r in enumerate(todo, 1):
        text = fetch_text(r["d"])
        res = v.site_llm(text, True, True) if text else {}
        out = {"d": r["d"], "verdict": r["verdict"], "name": r.get("name", ""),
               "склад": res.get("склад"), "витрина": res.get("витрина")}
        with OUT.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(out, ensure_ascii=False) + "\n")
        vit = (res.get("витрина") or ("—", ""))[0]
        print(f"  {i}/{len(todo)} {r['d']}: витрина={vit} (метка {r['verdict']})",
              flush=True)
        time.sleep(random.uniform(0.5, 1.0))


def report():
    recs = [json.loads(l) for l in OUT.open(encoding="utf-8")]
    tp = fp = tn = fn = none_v = 0
    fps, fns = [], []
    for r in recs:
        llm = (r.get("витрина") or (None,))[0]
        actual = r["verdict"] == "перекуп?"
        if llm == "ДА":
            if actual: tp += 1
            else: fp += 1; fps.append(r)
        elif llm == "НЕТ":
            if actual: fn += 1; fns.append(r)
            else: tn += 1
        else:
            none_v += 1
    n = tp + fp + tn + fn
    print(f"\nзаписей: {len(recs)}, неясно/нет вердикта: {none_v}")
    print(f"ВИТРИНА=ДА: точность {tp}/{tp+fp} = {(tp/(tp+fp)*100) if tp+fp else 0:.0f}%")
    print(f"полнота по перекупам: {tp}/{tp+fn} = {(tp/(tp+fn)*100) if tp+fn else 0:.0f}%"
          f" (ещё {none_v} без вердикта)")
    print(f"общая аккуратность (без неясных): {(tp+tn)}/{n} = {(tp+tn)/n*100 if n else 0:.0f}%")
    print("\nложные срабатывания (поставщик, а LLM сказала витрина):")
    for r in fps:
        print(f"  {r['d']} | {r.get('name','')[:40]} | {(r.get('витрина') or ['',''])[1][:60]}")
    print("пропущенные (перекуп, а LLM сказала НЕТ):")
    for r in fns:
        print(f"  {r['d']} | {r.get('name','')[:40]} | {(r.get('витрина') or ['',''])[1][:60]}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        report()
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else None
        collect(n)
