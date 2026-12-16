#!/usr/bin/env python3
"""Download USAspending File A (account balances, Treasury-account level,
budget function 150) for every reporting period, and unzip the CSVs.

Reporting points requested:
  FY2017-FY2021: quarters 1-4 (many agencies reported only quarterly)
  FY2022 on:     periods 2-12 (monthly; October is reported with November)

Already-downloaded files are skipped, so re-runs only fetch what's missing.
Use --refresh-recent N to re-download the last N fiscal years, which
agencies may still revise.

Only the Python standard library is used.

Usage:
    python3 -I fetch_account_balances.py --zips DIR --csv DIR [--last-fy 2026] [--refresh-recent 2]
"""
import argparse
import datetime
import json
import os
import shutil
import sys
import time
import urllib.request
import zipfile

API = "https://api.usaspending.gov/api/v2"
UA = {"User-Agent": "foreign-aid-flows/0.1 (research)"}
MAX_BYTES = 50 * 1024 * 1024  # these files are ~0.05 MB; anything huge is unexpected
FIRST_FY = 2017
FIRST_MONTHLY_FY = 2022


def log(m):
    print(m, file=sys.stderr, flush=True)


def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(),
                                 headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
        return json.load(r)


def default_last_fy(today=None):
    """Latest fiscal year whose full-year (period 12) data is likely published.
    A fiscal year ends Sep 30; USAspending publishes period 12 around mid-November."""
    today = today or datetime.date.today()
    current_fy = today.year + (1 if today.month >= 10 else 0)
    return current_fy - 2 if today.month in (10, 11) else current_fy - 1


def wanted_points(last_fy):
    pts = []
    for fy in range(FIRST_FY, last_fy + 1):
        if fy < FIRST_MONTHLY_FY:
            pts += [(fy, "quarter", q) for q in (1, 2, 3, 4)]
        else:
            pts += [(fy, "period", p) for p in range(2, 13)]
    return pts


def name_for(fy, kind, n):
    return f"FY{fy}_{'Q' if kind == 'quarter' else 'P'}{n:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zips", required=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--last-fy", type=int, default=None)
    ap.add_argument("--refresh-recent", type=int, default=0)
    args = ap.parse_args()
    last_fy = args.last_fy or default_last_fy()
    os.makedirs(args.zips, exist_ok=True)
    os.makedirs(args.csv, exist_ok=True)

    jobs = {}
    for fy, kind, n in wanted_points(last_fy):
        name = name_for(fy, kind, n)
        dest = os.path.join(args.zips, name + ".zip")
        if os.path.exists(dest) and fy <= last_fy - args.refresh_recent:
            continue
        body = {"account_level": "treasury_account", "file_format": "csv",
                "filters": {"budget_function": "150", "submission_types": ["account_balances"],
                            "fy": str(fy), kind: n}}
        for attempt in range(3):
            try:
                jobs[name] = post("/download/accounts/", body)
                break
            except Exception as e:
                log(f"{name}: request error ({e}), retrying")
                time.sleep(10 * (attempt + 1))
        time.sleep(1)
    log(f"requested {len(jobs)} downloads (through FY{last_fy})")

    pending, failed = set(jobs), []
    deadline = time.time() + 120 * 60
    while pending and time.time() < deadline:
        for name in sorted(pending):
            try:
                s = get_json(jobs[name]["status_url"])
            except Exception as e:
                log(f"{name}: status error ({e})")
                continue
            if s.get("status") == "finished":
                url = s["file_url"]
                head = urllib.request.Request(url, headers=UA, method="HEAD")
                with urllib.request.urlopen(head, timeout=60) as r:
                    size = int(r.headers.get("Content-Length") or 0)
                if size > MAX_BYTES:
                    log(f"{name}: {size / 1e6:.1f} MB is over the limit; not saved")
                    failed.append(name)
                else:
                    tmp = os.path.join(args.zips, name + ".zip.part")
                    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600) as r, \
                            open(tmp, "wb") as f:
                        shutil.copyfileobj(r, f)
                    os.replace(tmp, os.path.join(args.zips, name + ".zip"))
                    log(f"{name}: saved {size / 1e6:.2f} MB")
                pending.discard(name)
            elif s.get("status") == "failed":
                log(f"{name}: generation failed ({s.get('message')})")
                failed.append(name)
                pending.discard(name)
        if pending:
            time.sleep(15)
    failed += sorted(pending)

    # unzip every archive into its own folder; only .csv members, no paths
    for z in sorted(os.listdir(args.zips)):
        if not z.endswith(".zip"):
            continue
        target = os.path.join(args.csv, z[:-4])
        shutil.rmtree(target, ignore_errors=True)
        os.makedirs(target)
        with zipfile.ZipFile(os.path.join(args.zips, z)) as zf:
            for member in zf.infolist():
                base = os.path.basename(member.filename)
                if not base.endswith(".csv") or member.file_size > 200 * 1024 * 1024:
                    continue
                with zf.open(member) as src, open(os.path.join(target, base), "wb") as dst:
                    shutil.copyfileobj(src, dst)

    if failed:
        log("not downloaded: " + ", ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
