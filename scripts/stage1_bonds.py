# -*- coding: utf-8 -*-
"""
stage1_bonds.py — שלב 1 בפייפליין: אג"ח קונצרני / תעודות חוב / ני"ע מסחריים
בקרנות (סל + נאמנות) מתוך דוחות ק203 שכבר נשלפו ל-reports/.

רץ אוטומטית אחרי כל ריצה של fetch-k203-daily / fetch-k203-history
(ר' .github/workflows/stage1-bonds.yml). אין כאן שום נתון קבוע - הכול נגזר
מהדוחות שבריפו ומרשימת האג"ח של revach (אותם קבצים שמזינים את
https://revach.pages.dev/securities).

לוגיקה:
 1. לכל חברה מנהלת - הדוח הקנוני (canonical_by_period) של התקופה האחרונה שלה.
    חברות שהדוח האחרון שלהן ישן ביותר מ-MAX_STALE_MONTHS חודשים מהתקופה העדכנית
    ביותר בריפו מדולגות (ומדווחות ב-summary).
 2. שורות עם "סוג נכס" ב-BOND_ASSET_TYPES בלבד.
 3. איחוד לפי נייר (מספר מזהה / ISIN): כמה קרנות מחזיקות, שווי כולל.
 4. הצלבה מול revach/data/securities/*:
      site_table.json            - לכל נייר: חברה, ח.פ, היתר עסקה (heter_iska = אפקטיבי,
                                   heter_original = מה שהחברה רשומה), אגח מאושר, פתרון,
                                   רשימת עדה, רשימת HARAV_LEVIN
      ada_bonds_history.json     - האם הנייר נמצא / היה ברשימת עדה (+ first/last seen)
      security_to_corporate.json - ח.פ לנייר שלא ב-site_table
      security_types.json        - סוג הנייר (כשחסר ב-site_table)
 5. סימון כשרויות לכל קרן (revach/data_for_site.json: גלאט הון / עדה חרדית / תשואה כהלכה /
    הרב דביר) ובדיקת התאמה: לכל כשרות+דרגה (KASHRUT_RULES) כל נייר מקבל עמוד fail_<כלל>
    (ריק = עומד בכלל, אחרת סיבת החריגה), וכל קרן מסוכמת ב-funds_kashrut.json.
 6. פלט: data/stage1_bonds/bonds_status.csv|json + funds_kashrut.json + summary.json

הכללים של היתר עסקה / פתרון לא מחושבים כאן מחדש - נלקחים כפי שהם מ-site_table
(מקור אמת אחד = האתר).

משתני סביבה:
  REVACH_DATA_DIR   נתיב מקומי ל-revach/data (לבדיקה). בלי זה - נמשך מ-REVACH_BASE_URL.
  REVACH_BASE_URL   ברירת מחדל https://revach.pages.dev/data
  OUT_DIR           ברירת מחדל data/stage1_bonds
  MAX_STALE_MONTHS  ברירת מחדל 2
"""
import csv
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

try:
    import requests
except ImportError:
    requests = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from k203_asset_types import ASSET_TYPE_NAMES  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIR = os.path.join(REPO_ROOT, "reports")
CANONICAL_PATH = os.path.join(REPO_ROOT, "state", "canonical_by_period.json")
OUT_DIR = os.environ.get("OUT_DIR") or os.path.join(REPO_ROOT, "data", "stage1_bonds")
REVACH_DATA_DIR = os.environ.get("REVACH_DATA_DIR")
REVACH_BASE_URL = (os.environ.get("REVACH_BASE_URL") or "https://revach.pages.dev/data").rstrip("/")
MAX_STALE_MONTHS = int(os.environ.get("MAX_STALE_MONTHS") or 2)

