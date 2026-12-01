# -*- coding: utf-8 -*-
"""
stage4_securities.py — שלב 4: טבלת ניירות הערך (לא קרנות) שמזינה את הדף "ניתוח קרנות".

שורה לכל נייר (סוג נכס + מזהה) שמוחזק בקרן כלשהי בדוחות האחרונים, לכל הקבוצות:
  bonds (אג"ח קונצרני/תעודות חוב/ני"ע מסחריים/להמרה), gov (אג"ח מדינה), stocks (מניות, יחידות
  השתתפות, מו"פ), etf, ilfunds (קרנות ישראליות), options, futures.

לכל נייר:
  d     - פרטי הנייר מהדוח (שדות ברמת הנייר בלבד - לא כמות/שווי של קרן ספציפית)
  agg   - לכל סקופ (all / glatt / ada / tshua / dvir): [מס' קרנות, שווי כולל בש"ח, סכום % חשיפה]
          הסקופ = רק קרנות המסומנות באותה כשרות. אופציות/חוזים: סכום החשיפה לפוזיציה מכל הקרנות.
  b     - לאג"ח: חברה, הת"ע (פרטי/כללי/אין), עדה, פתרון, ו-fail (סיבת חריגה לכל כשרות+דרגה) - מ-stage1
  cls   - סיווג: אופציה/חוזה/אג"ח מדינה (classify_* משלב 2)
  fund  - לקרן מוחזקת: שם, מנהל, סוג, סיווג ראשי/משני, וסימוני הכשרות שלה (מ-data_for_site)

פלט: data/stage4_securities/<group>.json (נטען לפי דרישה בדף) + index.json (ספירות).
דורש שה-stage1 כבר רץ (קורא את bonds_status.json מ-STAGE1_DIR, ברירת מחדל data/stage1_bonds).
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage1_bonds as s1  # noqa: E402
import stage2_derivatives as s2  # noqa: E402
import stage3_funds as s3  # noqa: E402
from k203_asset_types import ASSET_TYPE_NAMES  # noqa: E402

OUT_DIR = os.environ.get("OUT_DIR4") or os.path.join(s1.REPO_ROOT, "data", "stage4_securities")
STAGE1_DIR = os.environ.get("STAGE1_DIR") or os.path.join(s1.REPO_ROOT, "data", "stage1_bonds")

GROUPS = {
    "bonds": {"label": 'אג"ח קונצרני', "codes": {"8", "9", "10", "11", "102", "104", "109", "110"}},
    "gov": {"label": 'אג"ח מדינה', "codes": {"12", "13", "19"}},
    "stocks": {"label": "מניות", "codes": set(s2.STOCK_TYPES)},
    "etf": {"label": "ETF", "codes": set(s3.GROUPS["etf"]["types"])},
    "ilfunds": {"label": "קרנות ישראליות", "codes": set(s3.GROUPS["ilfunds"]["types"])},
    "options": {"label": "אופציות", "codes": {"6", "7", "14", "15"}},
    "futures": {"label": "חוזים עתידיים", "codes": set(s2.FUTURE_TYPES)},
    # שאר סוגי הנכס (שורות 2xx-4xx בדוח הן נתוני קרן/התחייבויות, לא ניירות - לא נכללות; 53 = שורת סיכום)
    "swaps": {"label": "עסקאות החלף", "codes": {"42", "45", "47", "49", "54", "55"}},
    "fxspot": {"label": 'אקדמה וספוט מט"ח', "codes": {"38", "56"}},
    "deposits": {"label": "פיקדונות", "codes": {"100", "101", "103", "105"}},
    "collateral": {"label": "בטחונות וריפו", "codes": {"111", "112"}},
    "other": {"label": "לא נסחרים ואחר", "codes": {"5", "22", "24", "57", "58", "99"}},
}
GROUPS["ilfunds"]["codes"] -= {"54", "55"}      # החלפה בקרן כשרה/מקבילה - מוצגת תחת "עסקאות החלף"
CODE_GROUP = {c: g for g, spec in GROUPS.items() for c in spec["codes"]}
SCOPES = ["all"] + list(s1.KASHRUT_RULES)
# שדות ברמת הנייר (נלקחים מהשורה הראשונה שבה הנייר מופיע)
DETAIL_COLS = ["TICKER", "מחיר", "סוג מחיר", "מקום מסחר", "שוק מסחר", "מטבע", "שער מטבע",
               "דרגת אגח", "קוד מדרגת", "לפי מדיניות", "תאריך דוח", "סוג מזהה"]


UCITS_PREFIX = {"IE", "LU", "DE", "FR", "NL", "GB", "CH", "SE", "FI", "DK", "NO", "ES", "IT", "AT", "BE"}


def load_sec_map():
    """ISIN -> סיווג הקרן לפי SEC (revach/data/funds_us: fund_class.json + fund_series.json, מ-s1-s5 של
    pipeline הקרנות האמריקאיות): structure (OEF / UIT / Closed-End), vehicle (ETF / MUTUAL_FUND /
    ETP_NON_1940 / ETN / CLOSED_END_FUND / ...), style, is_index. מטמון בקובץ זמני (העבודה בריצת build_periods
    רצה כמה פעמים באותו job ואין סיבה למשוך 28MB בכל פעם)."""
    cache = os.path.join(os.environ.get("TMPDIR") or "/tmp", "sec_isin_map.json")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f), True
    try:
        def get(name):
            if s1.REVACH_DATA_DIR:
                with open(os.path.join(s1.REVACH_DATA_DIR, "funds_us", name), encoding="utf-8") as f:
                    return json.load(f)
            r = s1.requests.get(s1.REVACH_BASE_URL + "/funds_us/" + name, timeout=300, headers={"user-agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.json()
        classes, series = get("fund_class.json"), get("fund_series.json")
        m = {}
        for c in classes.values():
            isin = c.get("isin")
            if not isin:
                continue
            ser = series.get(c.get("fund_key")) or {}
            ent = {"structure": ser.get("structure"), "vehicle": ser.get("vehicle"), "style": ser.get("style"),
                   "is_index": ser.get("is_index"), "is_etf": ser.get("is_etf"), "segment": ser.get("segment"),
                   "fund_name": ser.get("name") or c.get("name"), "ticker": c.get("ticker"),
                   "fund_key": c.get("fund_key"), "source": "SEC"}
            if isin not in m or (c.get("listed") and not m[isin].get("_listed")):
                ent["_listed"] = bool(c.get("listed"))
                m[isin] = ent
        for ent in m.values():
            ent.pop("_listed", None)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, separators=(",", ":"))
        return m, True
    except Exception as e:  # noqa: BLE001
        s1.log(f"אזהרה: טעינת סיווג SEC נכשלה ({e}) - ללא סיווג UIT/OEF/MUTUAL")
        return {}, False


def classify_us(ident, sec_map):
    """סיווג קרן חוץ לפי ISIN: SEC (קרנות אמריקאיות) / UCITS לפי קידומת / לא ידוע."""
    if ident in sec_map:
        return dict(sec_map[ident])
    pre = ident[:2]
    if pre == "US" or pre == "CA":
        return {"structure": None, "vehicle": None, "source": "לא נמצא ב-SEC"}
    if pre in UCITS_PREFIX:
        return {"structure": "UCITS", "vehicle": None, "source": "קידומת ISIN (אירופה)"}
    return {"structure": None, "vehicle": None, "source": "חוץ - לא ידוע"}


def main():
    sec_map, sec_ok = load_sec_map()
    etf_tickers, etf_ok = s2.load_etf_tickers()
    site_funds = s1.load_site_funds()
    by_isin = {m["isin"]: m for m in site_funds.values() if m.get("isin")}
    with open(os.path.join(STAGE1_DIR, "bonds_status.json"), encoding="utf-8") as f:
        bonds = {b["ident"]: b for b in json.load(f)}
    fail_keys = [f"{k}_{g}" for k, v in s1.KASHRUT_RULES.items() for g in v["grades"]]

    best = s1.latest_canonical_reports()
    newest = max(p for p, _ in best.values())
    files = s1.index_report_files()
    secs = {}
    for company, (period, rid) in sorted(best.items()):
        if s1.months_between(period, newest) > s1.MAX_STALE_MONTHS:
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        c = rep["columns"]
        ix = {name: c.index(name) for name in DETAIL_COLS if name in c}
        i_type, i_name, i_id, i_idt = (c.index(x) for x in ("סוג נכס", "שם נכס", "מספר מזהה", "סוג מזהה"))
        i_fund, i_val, i_qty = c.index("מספר קרן"), c.index("שווי בשקלים"), c.index("כמות")
        i_pct = next(i for i, x in enumerate(c) if "חשיפה" in x and "כמות" not in x)
        for r in rep["rows"]:
            code = r[i_type]
            grp = CODE_GROUP.get(code)
            if not grp:
                continue
            ident = r[i_id].strip()
            key = (code, ident or r[i_name])
            sec = secs.get(key)
            if sec is None:
                sec = secs[key] = {
                    "g": grp, "c": code, "ct": ASSET_TYPE_NAMES.get(code, code), "n": r[i_name], "id": ident,
                    "d": {k: r[i] for k, i in ix.items() if r[i] not in ("", "0", "0.00")},
                    "agg": {sc: [0, 0.0, 0.0] for sc in SCOPES}, "_funds": {sc: set() for sc in SCOPES}}
                if grp == "options":
                    sec["cls"], sec["under"] = s2.classify_option(code, r[i_name], r[ix["TICKER"]] if "TICKER" in ix else "", etf_tickers)
                elif grp == "futures":
                    sec["cls"] = s2.FUTURE_TYPES[code]
                elif grp == "gov":
                    sec["cls"] = s2.classify_gov(code, r[i_name])
            fid = r[i_fund]
            val, pct = s1.to_float(r[i_val]), s1.to_float(r[i_pct])
            marks = [k for k in s1.KASHRUT_RULES if (site_funds.get(fid, {}).get("marks") or {}).get(k)]
            for sc in ["all"] + marks:
                a = sec["agg"][sc]
                if fid not in sec["_funds"][sc]:
                    sec["_funds"][sc].add(fid)
                    a[0] += 1
                a[1] += val
                a[2] += pct

    index = {}
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    for grp in GROUPS:
        rows = []
        for sec in secs.values():
            if sec["g"] != grp:
                continue
            sec.pop("_funds")
            sec["agg"] = {sc: [a[0], round(a[1], 2), round(a[2], 4)] for sc, a in sec["agg"].items() if a[0]}
            if grp == "bonds":
                b = bonds.get(sec["id"])
                if b:
                    sec["b"] = {k: b.get(k, "") for k in (
                        "company_name", "corporate_no", "security_type", "match", "company_heter", "heter_effective",
                        "heter_suffix", "ada_current", "ada_ever", "ada_first_seen", "in_hl_list",
                        "has_solution", "solution_text", "agch_approved", "isin")}
                    sec["b"]["fail"] = {k: b[f"fail_{k}"] for k in fail_keys if b.get(f"fail_{k}")}
            if grp in ("etf", "ilfunds"):
                meta = (site_funds.get(sec["id"]) if sec["d"].get("סוג מזהה") == "1" else by_isin.get(sec["id"]))
                sec["fund"] = ({"found": True, "name": meta["name"], "manager": meta["manager"], "kind": meta["kind"],
                                "class1": meta["class1"], "class2": meta["class2"], "branch": meta["branch"],
                                "marks": [k for k in s1.KASHRUT_RULES if meta["marks"].get(k)]}
                               if meta else {"found": False, "marks": []})
            if grp in ("etf", "ilfunds") and sec["d"].get("סוג מזהה") == "2" and sec["id"]:
                sec["us"] = classify_us(sec["id"], sec_map)
            rows.append(sec)
        rows.sort(key=lambda x: -x["agg"].get("all", [0, 0, 0])[1])
        with open(os.path.join(OUT_DIR, f"{grp}.json"), "w", encoding="utf-8") as f:
            json.dump({"generated_at": stamp, "newest_period": newest, "rows": rows}, f,
                      ensure_ascii=False, separators=(",", ":"))
        index[grp] = {"label": GROUPS[grp]["label"], "count": len(rows)}
    with open(os.path.join(OUT_DIR, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "newest_period": newest, "groups": index,
                   "rules": {k: {"label": v["label"], "grades": v["grades"], "held_ok": v["held_ok"], "etf_ok": v["etf_ok"]}
                  for k, v in s1.KASHRUT_RULES.items()},
                   "funds_by_kashrut": {k: sum(1 for m in site_funds.values() if m["marks"].get(k)) for k in s1.KASHRUT_RULES},
                   "us_etf_list_loaded": etf_ok, "sec_map_loaded": sec_ok}, f, ensure_ascii=False, indent=1)
    s1.log(json.dumps(index, ensure_ascii=False))


if __name__ == "__main__":
    main()
