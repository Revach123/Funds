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
 5. פלט: data/stage1_bonds/bonds_status.csv|json + summary.json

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

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIR = os.path.join(REPO_ROOT, "reports")
CANONICAL_PATH = os.path.join(REPO_ROOT, "state", "canonical_by_period.json")
OUT_DIR = os.environ.get("OUT_DIR") or os.path.join(REPO_ROOT, "data", "stage1_bonds")
REVACH_DATA_DIR = os.environ.get("REVACH_DATA_DIR")
REVACH_BASE_URL = (os.environ.get("REVACH_BASE_URL") or "https://revach.pages.dev/data").rstrip("/")
MAX_STALE_MONTHS = int(os.environ.get("MAX_STALE_MONTHS") or 2)

# סוגי נכס בדוח ק203: 10 = אג"ח קונצרני (בסיס), והרשימה שהוגדרה לשלב 1.
# 9 (אג"ח להמרה) ו-12/13 (ממשלתי) מחוץ לטווח - לשינוי: עורכים כאן בלבד.
BOND_ASSET_TYPES = {"8", "10", "11", "102", "104", "109", "110"}
ASSET_TYPE_NAMES = {
    "8": "סוג נכס 8", "10": 'אג"ח קונצרני', "11": 'ני"ע מסחריים',
    "102": "סוג נכס 102 (נעמ)", "104": "סוג נכס 104 (נעמ)",
    "109": "סוג נכס 109 (נעמ)", "110": "סוג נכס 110",
}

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


def latest_canonical_reports():
    """{company: (period, report_id)} - הדוח הקנוני של התקופה האחרונה לכל חברה."""
    with open(CANONICAL_PATH, encoding="utf-8") as f:
        canon = json.load(f)
    best = {}
    for key, ent in canon.items():
        company, period = key.rsplit("|", 1)
        if company not in best or period > best[company][0]:
            best[company] = (period, ent["canonical_id"])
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
    papers = {}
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
            p["managers"].add(company)
            p["value_ils"] += to_float(r[i_val])
    return newest, papers, used, skipped


def main():
    newest, papers, used, skipped = collect_holdings()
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
            "asset_type_names": " / ".join(ASSET_TYPE_NAMES[t] for t in sorted(p["asset_types"], key=int)),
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
    out.sort(key=lambda r: (-r["total_value_ils"], r["name"]))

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
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "newest_period": newest, "asset_types": sorted(BOND_ASSET_TYPES, key=int),
        "papers": len(out), "reports_used": used, "companies_skipped_stale": skipped,
        "counts": dict(sorted(counts.items())),
    }
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    log(f"נכתבו {len(out)} ניירות ל-{os.path.relpath(OUT_DIR, REPO_ROOT)}")


if __name__ == "__main__":
    main()
