#!/usr/bin/env python3
"""Monthly refresh: rebuild the data, check it, and (optionally) publish it.

Steps
  1. build_data.py              -> flows.json     (USAspending API)
  2. fetch_account_balances.py  -> File A CSVs    (USAspending bulk downloads)
  3. build_vintages.py          -> vintages.json
  3b. fetch_award_financial.py + build_award_data.py -> awards-FY.json (USAID File C)
  3c. profile_levels.py          -> profile links for every named award recipient (saved list
                                    profile-levels.json, so only new recipients are looked up)
  4. sanity checks (stop without publishing if anything looks wrong)
  5. publish: copy into site/data/, and if PUBLISH_REPO is set, commit the JSON
     files (flows, vintages, and per-year recipient and award files) to that
     GitHub repository in a single commit through the GitHub API (no git needed)

Environment variables (all optional except where publishing):
  WORK_DIR        scratch space for caches and downloads (default: /tmp/foreign-aid-flows)
  LAST_FY         last full fiscal year to include (default: worked out from today's date)
  PUBLISH_REPO    owner/name of the repository that serves the page, e.g. me/my-site
  PUBLISH_BRANCH  branch to commit to (default: main)
  PUBLISH_PATH    folder in that repository for the JSON (default: spending/data)
  GITHUB_TOKEN    fine-grained token with Contents: read & write on PUBLISH_REPO only
  REFRESH_RECENT  re-download account balances for this many recent fiscal years (default: 2)
  ALLOW_LARGE_CHANGES=1  publish even if totals moved a lot versus the live data

Usage:
    python3 -I pipeline/refresh.py
"""
import base64
import datetime
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from fetch_account_balances import default_last_fy  # noqa: E402

WORK = os.environ.get("WORK_DIR", "/tmp/foreign-aid-flows")
LAST_FY = int(os.environ.get("LAST_FY") or default_last_fy())
OUT_DIR = os.path.join(WORK, "out")
SITE_DATA = os.path.join(ROOT, "site", "data")


def log(m):
    print(m, flush=True)


