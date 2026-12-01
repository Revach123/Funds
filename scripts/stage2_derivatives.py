# -*- coding: utf-8 -*-
"""
stage2_derivatives.py — שלב 2 בפייפליין: מניות, אג"ח מדינה, אופציות וחוזים עתידיים בקרנות.

רץ אחרי stage1_bonds.py (אותו workflow: .github/workflows/stage1-bonds.yml), על אותם דוחות
קנוניים אחרונים. לכל קרן: האם מחזיקה אופציות / חוזים עתידיים, ובאיזה סיווג נכס-בסיס.

סוגי נכס (ק203):
  אופציות: 6 כתב אופציה, 7 אופציית רכישה, 8 אג"ח אופציה, 14 CALL, 15 PUT
  חוזים עתידיים: 16 אחר, 33 מניות, 34 אג"ח, 35 סחורות, 36 מט"ח
סיווג חוזה עתידי = לפי הקוד עצמו (סמכותי). סיווג אופציה = לפי השם/טיקר (אין שדה נכס-בסיס בדוח):
  מניות · מדד/ETF · מט"ח · אג"ח · סחורות · אחר
  (ר' classify_option - כללים מכניים, אופציה שלא זוהתה = "אחר" ולא נחשבת.)

מניות (STOCK_TYPES) - לכל קרן: סיכום חשיפה (% מנכסי הקרן + שווי) לכל סוג נכס מניות (ללא פירוט ניירות).
חשיפה כוללת לנגזרים - לכל קרן: סכום % חשיפה ושווי לכל סיווג, לכל סוג נגזר (CALL/PUT/כתב/חוזה עתידי)
ולכל סוג נגזר בסך הכול (options_total / futures_total).

פלט (data/stage2_derivatives/):
  derivatives.json   כל פוזיציה: קרן, סוג, שם, סיווג, כיוון (Call/Put/כתב/חוזה), שווי, % חשיפה
  funds_derivatives.json  סיכום לפי קרן: options/futures -> {class: {n, value}} + סימוני כשרות
  summary.json

משתני סביבה: OUT_DIR2 (ברירת מחדל data/stage2_derivatives), + אלה של stage1_bonds.
"""
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage1_bonds as s1  # noqa: E402

OUT_DIR = os.environ.get("OUT_DIR2") or os.path.join(s1.REPO_ROOT, "data", "stage2_derivatives")

OPTION_TYPES = {"6": "כתב אופציה", "7": "אופציית רכישה", "8": 'אג"ח אופציה', "14": "CALL", "15": "PUT"}
FUTURE_TYPES = {"16": "אחר", "33": "מניות", "34": 'אג"ח', "35": "סחורות", "36": 'מט"ח'}

# מניות (חשיפה ישירה): 1 מניה, 3 יחידת השתתפות, 4 יחידת מו"פ, 52 ני"ע של חברה ישראלית
# למו"פ שאינו רשום למסחר. (53 = סך השקעות במו"פ - שורת סיכום, לא נייר - לא נכלל.)
STOCK_TYPES = {"1": "מניה", "3": "יחידת השתתפות", "4": 'יחידת מו"פ', "52": 'ני"ע מו"פ (לא רשום)'}

# אג"ח מדינה: 12 אג"ח מדינה, 13 מלווה קצר מועד (מק"מ), 19 אג"ח מדינה חוץ / ארגון בינ"ל.
# תת-סוג לפי שם הנייר (אין שדה סוג בדוח): שחר = שקלית, גליל = צמודה, גילון = משתנה.
GOV_TYPES = {"12", "13", "19"}


def classify_gov(code, name):
    n = (name or "").strip()
    if code == "13":
        return 'מק"מ / מלווה קצר מועד'
    if code == "19":
        u = n.upper()
        if "TREAS" in u or u.startswith("T ") or "TSY" in u:
            return 'ממשלת ארה"ב (חוץ)'
        return "ממשלה/ארגון חוץ - אחר"
    if "שקלי" in n:
        return "שחר (שקלית)"
    if "צמוד" in n:
        return "גליל (צמודה)"
    if "משתנה" in n:
        return "גילון (משתנה)"
    if "גלובל" in n or "STATE OF ISRAEL" in n.upper():
        return "גלובלית (ישראל, מט\"ח)"
    return "חוץ / אחר" if re.search(r"[A-Za-z]{3}", n) else "אחר"


CLS_STOCK, CLS_INDEX, CLS_FX = "מניות", "מדד/ETF", 'מט"ח'
CLS_BOND, CLS_COMM, CLS_OTHER = 'אג"ח', "סחורות", "אחר"

# מדדים (לא ETF) שנסחרים כאופציה בבלומברג בפורמט "XXX US dd/mm/yy C123"
INDEX_TICKERS = {"SPX", "SPXW", "NDX", "NDXP", "RUT", "RUTW", "VIX", "XSP", "NKY", "SX5E", "DJX",
                 "OEX", "MXEF", "MXEA", "HSI", "KOSPI2", "TWSE"}

