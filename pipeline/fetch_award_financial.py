#!/usr/bin/env python3
"""Download USAspending File C (award financial: obligations by award and Treasury
account) for USAID, one zip per fiscal year. The CSVs are read straight from the
zips by build_award_data.py, so nothing is unpacked to disk.

File C ties each award to the Treasury account (and so the appropriation year) that
paid for it, and carries the recipient's name, UEI and location and the award's
place of performance. It feeds the map, the concentration view and recipients by
appropriation year.

Already-downloaded years are skipped; --refresh-recent N re-downloads the last N.
Only the Python standard library is used.

Usage:
    python3 -I fetch_award_financial.py --zips DIR [--last-fy 2026] [--refresh-recent 2]
"""
import argparse
import os
import shutil
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_account_balances import UA, default_last_fy, get_json, log, post  # noqa: E402

FIRST_FY = 2022
AGENCY_CODE = "072"  # USAID
MAX_BYTES = 200 * 1024 * 1024  # a USAID year is under 10 MB compressed


def agency_download_id(code):
    """The download endpoint wants its own agency id, not the toptier code."""
    d = post("/bulk_download/list_agencies/", {"type": "account_agencies"})
    for group in (d.get("agencies") or {}).values():
        for a in group:
            if a.get("toptier_code") == code:
                return a["toptier_agency_id"]
    raise SystemExit(f"agency {code} not found in the download agency list")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zips", required=True)
    ap.add_argument("--last-fy", type=int, default=None)
    ap.add_argument("--refresh-recent", type=int, default=0)
    args = ap.parse_args()
    last_fy = args.last_fy or default_last_fy()
    os.makedirs(args.zips, exist_ok=True)
    agency_id = agency_download_id(AGENCY_CODE)

    jobs = {}
    for fy in range(FIRST_FY, last_fy + 1):
        name = f"USAID_FY{fy}_award_financial"
        if os.path.exists(os.path.join(args.zips, name + ".zip")) and fy <= last_fy - args.refresh_recent:
            continue
        body = {"account_level": "treasury_account", "file_format": "csv",
                "filters": {"agency": str(agency_id), "fy": str(fy), "period": 12,
                            "submission_types": ["award_financial"]}}
        for attempt in range(3):
            try:
                jobs[name] = post("/download/accounts/", body)
                break
            except Exception as e:
                log(f"{name}: request error ({e}), retrying")
                time.sleep(10 * (attempt + 1))
        time.sleep(2)
    log(f"requested {len(jobs)} File C downloads (FY{FIRST_FY}-FY{last_fy})")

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
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=60) as r:
                    size = int(r.headers.get("Content-Length") or 0)
                if size > MAX_BYTES:
                    log(f"{name}: {size / 1e6:.1f} MB is over the limit; not saved")
                    failed.append(name)
                else:
                    tmp = os.path.join(args.zips, name + ".zip.part")
                    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=900) as r, \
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

    if failed:
        log("not downloaded: " + ", ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