def run(script, *args):
    cmd = [sys.executable, "-I", os.path.join(HERE, script), *args]
    log("$ " + " ".join(os.path.basename(c) if c.startswith(HERE) else c for c in cmd[2:]))
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------- checks
class CheckFailed(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise CheckFailed(msg)


def sanity_checks(flows, vint, previous, details=None, awards=None):
    years = [y["fiscal_year"] for y in flows["years"]]
    check(years and years[-1] == LAST_FY, f"flow data should end at FY{LAST_FY}, ends at {years[-1:]}")
    for y in flows["years"]:
        accts = y["accounts"]
        obl = sum(a.get("obligated") or 0 for a in accts)
        check(len(accts) >= 40, f"FY{y['fiscal_year']}: only {len(accts)} accounts")
        check(obl > 5e9, f"FY{y['fiscal_year']}: total obligations {obl:,.0f} look too small")
        check(any(a["number"] == "072-1037" for a in accts), f"FY{y['fiscal_year']}: ESF missing")
        for a in accts:
            b = a.get("balances") or {}
            if b.get("budget_authority"):
                gap = abs((b.get("obligated") or 0) + (b.get("unobligated") or 0) - b["budget_authority"])
                check(gap < 1e6, f"FY{y['fiscal_year']} {a['number']}: resources != obligated + unobligated")
    check(flows.get("recipient_info"), "no recipient profile data")
    # every followed account's full recipient list must add up to what the chart draws
    for y in flows["years"]:
        fy = str(y["fiscal_year"])
        d = (details or {}).get(fy)
        check(d, f"FY{fy}: recipient detail file missing")
        for a in y["accounts"]:
            if not a.get("drill") or a.get("recipients_unavailable"):
                continue
            rows = (d["accounts"].get(a["number"]) or {}).get("recipients")
            check(rows is not None, f"FY{fy} {a['number']}: no recipient list")
            total = sum(r[1] for r in rows)
            check(abs(total - (a.get("linked_net") or 0)) < 1e3, f"FY{fy} {a['number']}: recipient list doesn't add up")
            check("" in d["accounts"][a["number"]]["search"], f"FY{fy} {a['number']}: no award-search link")
    # File C (USAID award financial) should agree with the API's award-linked totals
    for y in flows["years"]:
        fy = str(y["fiscal_year"])
        aw = (awards or {}).get(fy)
        check(aw, f"FY{fy}: award file (File C) missing")
        api = sum(a.get("linked_net") or 0 for a in y["accounts"] if a["number"].startswith("072-") and a.get("drill"))
        fc = sum(v for _, ai, _, v in aw["flows"] if aw["accounts"][ai].startswith("072-"))
        check(abs(fc - api) <= 0.08 * max(abs(api), 1), f"FY{fy}: File C award obligations {fc:,.0f} vs API {api:,.0f}")
    check(len(vint["scopes"]) >= 5, f"only {len(vint['scopes'])} agency scopes in account balances")

    # year-end File A obligations should match the API's account totals
    pts = vint["points"]
    for y in flows["years"]:
        fy = y["fiscal_year"]
        idx = [i for i, p in enumerate(pts) if p["fy"] == fy and p["m"] == 12]
        check(idx, f"no year-end account-balance data for FY{fy}")
        i = idx[0]
        oi = vint["fields"].index("obligated")
        file_a = sum((v["values"][i] or [0] * len(vint["fields"]))[oi] for v in vint["scopes"]["all"])
        api = sum((a.get("balances") or {}).get("obligated") or 0 for a in y["accounts"])
        check(abs(file_a - api) <= 0.02 * max(api, 1), f"FY{fy}: File A obligations {file_a:,.0f} vs API {api:,.0f}")

    # compared with what's live now, no year's total should jump without a human look
    if previous and not os.environ.get("ALLOW_LARGE_CHANGES"):
        before = {y["fiscal_year"]: sum(a.get("obligated") or 0 for a in y["accounts"]) for y in previous["years"]}
        for y in flows["years"]:
            fy, now = y["fiscal_year"], sum(a.get("obligated") or 0 for a in y["accounts"])
            if fy in before and before[fy]:
                change = abs(now - before[fy]) / abs(before[fy])
                check(change < 0.25, f"FY{fy}: obligations changed {change:.0%} since last publish "
                                     f"(set ALLOW_LARGE_CHANGES=1 after checking)")


# ---------------------------------------------------------------- publishing
def gh(method, url, token, body=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}",
                                          "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28",
                                          "User-Agent": "foreign-aid-flows"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def fetch_previous(repo, branch, path, token, name="flows.json"):
    url = f"https://api.github.com/repos/{repo}/contents/{path}/{name}?ref={branch}"
    try:
        d = gh("GET", url, token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if d.get("content"):
        return json.loads(base64.b64decode(d["content"]))
    # files over 1 MB come back without inline content
    with urllib.request.urlopen(d["download_url"], timeout=60) as r:
        return json.load(r)


def publish_all(repo, branch, path, files, token, message):
    """Commit every changed file in one commit (Git Data API), so the site rebuilds once
    and never serves a page whose data files are from different runs."""
    api = f"https://api.github.com/repos/{repo}"
    try:
        listing = gh("GET", f"{api}/contents/{path}?ref={branch}", token)
        current = {f["name"]: f["sha"] for f in listing if f.get("type") == "file"}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        current = {}
    entries = []
    for name, data in files:
        blob_sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        if current.get(name) == blob_sha:
            log(f"{name}: unchanged")
            continue
        blob = gh("POST", f"{api}/git/blobs", token, {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        entries.append({"path": f"{path}/{name}", "mode": "100644", "type": "blob", "sha": blob["sha"]})
        log(f"{name}: changed")
    if not entries:
        log("nothing changed; no commit")
        return
    head = gh("GET", f"{api}/git/ref/heads/{branch}", token)["object"]["sha"]
    base_tree = gh("GET", f"{api}/git/commits/{head}", token)["tree"]["sha"]
    tree = gh("POST", f"{api}/git/trees", token, {"base_tree": base_tree, "tree": entries})
    commit = gh("POST", f"{api}/git/commits", token, {"message": message, "tree": tree["sha"], "parents": [head]})
    gh("PATCH", f"{api}/git/refs/heads/{branch}", token, {"sha": commit["sha"]})
    log(f"committed {len(entries)} file(s) to {repo}@{branch}:{path}/ as {commit['sha'][:7]}")




def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    flows_out, vint_out = os.path.join(OUT_DIR, "flows.json"), os.path.join(OUT_DIR, "vintages.json")
    log(f"Refreshing through FY{LAST_FY}")

    run("build_data.py", "--cache", os.path.join(WORK, "api-cache"), "--out", flows_out, "--last-fy", str(LAST_FY))
    run("fetch_account_balances.py", "--zips", os.path.join(WORK, "filea-zips"),
        "--csv", os.path.join(WORK, "filea-csv"), "--last-fy", str(LAST_FY), "--refresh-recent", os.environ.get("REFRESH_RECENT", "2"))
    run("build_vintages.py", "--csv-dir", os.path.join(WORK, "filea-csv"), "--out", vint_out)
    run("fetch_award_financial.py", "--zips", os.path.join(WORK, "filec-zips"), "--last-fy", str(LAST_FY),
        "--refresh-recent", os.environ.get("REFRESH_RECENT", "2"))
    run("build_award_data.py", "--zips", os.path.join(WORK, "filec-zips"), "--flows", flows_out, "--out-dir", OUT_DIR)

    # USAspending profile levels: start from the published list so only new recipients are looked up
    repo = os.environ.get("PUBLISH_REPO")
    branch = os.environ.get("PUBLISH_BRANCH", "main")
    path = os.environ.get("PUBLISH_PATH", "spending/data").strip("/")
    token = os.environ.get("GITHUB_TOKEN")
    levels_out = os.path.join(OUT_DIR, "profile-levels.json")
    saved = fetch_previous(repo, branch, path, token, "profile-levels.json") if repo and token else None
    if saved is None and os.path.exists(os.path.join(SITE_DATA, "profile-levels.json")):
        with open(os.path.join(SITE_DATA, "profile-levels.json")) as f:
            saved = json.load(f)
    if saved is not None:
        with open(levels_out, "w") as f:
            json.dump(saved, f)
    run("profile_levels.py", "--awards-dir", OUT_DIR, "--flows", flows_out, "--levels", levels_out,
        "--cache", os.path.join(WORK, "api-cache"))

    with open(flows_out) as f:
        flows = json.load(f)
    with open(vint_out) as f:
        vint = json.load(f)
    detail_names = sorted(set((flows.get("detail_files") or {}).values()))
    details = {}
    for fy, name in (flows.get("detail_files") or {}).items():
        with open(os.path.join(OUT_DIR, name)) as f:
            details[fy] = json.load(f)
    with open(os.path.join(OUT_DIR, "awards-index.json")) as f:
        award_index = json.load(f)
    awards = {}
    for fy, name in award_index.items():
        with open(os.path.join(OUT_DIR, name)) as f:
            awards[fy] = json.load(f)
    detail_names += sorted(award_index.values()) + ["awards-index.json", "profile-levels.json"]

    previous = None
    if repo:
        check(token, "PUBLISH_REPO is set but GITHUB_TOKEN is missing")
        previous = fetch_previous(repo, branch, path, token)
    else:
        local = os.path.join(SITE_DATA, "flows.json")
        if os.path.exists(local):
            with open(local) as f:
                previous = json.load(f)

    try:
        sanity_checks(flows, vint, previous, details, awards)
    except CheckFailed as e:
        log(f"CHECK FAILED, nothing published: {e}")
        sys.exit(2)
    log("Checks passed")

    os.makedirs(SITE_DATA, exist_ok=True)
    files = [(os.path.join(OUT_DIR, n), n) for n in detail_names] + [(vint_out, "vintages.json"), (flows_out, "flows.json")]
    blobs = []
    for src, name in files:
        with open(src, "rb") as f:
            data = f.read()
        with open(os.path.join(SITE_DATA, name), "wb") as f:
            f.write(data)
        blobs.append((name, data))
    if repo:
        publish_all(repo, branch, path, blobs, token,
                    f"Spending data refresh {datetime.date.today().isoformat()} (through FY{LAST_FY})")
    log("Done")


if __name__ == "__main__":
    main()
