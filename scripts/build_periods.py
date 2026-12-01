# -*- coding: utf-8 -*-
"""
build_periods.py — בניית נתוני "חודשים קודמים" לדפי ניתוח קרנות / נתוני קרנות.

ברירת המחדל (שורש data/stage4_securities, data/stage5_fund_summary) = הנתונים העדכניים
(stage1..5 הרגילים). כאן בונים עותקים לחודשים קודמים - תחת <dir>/<YYYY-MM>/ - ו-data/periods.json
(רשימת התקופות שהדפים מציגים בבורר).

לכל תקופה: רק הדוחות הקנוניים של אותו חודש (PERIOD=YYYY-MM ב-stage1_bonds.latest_canonical_reports).
סימוני כשרות והת"ע/עדה/פתרון הם לפי המצב בזמן הבנייה (אין היסטוריה שלהם) - הדפים מציינים זאת.

תקופה נבנית מחדש רק אם חסרה או אם קבוצת הדוחות הקנוניים שלה השתנתה (תיקון מאוחר) - כדי שהיסטוריה
לא תיכתב מחדש בכל ריצה ולא תנפח את הריפו.

משתני סביבה: HISTORY_MONTHS (ברירת מחדל 12), DATA_ROOT (ברירת מחדל data/), + אלה של stage1_bonds.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage1_bonds as s1  # noqa: E402

HISTORY_MONTHS = int(os.environ.get("HISTORY_MONTHS") or 12)
DATA_ROOT = os.environ.get("DATA_ROOT") or os.path.join(s1.REPO_ROOT, "data")
SCRIPTS = os.path.dirname(os.path.abspath(__file__))
MIN_COMPANIES = 5       # חודש עם פחות חברות מדווחות נחשב חלקי ולא מוצג


def log(*a):
    print(*a, file=sys.stderr)
    sys.stderr.flush()


def run(script, env_extra):
    env = {**os.environ, **env_extra}
    r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script)], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        log(r.stdout[-500:], r.stderr[-1500:])
        raise SystemExit(f"{script} נכשל לתקופה {env_extra.get('PERIOD')}")


def main():
    with open(s1.CANONICAL_PATH, encoding="utf-8") as f:
        canon = json.load(f)
    by_period = {}
    for key, ent in canon.items():
        company, period = key.rsplit("|", 1)
        by_period.setdefault(period, []).append(ent["canonical_id"])
    periods = sorted(p for p, ids in by_period.items() if len(ids) >= MIN_COMPANIES)
    newest = max(by_period)           # העדכנית (שורש הנתונים) - לא נבנית כאן
    hist = [p for p in periods if p < newest][-HISTORY_MONTHS:]

    man_path = os.path.join(DATA_ROOT, "periods.json")
    old = {}
    if os.path.exists(man_path):
        with open(man_path, encoding="utf-8") as f:
            old = {x["period"]: x for x in json.load(f).get("periods", [])}

    entries = []
    for p in sorted(hist, reverse=True):
        h = hashlib.sha1(",".join(map(str, sorted(by_period[p]))).encode()).hexdigest()[:12]
        d4 = os.path.join(DATA_ROOT, "stage4_securities", p)
        d5 = os.path.join(DATA_ROOT, "stage5_fund_summary", p)
        if old.get(p, {}).get("ids_hash") == h and os.path.isdir(d4) and os.path.isdir(d5):
            entries.append(old[p])
            continue
        log(f"בונה תקופה {p} ...")
        tmp = tempfile.mkdtemp(prefix="stage1_")
        try:
            env = {"PERIOD": p, "OUT_DIR": tmp, "STAGE1_DIR": tmp}
            run("stage1_bonds.py", env)
            for d in (d4, d5):
                shutil.rmtree(d, ignore_errors=True)
            run("stage4_securities.py", {**env, "OUT_DIR4": d4})
            run("stage5_fund_summary.py", {**env, "OUT_DIR5": d5})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        entries.append({"period": p, "ids_hash": h, "built_at": datetime.now(timezone.utc).isoformat(),
                        "companies": len(by_period[p])})
    # תקופות שיצאו מהחלון - מוחקים כדי לא לצבור נפח
    keep = {e["period"] for e in entries}
    for sub in ("stage4_securities", "stage5_fund_summary"):
        base = os.path.join(DATA_ROOT, sub)
        if os.path.isdir(base):
            for name in os.listdir(base):
                if len(name) == 7 and name[4] == "-" and name not in keep:
                    shutil.rmtree(os.path.join(base, name), ignore_errors=True)
    os.makedirs(DATA_ROOT, exist_ok=True)
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.now(timezone.utc).isoformat(), "latest": newest, "periods": entries},
                  f, ensure_ascii=False, indent=1)
    log(f"periods.json: עדכנית={newest}, היסטוריה={[e['period'] for e in entries]}")


if __name__ == "__main__":
    main()
