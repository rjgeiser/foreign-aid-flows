#!/usr/bin/env python3
"""Summarize USAID File C (award financial) into one small file per fiscal year.

For each year, awards-FY.json holds:
  accounts    federal account numbers referenced below
  recipients  [name, uei, type, recipient country, recipient state, profile id]
  flows       [recipient index, account index, appropriation year key, net obligations]
  pop         [place-of-performance state, appropriation year key, net obligations]
              (U.S. places only; key "X" = no-year money)
  countries   {"rec"|"pop": [[country, appropriation year key, net obligations]]}
  by_country  [place-of-performance country, recipient index, appropriation year key, net obligations]
              for work done outside the U.S. (who received the money spent in each country)
  country_awards {place-of-performance country: [largest awards there]}, each
              [award id, description, recipient index, award type, {appropriation year key: amount}, total, url]
  unlinked    {account: obligations an agency reported without linking an award}
  placeholders {name: {"count": awards, "total": dollars, "awards": [largest awards]}}
              for recipients that aren't named in the public data

Recipient type comes from the recipient's USAspending profile (see recipient_type in
build_data.py) for recipients whose profile was looked up; others are "unclassified",
and placeholder names are "not_named".

Only the Python standard library is used. Read CSVs with python3 -I.

Usage:
    python3 -I build_award_data.py --zips DIR --flows flows.json --out-dir DIR
"""
import argparse
import collections
import csv
import io
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_data import cents, is_undisclosed  # noqa: E402

TOP_AWARDS = 150  # largest awards kept per placeholder grouping per year
TOP_COUNTRY_AWARDS = 10  # largest awards kept per place-of-performance country per year
US = {"USA", "UNITED STATES", "UNITED STATES OF AMERICA"}
STATE_CODES = dict(zip(
    ["ALABAMA", "ALASKA", "ARIZONA", "ARKANSAS", "CALIFORNIA", "COLORADO", "CONNECTICUT", "DELAWARE",
     "DISTRICT OF COLUMBIA", "FLORIDA", "GEORGIA", "HAWAII", "IDAHO", "ILLINOIS", "INDIANA", "IOWA", "KANSAS",
     "KENTUCKY", "LOUISIANA", "MAINE", "MARYLAND", "MASSACHUSETTS", "MICHIGAN", "MINNESOTA", "MISSISSIPPI",
     "MISSOURI", "MONTANA", "NEBRASKA", "NEVADA", "NEW HAMPSHIRE", "NEW JERSEY", "NEW MEXICO", "NEW YORK",
     "NORTH CAROLINA", "NORTH DAKOTA", "OHIO", "OKLAHOMA", "OREGON", "PENNSYLVANIA", "RHODE ISLAND",
     "SOUTH CAROLINA", "SOUTH DAKOTA", "TENNESSEE", "TEXAS", "UTAH", "VERMONT", "VIRGINIA", "WASHINGTON",
     "WEST VIRGINIA", "WISCONSIN", "WYOMING", "PUERTO RICO", "GUAM", "VIRGIN ISLANDS", "AMERICAN SAMOA",
     "NORTHERN MARIANA ISLANDS", "MULTI-STATE"],
    ["AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
     "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
     "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR", "GU", "VI",
     "AS", "MP", "MULTI"]))


def state_code(value):
    v = (value or "").strip().upper()
    return v if len(v) == 2 else STATE_CODES.get(v, v)


def award_url(permalink):
    """File C's permalinks point at a development host; keep only the award path."""
    i = (permalink or "").find("/award/")
    return "https://www.usaspending.gov" + permalink[i:] if i >= 0 else ""


def log(m):
    print(m, file=sys.stderr, flush=True)



def vkey(row):
    if (row.get("availability_type_code") or "").upper() == "X" or not row.get("beginning_period_of_availability"):
        return "X"
    return row["beginning_period_of_availability"].strip()[:4]  # "2021-01-01" or "2021"


def csv_members(zip_dir, fy):
    """(member name, open text stream) for each CSV in the year's zip, without unpacking."""
    path = os.path.join(zip_dir, f"USAID_FY{fy}_award_financial.zip")
    if not os.path.exists(path):
        return
    with zipfile.ZipFile(path) as zf:
        for m in zf.infolist():
            name = os.path.basename(m.filename)
            if name.endswith(".csv"):
                with zf.open(m) as raw:
                    yield name, io.TextIOWrapper(raw, encoding="utf-8", newline="")