# סוגי נכס בדוח ק203: 10 = אג"ח קונצרני (בסיס), והרשימה שהוגדרה לשלב 1.
# 12/13 (ממשלתי) מחוץ לטווח - לשינוי: עורכים כאן בלבד. שמות הקודים: k203_asset_types.py
BOND_ASSET_TYPES = {"8", "9", "10", "11", "102", "104", "109", "110"}
# כשרות -> (שם עמודה ב-data_for_site.json, דרגות). כל דרגה = תנאי על נייר בודד;
# קרן מתאימה לדרגה רק אם *כל* האג"ח שלה עומדות בתנאי, אחרת - חריגה (+ רשימת הניירות החריגים).
#   גלאט הון:     א = הת"ע "פרטי" + קיים פתרון      ב = הת"ע "פרטי"
#   עדה:          הנייר מופיע/הופיע ברשימת עדה (דרגה אחת)
#   תשואה כהלכה:  א = יש הת"ע (פרטי/כללי) + קיים פתרון   ב = יש הת"ע (פרטי/כללי)
#   הרב דביר:     יש הת"ע (פרטי/כללי) *או* מופיע/הופיע ברשימת עדה - מספיק אחד מהם (דרגה אחת)
# "הת"ע" = heter_iska האפקטיבי של האתר (אחרי כלל "הונפקה לפני האישור").
KASHRUT_RULES = {
    "glatt": {"label": "גלאט הון", "column": "גלאט הון",
              "grades": {"A": 'הת"ע פרטי + קיים פתרון', "B": 'הת"ע פרטי'}},
    "ada": {"label": "עדה חרדית", "column": "עדה חרדית",
            "grades": {"A": "מופיע/הופיע ברשימת עדה"}},
    "tshua": {"label": "תשואה כהלכה", "column": "תשואה כהלכה",
              "grades": {"A": 'הת"ע (פרטי/כללי) + קיים פתרון', "B": 'קיים הת"ע (פרטי/כללי)'}},
    "dvir": {"label": "הרב דביר", "column": "הרב דביר",
             "grades": {"A": 'קיים הת"ע (פרטי/כללי) או מופיע/הופיע ברשימת עדה'}},
}
# קרנות מוחזקות (ETF / קרנות ישראליות): אילו כשרויות מותר שהקרן המוחזקת תהיה מסומנת בהן (held_ok),
# והאם ETF (שלא מסומן בכשרות) מותר (etf_ok). דביר - כל קרן כשרה + ETF.
KASHRUT_RULES["glatt"].update(held_ok=["glatt"], etf_ok=False)
KASHRUT_RULES["ada"].update(held_ok=["glatt", "ada"], etf_ok=True)
KASHRUT_RULES["tshua"].update(held_ok=["glatt", "ada", "tshua"], etf_ok=True)
KASHRUT_RULES["dvir"].update(held_ok=["glatt", "ada", "tshua", "dvir"], etf_ok=True)   # כל קרן כשרה, כולל ETF
HETER_OK = {"פרטי", "כללי"}


def bond_fail_reason(row, kashrut, grade):
    """'' אם הנייר עומד בכלל, אחרת סיבת החריגה."""
    if kashrut == "dvir" and row["ada_ever"] == "כן":
        return ""           # הרב דביר: עדה מספיקה גם בלי סימון הת"ע
    if row["match"] != "site_table":
        return 'הנייר לא ברשימת האג"ח'
    heter = row["heter_effective"]
    if kashrut == "ada":
        return "" if row["ada_ever"] == "כן" else "לא ברשימת עדה"
    need_private = kashrut == "glatt"
    if need_private:
        if heter != "פרטי":
            return f'הת"ע {heter or "אין"} (נדרש פרטי)'
    elif heter not in HETER_OK:
        return f'אין הת"ע ({heter or "אין"})'
    if grade == "A" and kashrut in ("glatt", "tshua") and row["has_solution"] != "כן":
        return "אין פתרון"
    return ""


def rule_keys():
    return [f"{k}_{g}" for k, v in KASHRUT_RULES.items() for g in v["grades"]]


