#!/usr/bin/env python3
"""Build appropriation-year ("vintage") balances over time for the river chart,
from USAspending File A account-balance downloads (Treasury-account level).

Feed it every period-level download (monthly P02-P12 where agencies report
monthly, quarterly Q1-Q4 before that). File A values are cumulative for the
fiscal year as of each reporting period, so the unobligated balance at each
reporting date reflects only money actually recorded by then: continuing-
resolution amounts, full-year appropriations when enacted, supplementals when
passed. No arrival date is assumed.

Scope matches the Sankey: subfunction 151 plus the Economic Support Fund
(federal account 072-1037).

Output per vintage (first year of availability, "X" = no-year money) and
reporting date: unobligated balance split into unexpired and expired accounts,
plus budgetary resources and obligations to date. Year-end extras: inferred
cancellations (expired accounts in their fifth expired year).

Scopes: "all", plus one per owning agency (the agency that manages the account,
which is how the flow chart groups accounts). Also year-end balances per
federal account and appropriation year, for filtering the movement table.

Usage:
    python3 -I build_vintages.py --csv-dir DIR --out ../site/data/vintages.json
"""
import argparse
import csv
import glob
import json
import os
import re
import time

SUBFUNCTION = "International development and humanitarian assistance"
ESF = "072-1037"
OLDEST = 2016
FIRST_ACCOUNT_FY = 2022  # year-end account detail for the flow chart's years
# values[i] for each vintage and reporting point, in this order (whole dollars)
FIELDS = ("open", "expired", "tbr", "obligated", "cancelled", "rows")
# per account and appropriation year at each year end, in this order
ACCOUNT_FIELDS = ("tbr", "obligated", "unobligated", "outlays")


def num(x):
    try:
        return float(x or 0)
    except ValueError:
        return 0.0


def period_month(sp):
    """'FY2024P05' -> (2024, 5); 'FY2019Q2' -> (2019, 6). Month 1 = October."""
    m = re.match(r"FY(\d{4})(P|Q)(\d+)", sp)
    fy, kind, n = int(m.group(1)), m.group(2), int(m.group(3))
    return fy, (n if kind == "P" else n * 3)



def cents(x):
    """Round money to the cent so re-runs with identical data write identical files."""
    if isinstance(x, float):
        return round(x, 2)
    if isinstance(x, dict):
        return {k: cents(v) for k, v in x.items()}
    if isinstance(x, list):
        return [cents(v) for v in x]
    return x

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True, action="append")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    # one file per reporting point; a file may mix P and Q rows in transition years,
    # so the reporting point is the file's latest submission period
    files = []
    for d in args.csv_dir:
        files += glob.glob(os.path.join(d, "**", "*.csv"), recursive=True)
    snapshots = {}
    for path in files:
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = [r for r in csv.DictReader(f)
                    if r["budget_subfunction"] == SUBFUNCTION or r["federal_account_symbol"] == ESF]
        if not rows:
            continue
        fy, month = max(period_month(r["submission_period"]) for r in rows)
        snapshots[(fy, month)] = rows
    keys = sorted(snapshots)

    out = {"generated": time.strftime("%Y-%m-%d"),
           "source": "USAspending.gov File A account balances by reporting period (Treasury account level)",
           "fields": list(FIELDS), "account_fields": list(ACCOUNT_FIELDS),
           "points": [{"fy": fy, "m": m} for fy, m in keys], "scopes": {}, "accounts": {}}
    owners = sorted({r["owning_agency_name"] for rows in snapshots.values() for r in rows})
    scopes = {"all": lambda r: True}
    for name in owners:
        scopes[name] = (lambda n: lambda r: r["owning_agency_name"] == n)(name)
    for scope, keep in scopes.items():
        series = {}
        for i, (fy, month) in enumerate(keys):
            for r in snapshots[(fy, month)]:
                if not keep(r):
                    continue
                if r["availability_type_code"] == "X" or not r["beginning_period_of_availability"]:
                    v, expired, closing = "X", False, False
                else:
                    b = int(r["beginning_period_of_availability"])
                    e = int(r["ending_period_of_availability"] or b)
                    v = str(b) if b >= OLDEST else "old"
                    expired, closing = e < fy, (e + 5 == fy and month == 12)
                arr = series.setdefault(v, [None] * len(keys))
                if arr[i] is None:
                    arr[i] = dict.fromkeys(FIELDS, 0.0)
                m = arr[i]
                unob = num(r["unobligated_balance"])
                m["expired" if expired else "open"] += unob
                m["tbr"] += num(r["total_budgetary_resources"])
                m["obligated"] += num(r["obligations_incurred"])
                m["rows"] += 1
                if closing:
                    m["cancelled"] += unob
        vint = []
        for v, arr in series.items():
            label = ("No-year money" if v == "X" else
                     f"FY{OLDEST - 1} & older money" if v == "old" else f"FY{v} money")
            vint.append({"key": v, "label": label,
                         "values": [None if a is None else [round(a[k]) for k in FIELDS] for a in arr]})
        vint.sort(key=lambda s: (s["key"] != "X", s["key"] == "old", s["key"]))
        out["scopes"][scope] = vint

    # year-end balances per federal account and appropriation year (absolute year, no grouping)
    for fy, month in keys:
        if month != 12 or fy < FIRST_ACCOUNT_FY:
            continue
        accts = out["accounts"].setdefault(str(fy), {})
        for r in snapshots[(fy, month)]:
            b = r["beginning_period_of_availability"]
            v = "X" if r["availability_type_code"] == "X" or not b else str(int(b))
            cell = accts.setdefault(r["federal_account_symbol"], {}).setdefault(v, [0.0] * len(ACCOUNT_FIELDS))
            for j, col in enumerate(("total_budgetary_resources", "obligations_incurred",
                                     "unobligated_balance", "gross_outlay_amount")):
                cell[j] += num(r[col])
        for a in accts.values():
            for v in a:
                a[v] = [round(x) for x in a[v]]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(cents(out), f, separators=(",", ":"))
    print(f"wrote {args.out}: {len(keys)} reporting points from FY{keys[0][0]} to FY{keys[-1][0]}")


if __name__ == "__main__":
    main()
