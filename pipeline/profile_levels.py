#!/usr/bin/env python3
"""Give every named award recipient a USAspending profile link.

A USAspending recipient profile lives at /recipient/{id}-{level}/, where id is the MD5
of "UEI-" + the recipient's UEI (as a UUID) and level is R (standalone), P (parent) or
C (child). The id can be computed; the level can only be learned from the API, and a
wrong level opens an "Invalid Recipient" page. This step asks once per recipient and
keeps the answers in a saved list, so later runs only ask about new recipients.

  - levels already known from flows.json's recipient_info are reused
  - the saved list (profile-levels.json) is read and written back:
      {"levels": {id: "R"|"P"|"C"}, "missing": {id: "YYYY-MM-DD"}}
    ids with no profile are asked about again after --recheck-days
  - recipients-FY.json (every agency's recipients, by USAspending id) are covered too
  - each awards-FY.json recipient row [name, uei, type, country, state, id] gets the
    id (where a profile exists) and a 7th field, the level (or null)

Usage:
    python3 -I profile_levels.py --awards-dir DIR --flows flows.json --levels profile-levels.json \
        --cache DIR [--recheck-days 90]
Only the Python standard library is used.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_data import Api, cents  # noqa: E402

LEVELS = ("R", "P", "C")
UEI_RE = re.compile(r"^[A-Z0-9]{12}$")


def log(m):
    print(m, file=sys.stderr, flush=True)


def recipient_id(uei):
    return str(uuid.UUID(hashlib.md5(("UEI-" + uei).encode()).hexdigest()))


def lookup(api, rid):
    for level in LEVELS:
        try:
            api.call(f"/recipient/{rid}-{level}/")
        except RuntimeError:
            continue
        return rid, level
    return rid, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--awards-dir", required=True)
    ap.add_argument("--flows", required=True)
    ap.add_argument("--levels", required=True, help="saved list, read if present and written back")
    ap.add_argument("--cache", required=True, help="API response cache directory")
    ap.add_argument("--recheck-days", type=int, default=90)
    args = ap.parse_args()

    with open(args.flows) as f:
        info = json.load(f).get("recipient_info") or {}
    saved = {"levels": {}, "missing": {}}
    if os.path.exists(args.levels):
        with open(args.levels) as f:
            saved.update(json.load(f))
    levels = dict(saved["levels"])
    missing = dict(saved["missing"])
    for rid, v in info.items():
        if v and v.get("level"):
            levels[rid] = v["level"]
            missing.pop(rid, None)

    with open(os.path.join(args.awards_dir, "awards-index.json")) as f:
        index = json.load(f)
    years = {}
    for fy, name in index.items():
        with open(os.path.join(args.awards_dir, name)) as f:
            years[fy] = json.load(f)

    ids = set()
    for d in years.values():
        for r in d["recipients"]:
            uei = (r[1] or "").strip().upper()
            if r[2] != "not_named" and UEI_RE.match(uei):
                ids.add(recipient_id(uei))
    # recipients of every agency's accounts (recipients-FY.json, from build_data.py) carry
    # USAspending's own recipient id; their levels feed the flow chart's "Other recipients" list
    for name in sorted(os.listdir(args.awards_dir)):
        if name.startswith("recipients-") and name.endswith(".json"):
            with open(os.path.join(args.awards_dir, name)) as f:
                for acct in json.load(f).get("accounts", {}).values():
                    for row in acct.get("recipients", []):
                        if len(row) > 2 and row[2]:
                            ids.add(row[2])
    today = datetime.date.today()
    stale = lambda day: (today - datetime.date.fromisoformat(day)).days >= args.recheck_days
    todo = sorted(i for i in ids if i not in levels and (i not in missing or stale(missing[i])))
    log(f"profile levels: {len(ids)} recipients, {len(ids) - len(todo)} known, {len(todo)} to look up")

    api = Api(args.cache)
    done = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for rid, level in ex.map(lambda i: lookup(api, i), todo):
            done += 1
            if level:
                levels[rid] = level
                missing.pop(rid, None)
            else:
                missing[rid] = today.isoformat()
            if done % 250 == 0:
                log(f"  {done} of {len(todo)} looked up")

    found = 0
    for fy, d in years.items():
        for r in d["recipients"]:
            uei = (r[1] or "").strip().upper()
            rid = recipient_id(uei) if r[2] != "not_named" and UEI_RE.match(uei) else None
            level = levels.get(rid) if rid else None
            if level:
                r[5] = rid
                found += 1
            del r[6:]
            r.append(level)
        with open(os.path.join(args.awards_dir, index[fy]), "w") as f:
            json.dump(cents(d), f, separators=(",", ":"))
    with open(args.levels, "w") as f:
        json.dump({"levels": dict(sorted(levels.items())), "missing": dict(sorted(missing.items()))}, f,
                  separators=(",", ":"))
    log(f"profile levels: {len(levels)} known, {len(missing)} without a profile; "
        f"{found} recipient rows across {len(years)} years now link to a profile")


if __name__ == "__main__":
    main()