P_US = re.compile(r"^([A-Z][A-Z0-9.]{0,6})(?:-US|\s+US)?\s+\d{1,2}/\d{1,2}/\d{2,4}\s+[CP]", re.I)
P_FX_HE = re.compile(r"^[CP]?(?:דלר|אירו|יורו|דולר)")
P_MAOF_INDEX = re.compile(r"^ת[CP]?[\d.]+M\d+-35")                   # ת"א 35 (מעו"ף)
P_MAOF_SHARE = re.compile(r"^ת?[CP][\d.]+M\d+-(.+)$")                # מעו"ף על מניה - סיומת עברית
P_MONTHLY = re.compile(r"^(?:\*?פע\s*)?[CP]\s+[\d.]+\s+[A-Z]{3}", re.I)   # "C 004280 OCT" - אופציית מדד חודשית
P_FUT_OPT = re.compile(r"^([0-9A-Z]{1,6}?)[FGHJKMNQUVXZ]\d([CP])\d?\s+\d+(?:\.\d+)?(?:\s+INDEX)?$", re.I)  # על E-mini


def load_etf_tickers():
    """טיקרים של קרנות נסחרות בארה"ב (revach/data/funds_us/fund_class.json, listed=True).
    כשל בטעינה לא עוצר את הריצה: אופציות על ETF יסווגו כ'מניות' ויסומן ב-summary."""
    try:
        if s1.REVACH_DATA_DIR:
            with open(os.path.join(s1.REVACH_DATA_DIR, "funds_us", "fund_class.json"), encoding="utf-8") as f:
                d = json.load(f)
        else:
            r = s1.requests.get(s1.REVACH_BASE_URL + "/funds_us/fund_class.json", timeout=180,
                                headers={"user-agent": "Mozilla/5.0"})
            r.raise_for_status()
            d = r.json()
        return {v["ticker"].upper() for v in d.values() if v.get("listed") and v.get("ticker")}, True
    except Exception as e:  # noqa: BLE001
        s1.log(f"אזהרה: טעינת רשימת ETF אמריקאיים נכשלה ({e}) - אופציות ETF יסווגו כמניות")
        return set(), False


def classify_option(code, name, ticker, etf_tickers):
    """-> (סיווג נכס-בסיס, תת-סוג/טיקר בסיס)."""
    n = (name or "").strip()
    t = (ticker or "").strip()
    if code in ("6", "7"):
        return CLS_STOCK, "כתב אופציה"
    if code == "8":
        return CLS_BOND, 'אג"ח אופציה'
    if P_FX_HE.match(n):
        return CLS_FX, "דולר/שקל"
    if P_MAOF_INDEX.match(n):
        return CLS_INDEX, 'ת"א 35'
    m = P_MAOF_SHARE.match(n)
    if m:
        return CLS_STOCK, "מעו\"ף: " + m.group(1)
    if P_MONTHLY.match(n):
        return CLS_INDEX, "מדד ישראלי (חודשית)"
    if P_FUT_OPT.match(n):
        return CLS_INDEX, "אופציה על חוזה E-mini"
    m = P_US.match(n)
    if m:
        tk = m.group(1).upper()
        if tk in INDEX_TICKERS:
            return CLS_INDEX, tk
        if tk in etf_tickers:
            return CLS_INDEX, tk + " (ETF)"
        return CLS_STOCK, tk
    tl = t.lower()
    if tl.endswith("curncy"):
        return CLS_FX, t
    if tl.endswith("comdty"):
        return CLS_COMM, t
    if tl.endswith("index"):
        return CLS_INDEX, t
    return CLS_OTHER, ""


