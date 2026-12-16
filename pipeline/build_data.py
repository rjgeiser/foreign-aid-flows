#!/usr/bin/env python3
"""Build the prototype's data file from the USAspending public API.

Scope: budget subfunction 151 (international development & humanitarian
assistance) plus the Economic Support Fund (072-1037, subfunction 152) as a
named exception. Fiscal years 2022 through --last-fy, full year (period 12).

Only the Python standard library is used. Raw API responses are cached in
CACHE_DIR so re-runs don't hit the API again; delete it to refresh.

Usage:
    python3 -I build_data.py --cache /path/to/cache --out ../site/data/flows.json --last-fy 2026
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = "https://api.usaspending.gov/api/v2"
FIRST_FY = 2022  # first year shown in the flow chart
YEARS = []  # set from --last-fy in main()
PERIOD = "12"
TOP_N = 8  # top recipients kept per drill-down account

# Accounts whose obligations we follow down to recipients (by federal account
# number). Every other account in scope is a named endpoint.
DRILL_PREFIXES = ("072-",)  # all USAID-managed accounts
DRILL_ACCOUNTS = {
    "072-1037",  # Economic Support Fund (152 exception)
    "012-2278",  # Food for Peace Title II (USDA)
    "019-1031",  # Global Health Programs, State (PEPFAR)
    "019-1005",  # International Organizations and Programs
    "019-1550",  # International Humanitarian Assistance, State (new in FY2026)
    "019-1143",  # Migration and Refugee Assistance
    "011-0040",  # Emergency Refugee and Migration Assistance
}
ESF_ACCOUNT = "072-1037"

# Recipient names USAspending uses for aggregated or withheld recipients.
UNDISCLOSED_MARKERS = ("UNDISCLOSED", "MISCELLANEOUS", "REDACTED", "MULTIPLE RECIPIENTS",
                       "MULTIPLE FOREIGN RECIPIENTS", "PRIVATE INDIVIDUAL", "BLANK RECIPIENT")

UA = "spending-flow-prototype/0.1 (research)"


class Api:
    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)

    def _cache_path(self, key):
        return os.path.join(self.cache_dir, hashlib.sha1(key.encode()).hexdigest() + ".json")

    def call(self, path, body=None):
        key = path + "|" + json.dumps(body, sort_keys=True)
        cp = self._cache_path(key)
        if os.path.exists(cp):
            with open(cp) as f:
                return json.load(f)
        data = None if body is None else json.dumps(body).encode()
        headers = {"User-Agent": UA}
        if data is not None:
            headers["Content-Type"] = "application/json"
        last = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(API + path, data=data, headers=headers)
                with urllib.request.urlopen(req, timeout=240) as r:
                    out = json.load(r)
                with open(cp, "w") as f:
                    json.dump(out, f)
                time.sleep(0.3)  # be polite
                return out
            except urllib.error.HTTPError as e:
                last = e
                if 400 <= e.code < 500 and e.code != 429:
                    break  # a bad request won't succeed on retry
                time.sleep(3 * (attempt + 1))
                continue
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last = e
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"API call failed after retries: {path} {body}: {last}")


def explorer(api, fy, type_, **filters):
    f = {"fy": str(fy), "period": PERIOD}
    f.update({k: str(v) for k, v in filters.items()})
    return api.call("/spending/", {"type": type_, "filters": f})


def is_undisclosed(name):
    n = (name or "").upper()
    return any(m in n for m in UNDISCLOSED_MARKERS)


def short_name(acct_name):
    """Drop the trailing ', Funds Appropriated to the President, ...' noise."""
    cut = [", Funds Appropriated to the President", ", Funds, Appropriated to the President"]
    for c in cut:
        if c in acct_name:
            acct_name = acct_name.split(c)[0]
    return acct_name.strip()


def build_year(api, fy, log):
    accts = {}
    res151 = explorer(api, fy, "federal_account", budget_function="150", budget_subfunction="151")
    for r in res151.get("results", []):
        accts[r["account_number"]] = {"id": r["id"], "number": r["account_number"],
                                      "name": r["name"], "obligated": r["amount"], "scope": "151"}
    res152 = explorer(api, fy, "federal_account", budget_function="150", budget_subfunction="152")
    for r in res152.get("results", []):
        if r["account_number"] == ESF_ACCOUNT:
            accts[r["account_number"]] = {"id": r["id"], "number": r["account_number"],
                                          "name": r["name"], "obligated": r["amount"],
                                          "scope": "ESF (152 exception)"}
    end_date = res151.get("end_date")
    log(f"FY{fy}: {len(accts)} accounts, data through {end_date}")

    def per_account(a):
        # managing agency, as USAspending attributes the account
        ag = explorer(api, fy, "agency", federal_account=a["id"]).get("results", [])
        a["agency"] = ag[0]["name"] if ag else "Unknown agency"
        a["agency_code"] = ag[0]["code"] if ag else None

        snap = api.call(f"/federal_accounts/{a['id']}/fiscal_year_snapshot/{fy}/").get("results") or {}
        a["balances"] = {k: snap.get(k) for k in ("budget_authority", "appropriations",
                                                  "balance_brought_forward", "other_budgetary_resources",
                                                  "obligated", "unobligated", "outlay")}

        a["drill"] = a["number"].startswith(DRILL_PREFIXES) or a["number"] in DRILL_ACCOUNTS
        a["label"] = short_name(a["name"])
        if a["drill"]:
            try:
                recs = explorer(api, fy, "recipient", federal_account=a["id"]).get("results", [])
            except RuntimeError as e:
                # Very large accounts can time out on the API side. Keep the account,
                # flag recipients as unavailable, and let a later run fill them in.
                log(f"  FY{fy} {a['number']}: recipients unavailable ({e})")
                a["recipients_unavailable"] = True
                a["recipients"], a["other_recipients"] = [], {"count": 0, "amount": 0}
                a["recipient_count"], a["linked_net"], a["negative_recipient_sum"] = 0, 0, 0
                a["not_linked"] = 0
                return a
            pos = sorted([r for r in recs if (r.get("amount") or 0) > 0], key=lambda r: -r["amount"])
            neg_sum = sum(r["amount"] for r in recs if (r.get("amount") or 0) < 0)
            linked_net = sum((r.get("amount") or 0) for r in recs)
            top = pos[:TOP_N]
            other = pos[TOP_N:]
            a["recipients"] = [{"name": r["name"], "amount": r["amount"], "id": r.get("id"),
                                "undisclosed": is_undisclosed(r["name"])} for r in top]
            a["other_recipients"] = {"count": len(other), "amount": sum(r["amount"] for r in other)}
            a["recipient_count"] = len(recs)
            a["linked_net"] = linked_net
            a["negative_recipient_sum"] = neg_sum
            a["not_linked"] = (a["obligated"] or 0) - linked_net
        return a

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(per_account, accts.values()))
    agencies_needed = {a["agency_code"] for a in accts.values() if a.get("agency_code")}

    # Executing-agency split from Treasury-account children (allocation transfers).
    for code in sorted(agencies_needed):
        page, rows = 1, []
        while True:
            d = api.call(f"/agency/{code}/federal_account/?fiscal_year={fy}&limit=100&page={page}")
            rows += d.get("results", [])
            if not (d.get("page_metadata") or {}).get("hasNext"):
                break
            page += 1
        for fa in rows:
            a = accts.get(fa.get("code"))
            if not a:
                continue
            split, vint = {}, {}
            for c in fa.get("children", []):
                parts = c["code"].split("-")
                ata = parts[0] if len(parts) == 5 else "own"
                ob = c.get("obligated_amount") or 0
                split[ata] = split.get(ata, 0) + ob
                # appropriation year: first year of availability, or X for no-year money
                period = parts[-3]
                key = "X" if period == "X" else period.split("/")[0]
                vint[key] = vint.get(key, 0) + ob
            a["executing_split"] = split
            a["vintage_split"] = vint

    return {"fiscal_year": fy, "data_through": end_date, "accounts": list(accts.values())}


def build_recipient_info(api, years, log):
    """UEI and profile link for every named recipient shown (not aggregated ones)."""
    ids = {r["id"] for y in years for a in y["accounts"] for r in a.get("recipients", [])
           if r.get("id") and not r["undisclosed"]}

    def one(rid):
        # R = standalone recipient, P = parent organization, C = child (subsidiary)
        for level in ("R", "P", "C"):
            try:
                d = api.call(f"/recipient/{rid}-{level}/")
            except RuntimeError:
                continue
            return rid, {"uei": d.get("uei"), "name": d.get("name"), "level": level}
        return rid, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        info = {rid: v for rid, v in ex.map(one, sorted(ids)) if v}
    log(f"recipient profiles: {len(info)} of {len(ids)}")
    return info


def build_pace(api, log):
    d = api.call("/agency/072/budgetary_resources/")
    out = {}
    for y in d.get("agency_data_by_year", []):
        if y["fiscal_year"] in YEARS:
            out[str(y["fiscal_year"])] = [{"period": p["period"], "obligated": p["obligated"]}
                                          for p in y.get("agency_obligation_by_period", [])]
    log("USAID pace series: " + ", ".join(sorted(out)))
    return out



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
    ap.add_argument("--cache", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--last-fy", type=int, required=True)
    args = ap.parse_args()
    YEARS[:] = list(range(FIRST_FY, args.last_fy + 1))
    api = Api(args.cache)
    log = lambda m: print(m, file=sys.stderr, flush=True)

    agency_names = {r["toptier_code"]: r["agency_name"]
                    for r in api.call("/references/toptier_agencies/").get("results", [])}
    years = [build_year(api, fy, log) for fy in YEARS]
    out = {
        "generated": time.strftime("%Y-%m-%d"),
        "source": "USAspending.gov API (api.usaspending.gov/api/v2)",
        "scope": "Budget subfunction 151 plus Economic Support Fund (072-1037) as a named exception",
        "agency_codes": agency_names,
        "years": years,
        "usaid_pace": build_pace(api, log),
        "recipient_info": build_recipient_info(api, years, log),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(cents(out), f, separators=(",", ":"))
    log(f"wrote {args.out}")


if __name__ == "__main__":
    main()