def load_site_funds():
    """{מספר קרן: {שם, מנהל, סוג, כשרויות}} מ-revach/data_for_site.json (פורמט {v,c})."""
    if REVACH_DATA_DIR:
        with open(os.path.join(REVACH_DATA_DIR, "..", "data_for_site.json"), encoding="utf-8") as f:
            rows = json.load(f)
    else:
        url = os.environ.get("REVACH_SITE_URL") or REVACH_BASE_URL.rsplit("/data", 1)[0] + "/data_for_site.json"
        r = requests.get(url, timeout=120, headers={"user-agent": "Mozilla/5.0"})
        r.raise_for_status()
        rows = r.json()
    out = {}
    v = lambda row, k: (row.get(k) or {}).get("v", "").strip()  # noqa: E731
    for row in rows:
        fid = v(row, "מספר קרן")
        if not fid:
            continue
        out[fid] = {
            "name": v(row, "שם קרן"), "manager": v(row, "מנהל קרן"), "kind": v(row, "סוג"),
            "marks": {k: bool(v(row, spec["column"])) for k, spec in KASHRUT_RULES.items()},
            "kosher": v(row, "כשר"), "isin": v(row, "ISIN"),
            "class1": v(row, "סיווג ראשי"), "class2": v(row, "סיווג משני"), "branch": v(row, "ענף"),
        }
    return out


REVACH_FILES = {
    "site": "securities/site_table.json",
    "ada": "securities/ada_bonds_history.json",
    "s2c": "securities/security_to_corporate.json",
    "types": "securities/security_types.json",
}


def log(*a):
    print(*a, file=sys.stderr)
    sys.stderr.flush()