def main():
    etf_tickers, etf_ok = load_etf_tickers()
    site_funds = s1.load_site_funds()
    best = s1.latest_canonical_reports()
    newest = max(p for p, _ in best.values())
    files = s1.index_report_files()

    positions = []
    gov = defaultdict(lambda: defaultdict(lambda: {"n": 0, "value": 0.0, "pct": 0.0}))
    stocks = defaultdict(lambda: defaultdict(lambda: {"n": 0, "value": 0.0, "pct": 0.0}))
    for company, (period, rid) in sorted(best.items()):
        if s1.months_between(period, newest) > s1.MAX_STALE_MONTHS:
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        c = rep["columns"]
        i_type, i_name, i_id = c.index("סוג נכס"), c.index("שם נכס"), c.index("מספר מזהה")
        i_fund, i_fname = c.index("מספר קרן"), c.index("שם קרן")
        i_val, i_pct, i_tk = c.index("שווי בשקלים"), next(i for i, x in enumerate(c) if "חשיפה" in x and "כמות" not in x), c.index("TICKER")
        i_qty = c.index("כמות")
        for r in rep["rows"]:
            code = r[i_type]
            if code in GOV_TYPES:
                g = gov[r[i_fund]][classify_gov(code, r[i_name])]
                g["n"] += 1
                g["value"] += s1.to_float(r[i_val])
                g["pct"] += s1.to_float(r[i_pct])
                continue
            if code in STOCK_TYPES:
                st = stocks[r[i_fund]][code]
                st["n"] += 1
                st["value"] += s1.to_float(r[i_val])
                st["pct"] += s1.to_float(r[i_pct])
                continue
            if code in OPTION_TYPES:
                kind = "option"
                cls, under = classify_option(code, r[i_name], r[i_tk], etf_tickers)
                kind_he = OPTION_TYPES[code]
            elif code in FUTURE_TYPES:
                kind, cls, under, kind_he = "future", FUTURE_TYPES[code], "", "חוזה עתידי"
            else:
                continue
            qty = s1.to_float(r[i_qty])
            positions.append({
                "fund": r[i_fund], "fund_name": r[i_fname], "company": company, "kind": kind,
                "code": code, "type_name": kind_he, "name": r[i_name], "ident": r[i_id],
                "cls": cls, "underlying": under,
                "side": "short" if qty < 0 else "long",
                "value_ils": round(s1.to_float(r[i_val]), 2), "pct": s1.to_float(r[i_pct]),
            })

    def new_slot():
        return {"n": 0, "value": 0.0, "pct": 0.0}

    def add(slot, p):
        slot["n"] += 1
        slot["value"] += p["value_ils"]
        slot["pct"] += p["pct"]

    per_fund = {}
    for p in positions:
        fd = per_fund.setdefault(p["fund"], {
            "options": defaultdict(new_slot), "futures": defaultdict(new_slot),
            "by_type": defaultdict(new_slot), "opt_total": new_slot(), "fut_total": new_slot()})
        kind = "options" if p["kind"] == "option" else "futures"
        add(fd[kind][p["cls"]], p)
        add(fd["by_type"][p["type_name"]], p)          # CALL / PUT / כתב אופציה / חוזה עתידי
        add(fd["opt_total" if p["kind"] == "option" else "fut_total"], p)

    def rnd(slot):
        return {"n": slot["n"], "value": round(slot["value"], 2), "pct": round(slot["pct"], 4)}

    # כל הקרנות שבדוחות (גם בלי נגזרים) - כדי שהדף יוכל להציג "אין"
    fund_rows = []
    all_funds = {}
    for company, (period, rid) in best.items():
        if s1.months_between(period, newest) > s1.MAX_STALE_MONTHS:
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        c = rep["columns"]
        i_fund, i_fname = c.index("מספר קרן"), c.index("שם קרן")
        for r in rep["rows"]:
            all_funds.setdefault(r[i_fund], (r[i_fname], company))
    for fid, (fname, company) in sorted(all_funds.items()):
        meta = site_funds.get(fid, {})
        d = per_fund.get(fid, {"options": {}, "futures": {}, "by_type": {},
                               "opt_total": new_slot(), "fut_total": new_slot()})
        sk = stocks.get(fid, {})
        gv = gov.get(fid, {})
        fund_rows.append({
            "id": fid, "name": meta.get("name") or fname, "manager": meta.get("manager") or company,
            "kind": meta.get("kind", ""),
            "marks": [k for k in s1.KASHRUT_RULES if (meta.get("marks") or {}).get(k)],
            "stocks": {c: {"name": STOCK_TYPES[c], **rnd(v)} for c, v in sk.items()},
            "stocks_total": rnd({k: sum(v[k] for v in sk.values()) for k in ("n", "value", "pct")}) if sk else rnd(new_slot()),
            "gov": {k: rnd(v) for k, v in gv.items()},
            "gov_total": rnd({k: sum(v[k] for v in gv.values()) for k in ("n", "value", "pct")}) if gv else rnd(new_slot()),
            "options": {k: rnd(v) for k, v in d["options"].items()},
            "futures": {k: rnd(v) for k, v in d["futures"].items()},
            "by_type": {k: rnd(v) for k, v in d["by_type"].items()},
            "options_total": rnd(d["opt_total"]), "futures_total": rnd(d["fut_total"]),
            "has_options": bool(d["options"]), "has_futures": bool(d["futures"]),
        })

    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with open(os.path.join(OUT_DIR, "derivatives.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "newest_period": newest, "positions": positions},
                  f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(OUT_DIR, "funds_derivatives.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "newest_period": newest, "funds": fund_rows},
                  f, ensure_ascii=False, separators=(",", ":"))
    by_cls = defaultdict(int)
    for p in positions:
        by_cls[f"{p['kind']}:{p['cls']}"] += 1
    summary = {
        "generated_at": stamp, "newest_period": newest, "positions": len(positions),
        "funds_total": len(fund_rows),
        "funds_with_options": sum(1 for r in fund_rows if r["has_options"]),
        "funds_with_futures": sum(1 for r in fund_rows if r["has_futures"]),
        "funds_with_gov": sum(1 for r in fund_rows if r["gov"]),
        "funds_with_stocks": sum(1 for r in fund_rows if r["stocks"]),
        "positions_by_class": dict(sorted(by_cls.items())),
        "us_etf_list_loaded": etf_ok,
    }
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    s1.log(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
