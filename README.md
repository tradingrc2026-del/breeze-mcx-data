# breeze-mcx-data

Downloads **1-second MCX Crude Oil history** (futures, plus options at ATM +/- 2 strikes) from the
ICICI Direct Breeze API and stores it in **Google Drive**, using GitHub Actions. Nothing is kept in this repo.

## One-time setup (3 secrets)

Repo > **Settings > Secrets and variables > Actions > New repository secret**

| Secret | What it is |
|---|---|
| `BREEZE_API_KEY` | Your Breeze API key |
| `BREEZE_API_SECRET` | Your Breeze secret key |
| `RCLONE_DRIVE_TOKEN` | Google Drive access token (see below) |
| `BREEZE_SESSION_TOKEN` | Optional. Changes **every day**; you can instead type it into the run dialog (see "Daily routine") |

**Getting `RCLONE_DRIVE_TOKEN`** (once, on your own PC):
1. Download rclone from rclone.org/downloads and unzip it.
2. Open a Command Prompt in that folder and run: `rclone authorize "drive"`
3. A browser opens. Log in with the Google account whose Drive should hold the data, and allow access.
4. The Command Prompt prints a block of text starting with `{"access_token":` and ending with `}`. Copy that whole block and save it as the secret.

You can revoke this access any time at myaccount.google.com/permissions.

## Daily routine

1. Get today's session token from the Breeze login page (`https://api.icicidirect.com/apiuser/login?api_key=YOUR_KEY`, the number after `apisession=`).
2. Either give it to Claude, who starts the run for you, or do it yourself: **Actions > Download MCX 1-second data > Run workflow**, paste the token into the `session_token` box, pick a mode, run.
   (Alternatively leave that box empty and keep the `BREEZE_SESSION_TOKEN` secret updated each day.)

The token is masked in the logs, but the value you type into the run dialog is stored with the run's details. This is a private repo and the token expires the same day.

## Modes

- `drive-check`: only tests the Google Drive link (no Breeze login needed). Run this first.
- `test`: downloads the last 2 trading days into the Drive folder `Breeze_MCX_1sec_test`.
- `full`: downloads everything not yet downloaded, newest first, into `Breeze_MCX_1sec`. Stops at about 4,800 Breeze calls (the daily limit) and saves its place; run again the next day. When it reaches the present, each later run just adds the newest days.

## What lands in Drive

```
Breeze_MCX_1sec/CRUDE/FUT_2026-11-19/2026-11-12.csv.gz       one file per contract per day
Breeze_MCX_1sec/CRUDE/CE_2026-11-17_6000/2026-11-12.csv.gz
Breeze_MCX_1sec/CRUDE/manifest.txt                           progress (do not delete)
Breeze_MCX_1sec/CRUDE/expiries.json                          detected expiry dates
```

Load a file with `pandas.read_csv(path)`; the `.gz` is read automatically.

## Notes

- Options roughly multiply the number of calls by 10, so the full download takes many daily runs. Untick "include options" in the run dialog to do futures only.
- Months for which Breeze has no contract data are skipped and re-checked every 14 days.
- Tests: `python tests/test_sim.py` (runs against a simulated Breeze server, no login needed).
- Private repos get 2,000 free Actions minutes per month; a full daily run takes about an hour.