def build_year(zip_dir, fy, profiles):
    if not os.path.exists(os.path.join(zip_dir, f"USAID_FY{fy}_award_financial.zip")):
        return None
    csv.field_size_limit(10 ** 9)
    accts, recs = {}, {}
    flows = collections.Counter()
    pop = collections.Counter()
    countries = {"rec": collections.Counter(), "pop": collections.Counter()}
    unlinked = collections.Counter()
    ph_awards = collections.defaultdict(lambda: collections.defaultdict(lambda: {"amount": 0.0}))
    by_country = collections.Counter()
    c_awards = collections.defaultdict(lambda: collections.defaultdict(lambda: {"amount": 0.0, "by_v": collections.Counter()}))
    rows = 0
    for fname, fh in csv_members(zip_dir, fy):
        is_unlinked = "_Unlinked_" in fname
        for r in csv.DictReader(fh):
            rows += 1
            amt = float(r.get("transaction_obligated_amount") or 0)
            if not amt:
                continue
            acct = r["federal_account_symbol"]
            if is_unlinked:
                unlinked[acct] += amt
                continue
            k = vkey(r)
            ai = accts.setdefault(acct, len(accts))
            name = (r.get("recipient_name") or r.get("recipient_name_raw") or "").strip() or "Blank Recipient"  # as the USAspending API names it
            uei = (r.get("recipient_uei") or "").strip()
            placeholder = is_undisclosed(name)
            rkey = name.upper() if placeholder or not uei else uei
            rc = (r.get("recipient_country") or "").strip().upper()
            rs = state_code(r.get("recipient_state")) if rc in US else ""
            if rkey not in recs:
                p = profiles.get(uei) if uei and not placeholder else None
                recs[rkey] = {"i": len(recs), "name": name, "uei": None if placeholder else (uei or None),
                              "type": "not_named" if placeholder else (p["type"] if p else "unclassified"),
                              "places": collections.Counter(), "rid": p["rid"] if p else None}
            rec = recs[rkey]
            rec["places"][(rc, rs)] += abs(amt)
            flows[(rec["i"], ai, k)] += amt
            pc = (r.get("primary_place_of_performance_country") or "").strip().upper()
            ps = state_code(r.get("primary_place_of_performance_state"))
            countries["rec"][(rc or "UNKNOWN", k)] += amt
            countries["pop"][(pc or "UNKNOWN", k)] += amt
            if pc in US and ps:
                pop[(ps, k)] += amt
            akey = r.get("award_unique_key") or r.get("award_id_piid") or r.get("award_id_fain") or ""
            if pc and pc not in US:
                by_country[(pc, rec["i"], k)] += amt
                a = c_awards[pc][akey]
                a["amount"] += amt
                a["by_v"][k] += amt
                if "desc" not in a:
                    a.update(desc=(r.get("prime_award_base_transaction_description") or "")[:120], ri=rec["i"],
                             type=r.get("award_type") or "",
                             id=r.get("award_id_piid") or r.get("award_id_fain") or r.get("award_id_uri") or "",
                             url=award_url(r.get("usaspending_permalink")))
            if placeholder:
                a = ph_awards[name.upper()][akey]
                a["amount"] += amt
                if "desc" not in a:
                    a.update(desc=(r.get("prime_award_base_transaction_description") or "")[:160],
                             country=pc, state=ps, type=r.get("award_type") or "", acct=acct, v=k,
                             id=r.get("award_id_piid") or r.get("award_id_fain") or r.get("award_id_uri") or "",
                             url=award_url(r.get("usaspending_permalink")))
    # each recipient gets its most common location
    rlist = [None] * len(recs)
    for rec in recs.values():
        (rc, rs), _ = rec["places"].most_common(1)[0]
        rlist[rec["i"]] = [rec["name"], rec["uei"], rec["type"], rc or "UNKNOWN", rs, rec["rid"]]
    placeholders = {}
    for name, awards in ph_awards.items():
        al = sorted(awards.values(), key=lambda a: -abs(a["amount"]))
        placeholders[name] = {
            "count": len(al), "total": sum(a["amount"] for a in al),
            "awards": [[a["id"], a["desc"], a["country"], a["state"], a["type"], a["acct"], a["v"], a["amount"], a["url"]]
                       for a in al[:TOP_AWARDS]],
        }
    country_awards = {}
    for c, awards in c_awards.items():
        al = sorted(awards.values(), key=lambda a: -a["amount"])
        country_awards[c] = [[a["id"], a["desc"], a["ri"], a["type"],
                              {k: round(v, 2) for k, v in a["by_v"].items() if abs(v) >= 0.5}, a["amount"], a["url"]]
                             for a in al[:TOP_COUNTRY_AWARDS] if a["amount"] > 0]
    out = {
        "fiscal_year": fy,
        "source": "USAspending File C (award financial), USAID-reported accounts, periods 1-12",
        "accounts": [a for a, _ in sorted(accts.items(), key=lambda x: x[1])],
        "recipients": rlist,
        "flows": [[ri, ai, k, v] for (ri, ai, k), v in flows.items() if abs(v) >= 0.5],
        "pop": [[s, k, v] for (s, k), v in pop.items() if abs(v) >= 0.5],
        "countries": {w: [[c, k, v] for (c, k), v in cnt.items() if abs(v) >= 0.5] for w, cnt in countries.items()},
        "by_country": [[c, ri, k, v] for (c, ri, k), v in by_country.items() if abs(v) >= 0.5],
        "country_awards": country_awards,
        "unlinked": dict(unlinked),
        "placeholders": placeholders,
    }
    log(f"FY{fy}: {rows:,} rows, {len(rlist):,} recipients, {len(out['flows']):,} recipient-account-year amounts")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zips", required=True)
    ap.add_argument("--flows", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    with open(args.flows) as f:
        flows = json.load(f)
    profiles = {v["uei"]: {"rid": rid, "type": v.get("type") or "unclassified"}
                for rid, v in (flows.get("recipient_info") or {}).items() if v and v.get("uei")}
    written = {}
    for y in flows["years"]:
        fy = y["fiscal_year"]
        out = build_year(args.zips, fy, profiles)
        if out is None:
            log(f"FY{fy}: no File C data")
            continue
        name = f"awards-{fy}.json"
        with open(os.path.join(args.out_dir, name), "w") as f:
            json.dump(cents(out), f, separators=(",", ":"))
        written[str(fy)] = name
    with open(os.path.join(args.out_dir, "awards-index.json"), "w") as f:
        json.dump(written, f)
    log(f"wrote {len(written)} award files")


if __name__ == "__main__":
    main()