def load_revach(key):
    rel = REVACH_FILES[key]
    if REVACH_DATA_DIR:
        with open(os.path.join(REVACH_DATA_DIR, rel), encoding="utf-8") as f:
            return json.load(f)
    if requests is None:
        raise SystemExit("requests לא מותקן ו-REVACH_DATA_DIR לא הוגדר")
    url = f"{REVACH_BASE_URL}/{rel}"
    last = None
    for attempt in (1, 2, 3):
        try:
            r = requests.get(url, timeout=60, headers={"user-agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * attempt)
    raise SystemExit(f"משיכת {url} נכשלה: {last}")


def months_between(a, b):
    ay, am = (int(x) for x in a.split("-"))
    by, bm = (int(x) for x in b.split("-"))
    return (by - ay) * 12 + (bm - am)


PERIOD = os.environ.get("PERIOD")        # תקופה ספציפית (YYYY-MM) במקום "העדכנית"; ר' build_periods.py


def latest_canonical_reports():
    """{company: (period, report_id)} - הדוח הקנוני של התקופה האחרונה לכל חברה.
    עם PERIOD: רק דוחות של התקופה הזו בדיוק (חברה בלי דוח לתקופה - לא מופיעה)."""
    with open(CANONICAL_PATH, encoding="utf-8") as f:
        canon = json.load(f)
    best = {}
    for key, ent in canon.items():
        company, period = key.rsplit("|", 1)
        if PERIOD:
            if period == PERIOD:
                best[company] = (period, ent["canonical_id"])
        elif company not in best or period > best[company][0]:
            best[company] = (period, ent["canonical_id"])
    if not best:
        raise SystemExit(f"אין דוחות לתקופה {PERIOD}")
    return best


def index_report_files():
    idx = {}
    for cdir in os.listdir(REPORTS_DIR):
        full = os.path.join(REPORTS_DIR, cdir)
        if not os.path.isdir(full):
            continue
        for fn in os.listdir(full):
            if fn.endswith(".json"):
                idx[int(fn.split("_", 1)[0])] = os.path.join(full, fn)
    return idx


def to_float(s):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return 0.0


def collect_holdings():
    best = latest_canonical_reports()
    newest = max(p for p, _ in best.values())
    files = index_report_files()
    papers, funds = {}, {}
    used, skipped = [], []
    for company, (period, rid) in sorted(best.items()):
        if months_between(period, newest) > MAX_STALE_MONTHS:
            skipped.append({"company": company, "latest_period": period})
            continue
        with open(files[rid], encoding="utf-8") as f:
            rep = json.load(f)
        used.append({"company": company, "period": period, "report_id": rid})
        c = rep["columns"]
        i_type, i_name = c.index("סוג נכס"), c.index("שם נכס")
        i_id, i_idt = c.index("מספר מזהה"), c.index("סוג מזהה")
        i_fund, i_val = c.index("מספר קרן"), c.index("שווי בשקלים")
        for r in rep["rows"]:
            if r[i_type] not in BOND_ASSET_TYPES:
                continue
            ident = r[i_id].strip()
            if not ident:
                continue
            key = ident
            p = papers.setdefault(key, {
                "ident": ident, "ident_type": r[i_idt], "name": r[i_name],
                "asset_types": set(), "funds": set(), "managers": set(), "value_ils": 0.0})
            p["asset_types"].add(r[i_type])
            p["funds"].add(r[i_fund])
            fd = funds.setdefault(r[i_fund], {"name": r[c.index("שם קרן")], "manager": company,
                                              "period": period, "bonds": {}})
            fd["bonds"][ident] = fd["bonds"].get(ident, 0.0) + to_float(r[i_val])
            p["managers"].add(company)
            p["value_ils"] += to_float(r[i_val])
    return newest, papers, funds, used, skipped


def main():
    newest, papers, funds, used, skipped = collect_holdings()
    log(f"תקופה עדכנית: {newest}; חברות בשימוש: {len(used)}; דולגו (ישנות): {len(skipped)}; "
        f"ניירות ייחודיים: {len(papers)}")

    site = load_revach("site")["rows"]
    ada = load_revach("ada")
    s2c = load_revach("s2c").get("security_to_corporate", {})
    types = load_revach("types")

    by_id = {str(r["security_id"]): r for r in site}
    by_isin = {r["isin"]: r for r in site if r.get("isin")}
    by_corp = defaultdict(list)
    for r in site:
        if r.get("corporate_no"):
            by_corp[str(r["corporate_no"])].append(r)

    out = []
    for p in papers.values():
        ident = p["ident"]
        row = by_id.get(ident) or by_isin.get(ident)
        match = "site_table" if row else ""
        corp = (row or {}).get("corporate_no") or s2c.get(ident, "")
        corp = str(corp) if corp else ""
        sec_type = (row or {}).get("security_type") or types["by_id"].get(ident) or types["by_isin"].get(ident, "")
        company_name = (row or {}).get("company_name", "")
        company_status = ""
        if row:
            company_status = row.get("heter_original") or row.get("heter_iska") or ""
        elif corp and by_corp.get(corp):
            sib = by_corp[corp][0]
            company_name = sib.get("company_name", "")
            company_status = sib.get("heter_original") or sib.get("heter_iska") or ""
            match = "company_only"
        if not match:
            match = "not_in_securities_list"
        hist = ada.get(str(row["security_id"])) if row else ada.get(ident)
        ada_current = bool(row and row.get("ada_approved") == "כן") or bool(hist and hist.get("currently_listed"))
        ada_ever = ada_current or bool(hist)
        out.append({
            "security_id": ident if p["ident_type"] == "1" else (row or {}).get("security_id", ""),
            "ident": ident,
            "isin": (row or {}).get("isin", ""),
            "name": p["name"],
            "asset_types": ",".join(sorted(p["asset_types"], key=int)),
            "asset_type_names": " / ".join(ASSET_TYPE_NAMES.get(t, t) for t in sorted(p["asset_types"], key=int)),
            "security_type": sec_type,
            "company_name": company_name,
            "corporate_no": corp,
            # א) החברה ברשימה - פרטי / כללי / אין / בעלות גוי (ללא כלל תאריך ההנפקה)
            "company_heter": company_status or "אין",
            # היתר אפקטיבי לנייר (אחרי כלל "הונפקה לפני האישור")
            "heter_effective": (row or {}).get("heter_iska", ""),
            "heter_suffix": (row or {}).get("heter_suffix", ""),
            "heter_basis": (row or {}).get("heter_basis", ""),
            # ב) עדה - כרגע / אי-פעם (ההיסטוריה נאספת מ-2026-09-24)
            "ada_current": "כן" if ada_current else "לא",
            "ada_ever": "כן" if ada_ever else "לא",
            "ada_first_seen": (hist or {}).get("first_seen", ""),
            "ada_last_seen": (hist or {}).get("last_seen", ""),
            "in_hl_list": (row or {}).get("in_hl_list", ""),
            # ג) פתרון
            "has_solution": (row or {}).get("has_solution", ""),
            "solution_text": (row or {}).get("solution_text", ""),
            "agch_approved": (row or {}).get("agch_approved", ""),
            "match": match,
            "funds_count": len(p["funds"]),
            "managers": ",".join(sorted(p["managers"])),
            "total_value_ils": round(p["value_ils"], 2),
        })
    # --- כשרויות: סימון לכל קרן + בדיקת התאמה ---
    site_funds = load_site_funds()
    keys = rule_keys()
    by_ident = {r["ident"]: r for r in out}
    for r in out:
        for k, spec in KASHRUT_RULES.items():
            for g in spec["grades"]:
                r[f"fail_{k}_{g}"] = bond_fail_reason(r, k, g)
        marks = defaultdict(int)
        for fid in papers[r["ident"]]["funds"]:
            for k, on in (site_funds.get(fid, {}).get("marks") or {}).items():
                if on:
                    marks[k] += 1
        # קרנות מסומנות בכל כשרות שמחזיקות את הנייר (לסינון הרשימה המלאה לפי כשרות הקרן)
        r["fund_kashrut"] = ",".join(k for k in KASHRUT_RULES if marks.get(k))
    out.sort(key=lambda r: (-r["total_value_ils"], r["name"]))

    fund_rows = []
    for fid, fd in sorted(funds.items()):
        meta = site_funds.get(fid, {})
        res = {}
        for key in keys:
            fails = [(i, by_ident[i][f"fail_{key.split('_')[0]}_{key.split('_')[1]}"]) for i in fd["bonds"]]
            fails = [(i, why) for i, why in fails if why]
            res[key] = {"fail": len(fails),
                        "fail_value": round(sum(fd["bonds"][i] for i, _ in fails), 2)}
        fund_rows.append({
            "id": fid, "name": meta.get("name") or fd["name"], "manager": meta.get("manager") or fd["manager"],
            "company": fd["manager"], "kind": meta.get("kind", ""), "kosher": meta.get("kosher", ""),
            "in_site": bool(meta), "period": fd["period"],
            "marks": [k for k in KASHRUT_RULES if (meta.get("marks") or {}).get(k)],
            "n_bonds": len(fd["bonds"]), "bonds_value": round(sum(fd["bonds"].values()), 2),
            "bonds": {i: round(v, 2) for i, v in fd["bonds"].items()},
            "res": res,
        })

    os.makedirs(OUT_DIR, exist_ok=True)
    cols = list(out[0].keys()) if out else []
    with open(os.path.join(OUT_DIR, "bonds_status.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(out)
    with open(os.path.join(OUT_DIR, "bonds_status.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    counts = defaultdict(int)
    for r in out:
        counts["match:" + r["match"]] += 1
        counts["company_heter:" + r["company_heter"]] += 1
        counts["ada_ever:" + r["ada_ever"]] += 1
        counts["has_solution:" + (r["has_solution"] or "?")] += 1
    with open(os.path.join(OUT_DIR, "funds_kashrut.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.now(timezone.utc).isoformat(), "newest_period": newest,
                   "rules": {k: {"label": v["label"], "grades": v["grades"]} for k, v in KASHRUT_RULES.items()},
                   "funds": fund_rows}, f, ensure_ascii=False, separators=(",", ":"))
    marked = defaultdict(int)
    for fr in fund_rows:
        for k in fr["marks"]:
            marked[k] += 1
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "newest_period": newest, "asset_types": sorted(BOND_ASSET_TYPES, key=int),
        "papers": len(out), "reports_used": used, "companies_skipped_stale": skipped,
        "counts": dict(sorted(counts.items())),
        "funds_in_reports": len(fund_rows), "funds_marked": dict(marked),
        "funds_not_in_site": sum(1 for fr in fund_rows if not fr["in_site"]),
    }
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    log(f"נכתבו {len(out)} ניירות ל-{os.path.relpath(OUT_DIR, REPO_ROOT)}")


if __name__ == "__main__":
    main()
