# -*- coding: utf-8 -*-
"""
stage5_fund_summary.py — שלב 5: סיכום לפי קרן (שורה לקרן, עמודה לסוג חשיפה) - מחליף את גיליון האקסל.

כל ערך = סכום "% חשיפה" (% מנכסי הקרן) של כל השורות בדוח מסוג הנכס/ים של העמודה.
מיפוי העמודות (COLUMNS) לקודי סוג נכס ב-k203_asset_types.py - לשינוי עורכים רק כאן.
עמודות מחושבות: סך קונצרני, סך גידור, וחלוקת האג"ח (קונצרני/להמרה/מסחרי/תעודות חוב) לפי הת"ע:
  עם הת"ע (פרטי/כללי) · בלי הת"ע · לא ברשימת האג"ח של האתר (אג"ח זרות ועוד) - מ-stage1 (bonds_status.json).
"שאר" = כל סוגי הנכס שלא מופו לעמודה (נשמרים לפי קוד ב-codes), כדי שהסכום יהיה ניתן לבדיקה.
בנוסף לכל קרן: שווי נכסי הקרן (300), דמי ניהול משתנים בש"ח (331), מח"מ (325), סימוני כשרות, וסיווג.
פלט: data/stage5_fund_summary/funds.json (+ summary.json). דורש שה-stage1 כבר רץ (STAGE1_DIR).
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage1_bonds as s1  # noqa: E402
from k203_asset_types import ASSET_TYPE_NAMES  # noqa: E402

OUT_DIR = os.environ.get("OUT_DIR5") or os.path.join(s1.REPO_ROOT, "data", "stage5_fund_summary")
STAGE1_DIR = os.environ.get("STAGE1_DIR") or os.path.join(s1.REPO_ROOT, "data", "stage1_bonds")

# (מפתח, כותרת, קודי נכס)
COLUMNS = [
    ("gov", 'אג"ח מדינה', {"12", "13"}),
    ("gov_foreign", 'אג"ח ממשלה זרה', {"19"}),
    ("stock", "מניה", {"1"}),
    ("participation", "יחידת השתתפות", {"3"}),
    ("rnd", "מחקר ופיתוח", {"4", "52"}),
    ("swap_stocks", "החלף מניות", {"45"}),
    ("fut_stocks", "חוזים מניות", {"33"}),
    ("convertible", 'אג"ח להמרה', {"9"}),
    ("corp", 'אג"ח קונצרני', {"10", "8"}),
    ("commercial", 'ני"ע מסחרי', {"11"}),
    ("debt_cert", "תעודות חוב", {"102", "104", "109", "110"}),
    ("corp_total", "סך קונצרני", None),                     # מחושב
    ("options", "אופציות", {"6", "7", "14", "15"}),
    ("heter", "היתר עסקה (אג\"ח עם הת\"ע)", None),          # מחושב
    ("no_heter", 'אג"ח בלי הת"ע', None),                     # מחושב
    ("unlisted", 'אג"ח לא ברשימת האתר', None),               # מחושב
    ("index_funds", "קרנות מחקות", {"50"}),
    ("other_funds", "קרנות אחרות", {"17", "18", "21", "23"}),
    ("etf_stocks", "ETF מניות", {"43"}),
    ("etf_bonds", "ETF אגחים", {"44"}),
    ("etf_other", "ETF אחר", {"20", "51"}),
    ("fut_fx", 'חוזים מט"ח', {"36"}),
    ("forward_fx", 'אקדמה מט"ח', {"38"}),
    ("spot_fx", 'SPOT מט"ח', {"56"}),
    ("hedge_total", "סך גידור", None),                      # מחושב
    ("collateral", "COLLATERAL", {"111"}),
]
BOND_CODES = {"8", "9", "10", "11", "102", "104", "109", "110"}
CORP_PARTS = ["convertible", "corp", "commercial", "debt_cert"]
MAPPED = set().union(*[c[2] for c in COLUMNS if c[2]])
# קודים שמוצגים בעמודות ה"שאר" (לא ממופים לעמודה) - 2xx-4xx הם נתוני קרן/התחייבויות ולא חשיפה
FUND_LEVEL = {"300", "301", "325", "331"}


def main():
    site = s1.load_site_funds()
    with open(os.path.join(STAGE1_DIR, "bonds_status.json"), encoding="utf-8") as f:
        bonds = {b["ident"]: b for b in json.load(f)}
    try:
        with open(os.path.join(STAGE1_DIR, "funds_kashrut.json"), encoding="utf-8") as f:
            kfunds = {x["id"]: x for x in json.load(f)["funds"]}
    except OSError:
        kfunds = {}

    best = s1.latest_canonical_reports()
    newest = max(p for p, _ in best.values())
    files = s1.index_report_files()
    per = {}
    for company, (period, rid) in sorted(best.items()):
        if s1.months_between(period, newest) > s1.MAX_STALE_MONTHS:
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        c = rep["columns"]
        i_type, i_id = c.index("סוג נכס"), c.index("מספר מזהה")
        i_fund, i_fname, i_val = c.index("מספר קרן"), c.index("שם קרן"), c.index("שווי בשקלים")
        i_pct = next(i for i, x in enumerate(c) if "חשיפה" in x and "כמות" not in x)
        for r in rep["rows"]:
            fid, code = r[i_fund], r[i_type]
            d = per.setdefault(fid, {"name": r[i_fname], "company": company, "period": period,
                                      "codes": defaultdict(float), "fund": {}, "heter": defaultdict(float)})
            if code in FUND_LEVEL:
                d["fund"][code] = s1.to_float(r[i_val])
                continue
            if code.startswith(("2", "3", "4")) and len(code) == 3:
                continue                     # נתוני קרן/התחייבויות
            pct = s1.to_float(r[i_pct])
            d["codes"][code] += pct
            if code in BOND_CODES:
                b = bonds.get(r[i_id].strip())
                if b is None or b["match"] != "site_table":
                    d["heter"]["unlisted"] += pct
                elif b["heter_effective"] in s1.HETER_OK:
                    d["heter"]["heter"] += pct
                else:
                    d["heter"]["no_heter"] += pct

    rows = []
    for fid, d in sorted(per.items()):
        meta = site.get(fid, {})
        v = {}
        for key, _, codes in COLUMNS:
            if codes:
                v[key] = round(sum(d["codes"].get(cd, 0.0) for cd in codes), 4)
        v["corp_total"] = round(sum(v[k] for k in CORP_PARTS), 4)
        v["heter"] = round(d["heter"]["heter"], 4)
        v["no_heter"] = round(d["heter"]["no_heter"], 4)
        v["unlisted"] = round(d["heter"]["unlisted"], 4)
        v["hedge_total"] = round(v["fut_fx"] + v["forward_fx"] + v["spot_fx"], 4)
        rest = {cd: round(p, 4) for cd, p in d["codes"].items() if cd not in MAPPED and abs(p) > 1e-9}
        k = kfunds.get(fid)
        rows.append({
            "id": fid, "name": meta.get("name") or d["name"], "manager": meta.get("manager") or d["company"],
            "kind": meta.get("kind", ""), "class1": meta.get("class1", ""), "class2": meta.get("class2", ""),
            "marks": [m for m in s1.KASHRUT_RULES if (meta.get("marks") or {}).get(m)],
            "period": d["period"], "nav": round(d["fund"].get("300", 0.0), 2),
            "var_fee": round(d["fund"].get("331", 0.0), 2), "duration": d["fund"].get("325", 0.0),
            "v": v, "rest": rest, "rest_total": round(sum(rest.values()), 4),
            "total": round(sum(d["codes"].values()), 4),
            "kash_fail": ({kk: (round(100 * x["fail_value"] / k["bonds_value"], 2) if k["bonds_value"] else 0.0)
                           for kk, x in k["res"].items()} if k else {}),
        })

    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with open(os.path.join(OUT_DIR, "funds.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "newest_period": newest,
                   "columns": [{"key": k, "label": lbl, "calc": codes is None} for k, lbl, codes in COLUMNS],
                   "rest_names": {cd: ASSET_TYPE_NAMES.get(cd, cd) for r in rows for cd in r["rest"]},
                   "rules": {k: {"label": x["label"], "grades": x["grades"]} for k, x in s1.KASHRUT_RULES.items()},
                   "funds": rows}, f, ensure_ascii=False, separators=(",", ":"))
    summary = {"generated_at": stamp, "newest_period": newest, "funds": len(rows),
               "avg_total_pct": round(sum(r["total"] for r in rows) / max(1, len(rows)), 2),
               "funds_with_unmapped": sum(1 for r in rows if r["rest"])}
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    s1.log(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
