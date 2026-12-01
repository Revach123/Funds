# -*- coding: utf-8 -*-
"""
stage3_funds.py — שלב 3 בפייפליין: קרנות שמוחזקות בתוך קרנות (ETF זרים + קרנות ישראליות),
עם סימון כשרות לכל קרן מוחזקת.

רץ אחרי שלבים 1-2 (אותו workflow), על אותם דוחות קנוניים אחרונים.

סוגי נכס (ק203):
  ETF:            20 קרן אינדקס נסחרת - אחר · 43 ETF מניות · 44 ETF אג"ח
  קרנות ישראליות: 17 קרן נאמנות פתוחה · 18 קרן נאמנות סגורה · 21 קרן גידור · 23 אגד קרנות גידור ·
                  50 קרן מחקה פתוחה · 51 קרן סל · 54 החלפה בקרן כשרה · 55 החלפה בקרן מקבילה
  (הקבוצה נקבעת לפי הקוד; קרן עם מזהה ISIN זר בקוד 17/18 נשארת בקבוצת "קרנות ישראליות" לפי הקוד.)

סימון כשרות לקרן מוחזקת (revach/data_for_site.json - אותה טבלה כמו בשלב 1):
  מזהה מסוג 1 (מספר קרן/נייר בבורסה) -> לפי "מספר קרן";   מזהה מסוג 2 (ISIN) -> לפי עמודת ISIN.
  קרן שלא נמצאה = לא ידועה (found=false), כשרות ריקה.

בדיקת התאמה (הנחה): קרן מסומנת בכשרות X - כל קרן שהיא מחזיקה צריכה להיות מסומנת באותה כשרות;
  מחזיקה בקרן שלא מסומנת = חריגה. לכל כשרות של המחזיקה נשמר: כמה קרנות מוחזקות לא מסומנות ואחוז החשיפה שלהן.

פלט (data/stage3_funds/): funds_in_funds.json (סיכום לפי קרן מחזיקה), holdings.json (כל החזקה), summary.json
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage1_bonds as s1  # noqa: E402

OUT_DIR = os.environ.get("OUT_DIR3") or os.path.join(s1.REPO_ROOT, "data", "stage3_funds")

GROUPS = {
    "etf": {"label": "ETF", "types": {"20": "קרן אינדקס נסחרת - אחר", "43": "ETF מניות", "44": 'ETF אג"ח'}},
    "ilfunds": {"label": "קרנות ישראליות", "types": {
        "17": "קרן נאמנות פתוחה", "18": "קרן נאמנות סגורה", "21": "קרן גידור", "23": "אגד קרנות גידור",
        "50": "קרן מחקה פתוחה", "51": "קרן סל", "54": "החלפה בקרן כשרה", "55": "החלפה בקרן מקבילה"}},
}
CODE_GROUP = {c: g for g, spec in GROUPS.items() for c in spec["types"]}
CODE_NAME = {c: n for spec in GROUPS.values() for c, n in spec["types"].items()}


def new_slot():
    return {"n": 0, "value": 0.0, "pct": 0.0}


def rnd(x):
    return {"n": x["n"], "value": round(x["value"], 2), "pct": round(x["pct"], 4)}


def main():
    site_funds = s1.load_site_funds()
    by_isin = {m["isin"]: (fid, m) for fid, m in site_funds.items() if m.get("isin")}
    best = s1.latest_canonical_reports()
    newest = max(p for p, _ in best.values())
    files = s1.index_report_files()

    holdings = []
    holders = {}
    for company, (period, rid) in sorted(best.items()):
        if s1.months_between(period, newest) > s1.MAX_STALE_MONTHS:
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        c = rep["columns"]
        i_type, i_name, i_id, i_idt = (c.index(x) for x in ("סוג נכס", "שם נכס", "מספר מזהה", "סוג מזהה"))
        i_fund, i_fname, i_val = c.index("מספר קרן"), c.index("שם קרן"), c.index("שווי בשקלים")
        i_pct = next(i for i, x in enumerate(c) if "חשיפה" in x and "כמות" not in x)
        for r in rep["rows"]:
            holders.setdefault(r[i_fund], (r[i_fname], company))
            code = r[i_type]
            if code not in CODE_GROUP:
                continue
            ident = r[i_id].strip()
            meta = None
            if r[i_idt] == "1":
                meta = site_funds.get(ident)
            elif r[i_idt] == "2" and ident in by_isin:
                meta = by_isin[ident][1]
            holdings.append({
                "fund": r[i_fund], "group": CODE_GROUP[code], "code": code, "type_name": CODE_NAME[code],
                "ident": ident, "name": r[i_name],
                "found": bool(meta), "held_name": (meta or {}).get("name", ""),
                "held_manager": (meta or {}).get("manager", ""), "held_kind": (meta or {}).get("kind", ""),
                "held_marks": [k for k in s1.KASHRUT_RULES if (meta or {}).get("marks", {}).get(k)],
                "value_ils": round(s1.to_float(r[i_val]), 2), "pct": s1.to_float(r[i_pct]),
            })

    per = {}
    for h in holdings:
        d = per.setdefault(h["fund"], {g: defaultdict(new_slot) for g in GROUPS})
        d.setdefault("_tot", {g: new_slot() for g in GROUPS})
        d.setdefault("_chk", defaultdict(lambda: {"held": 0, "unmarked": 0, "unmarked_pct": 0.0, "unmarked_value": 0.0}))
        for slot in (d[h["group"]][h["type_name"]], d["_tot"][h["group"]]):
            slot["n"] += 1
            slot["value"] += h["value_ils"]
            slot["pct"] += h["pct"]
        meta = site_funds.get(h["fund"], {})
        for k in (meta.get("marks") or {}):
            if meta["marks"][k]:
                chk = d["_chk"][k]
                chk["held"] += 1
                if k not in h["held_marks"]:
                    chk["unmarked"] += 1
                    chk["unmarked_pct"] += h["pct"]
                    chk["unmarked_value"] += h["value_ils"]

    rows = []
    for fid, (fname, company) in sorted(holders.items()):
        meta = site_funds.get(fid, {})
        d = per.get(fid)
        row = {"id": fid, "name": meta.get("name") or fname, "manager": meta.get("manager") or company,
               "kind": meta.get("kind", ""),
               "marks": [k for k in s1.KASHRUT_RULES if (meta.get("marks") or {}).get(k)]}
        for g in GROUPS:
            row[g] = {k: rnd(v) for k, v in (d[g] if d else {}).items()}
            row[g + "_total"] = rnd(d["_tot"][g]) if d else rnd(new_slot())
        row["check"] = {k: {"held": v["held"], "unmarked": v["unmarked"],
                            "unmarked_pct": round(v["unmarked_pct"], 4),
                            "unmarked_value": round(v["unmarked_value"], 2)}
                        for k, v in (d["_chk"].items() if d else [])}
        rows.append(row)

    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with open(os.path.join(OUT_DIR, "funds_in_funds.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "newest_period": newest,
                   "groups": {g: v["label"] for g, v in GROUPS.items()}, "funds": rows},
                  f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(OUT_DIR, "holdings.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "holdings": holdings}, f, ensure_ascii=False, separators=(",", ":"))
    by_g = defaultdict(lambda: [0, 0])
    for h in holdings:
        by_g[h["group"]][0] += 1
        by_g[h["group"]][1] += h["found"]
    summary = {"generated_at": stamp, "newest_period": newest, "holdings": len(holdings),
               "by_group_total_and_found": {g: v for g, v in by_g.items()},
               "holders_with_etf": sum(1 for r in rows if r["etf"]),
               "holders_with_ilfunds": sum(1 for r in rows if r["ilfunds"])}
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    s1.log(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
