# Foreign aid flows

An independent, static web page showing where U.S. foreign-assistance money goes and whether it is moving, built from public [USAspending.gov](https://www.usaspending.gov) data.

It is not affiliated with any government agency.

## What the page shows

1. **The river:** money not yet obligated, by the year it was appropriated, at each date agencies reported (monthly from FY2022, quarterly from FY2017 Q2, where USAspending's account data begins). Bands grow when money is actually recorded and shrink as it is obligated; expired money is hatched.
2. **Where the money was committed:** a Sankey of obligations, from source (or appropriation year) → managing agency → account → top recipients. Recipients and accounts link out to their USAspending profiles; recipients also show their UEI, which can be searched on SAM.gov. Clicking a grouped box ("Other recipients", "Not linked to a recipient", or a placeholder such as "Miscellaneous Foreign Awardees") opens a searchable table of what is inside it, with links to the same slice in USAspending's award search.
3. **USAID award money in the United States:** net obligations on USAID awards by state, either where recipients are based or where the work is done, with each state's recipients and their type.
4. **How USAID's award money was spread across recipients:** by fiscal year, the share going to the 10 and 50 largest recipients, the median and average award money per recipient, a cumulative-share curve, and the split by recipient type (international organizations, companies, nonprofits, universities, governments).
5. **Is the money moving?** Budgetary resources vs. obligated vs. unobligated, by account.

All charts share one filter bar (fiscal year, managing agency, appropriation year), and the page address records the filters, so a view can be linked to.

## Scope

- Budget subfunction **151** (international development and humanitarian assistance), discretionary and mandatory accounts as USAspending classifies them.
- Plus the **Economic Support Fund** (federal account `072-1037`), which OMB classifies in 152 (security assistance) but USAID largely administers.
- Followed to recipients: USAID accounts, ESF, Food for Peace Title II, Global Health Programs–State, International Organizations and Programs, Migration and Refugee Assistance, the Emergency Refugee and Migration Assistance fund, and International Humanitarian Assistance–State. Other accounts (DFC, multilateral development bank contributions, INCLE, MCC, Peace Corps and others) are named endpoints.

## Method and caveats

- Flows are **obligations** (legal commitments), net of deobligations. Negative net amounts can't be drawn and are listed under the chart.
- Recipient amounts come from USAspending's account-to-award links (File C), so they count only the share of each award paid from that account.
- The state map and the spread-across-recipients view use USAID's award-level reports (File C, downloaded in bulk), which add the appropriation year, the recipient's address and the place of performance. For FY2022–25 their totals agree with the API's linked amounts within about 1% (5% for the year in progress).
- Recipient types come from each recipient's USAspending business types, looked up for recipients with at least $1M in one account in a year; smaller recipients are "not classified".
- The two sources (account balances, File A, and award reports, File C) don't always assign obligations to the same appropriation year. With an appropriation year selected, the Sankey continues to recipients only for USAID accounts where they roughly agree, and the other charts show both totals.
- "Not linked to a recipient" is account obligations minus obligations linked to awards: payroll, rent, interagency payments, and awards not linked to an account.
- The river's band widths are **unobligated balances**. Money obligated but not yet paid is not included. Cancellations are inferred from expired accounts reaching the end of their fifth expired year.
- Undisclosed or aggregated recipients are USAspending's own groupings (for security or privacy).
- Recent data may be revised as agencies correct their reports; each refresh re-downloads the last two fiscal years.

## Layout

```
site/                      the page: copy this folder to your host (e.g. as /spending/)
  index.html               self-contained: no external scripts, fonts or trackers
  data/flows.json          built by pipeline/build_data.py
  data/recipients-FY.json  full recipient lists and search links per account, one per fiscal year (build_data.py)
  data/vintages.json       built by pipeline/build_vintages.py
  data/awards-FY.json      USAID award-level data per fiscal year (build_award_data.py)
  data/awards-index.json   which award files exist
pipeline/
  refresh.py               runs everything, checks the result, optionally publishes
  build_data.py            USAspending API → flows.json and recipients-FY.json
  fetch_account_balances.py  USAspending bulk downloads (File A by reporting period)
  build_vintages.py        File A CSVs → vintages.json
  fetch_award_financial.py   USAspending bulk downloads (USAID File C, one per fiscal year, ~5 MB each)
  build_award_data.py      File C zips → awards-FY.json (read straight from the zips; nothing is unpacked)
```

Everything uses only the Python standard library (3.9+).

## Run it locally

```bash
python3 -I pipeline/refresh.py
python3 -I -m http.server 8731 --bind 127.0.0.1 --directory site
```

The first run takes a while (a few thousand API calls, mostly recipient profiles and search links, plus ~100 small bulk downloads and five File C downloads). Caches live in `WORK_DIR` (default `/tmp/foreign-aid-flows`), so later runs are faster.

## Hosting

The page loads its data with relative paths, so it works under any domain or folder. To serve it at `/spending/` on an existing Cloudflare Pages site, copy `site/` into that site's build output as `spending/`.

## Monthly refresh on Railway

A Railway service built from this repository runs `pipeline/refresh.py` on the 15th of each month. Railway no longer reads `railway.json` for new services, so these are set on the service itself (Settings → Deploy):

- Start command: `python3 -I pipeline/refresh.py`
- Cron schedule: `0 9 15 * *` (09:00 UTC on the 15th)
- Restart policy: Never (a failed run waits for the next month rather than re-downloading everything)

If the checks pass, it commits all the JSON files in a single commit to the repository that serves the page (files that didn't change are left out), which triggers one redeploy of that site.

Set these variables on the Railway service:

| Variable | Value |
|---|---|
| `PUBLISH_REPO` | `owner/name` of the repository that serves the page |
| `PUBLISH_BRANCH` | branch Pages deploys from (default `main`) |
| `PUBLISH_PATH` | folder for the JSON in that repo (default `spending/data`; if Pages serves a subfolder such as `data/`, include it: `data/spending/data`) |
| `GITHUB_TOKEN` | fine-grained token: **only** that repository, **Contents: read and write**, nothing else |

If a check fails (missing years or accounts, balances that don't add up, totals that don't match between sources, recipient lists that don't add up to the account's linked total, missing search links, award-level totals more than 8% off the API's, or a year's total moving more than 25% since the last publish), the run stops without publishing and the reason is in the Railway logs. After checking a large change by hand, set `ALLOW_LARGE_CHANGES=1` for one run.

## License

Code: MIT (see `LICENSE`). Data: U.S. government works from USAspending.gov, in the public domain.
