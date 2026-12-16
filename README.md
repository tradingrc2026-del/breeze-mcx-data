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

---

# Index 1-second data: Nifty, Bank Nifty, Sensex

A second workflow, **Download Index 1-second data**, downloads 1-second OHLC for the NIFTY, BANK NIFTY (`CNXBAN`) and SENSEX (`BSESEN`) spot indices. It uses the same three secrets as the MCX workflow, so there's no extra setup.

**Modes**
- `probe`: about 4 calls. Prints the first rows for each index, to confirm the codes work. Run this first.
- `test`: last 2 trading days into the Drive folder `Breeze_Index_1sec_test`.
- `full`: everything not yet on Drive (about 3 years, which is Breeze's limit for 1-second data), newest first, into `Breeze_Index_1sec`. Stops at about 4,800 calls; run again the next day and it continues where it stopped.

**What lands in Drive**: one Parquet file per index per day, about 22,500 rows (09:15:00–15:30:00):
```
Breeze_Index_1sec/NIFTY/2025/NIFTY_2025-02-03.parquet
Breeze_Index_1sec/BANKNIFTY/...   Breeze_Index_1sec/SENSEX/...
```

**Budget**: about 23 calls per index per day. A full 3-year backfill is about 51,000 calls, roughly 11 daily runs. **The MCX and index workflows share one API key's 5,000 calls/day**, so on a given day run one or the other, not both. Both use the same lock, so they never run at the same time.

**Loading for backtests** (after syncing the Drive folder to your PC):
```python
from load_index_data import load
df = load("NIFTY", "2025-01-01", "2025-03-31", root="G:/My Drive/Breeze_Index_1sec")          # 1-second
m1 = load("BANKNIFTY", "2025-01-01", "2025-01-31", "1min", root="G:/My Drive/Breeze_Index_1sec")
```

**Run on a PC instead**: put `BREEZE_API_KEY` / `BREEZE_API_SECRET` in a `breeze.env` file next to the script. Then run `python breeze_index_1sec.py --out "G:/My Drive/Breeze_Index_1sec"`; it asks for the day's token.

Tests: `python tests/test_index_sim.py` (simulated Breeze server).

## If `rclone authorize` says "Access blocked: rate_limit_exceeded"
rclone's shared Google sign-in is busy. Either try again in a few hours, or use your own Google client ID (free, about 10 minutes):
1. console.cloud.google.com → create a project → **APIs & Services → Library** → enable **Google Drive API**.
2. **OAuth consent screen**: External, app name anything, your Gmail as support and test user. Then **Publish app**, so the token doesn't expire after 7 days.
3. **Credentials → Create credentials → OAuth client ID → Desktop app** → copy the Client ID and Client secret.
4. On your PC: `rclone authorize "drive" "CLIENT_ID" "CLIENT_SECRET"`. If Google warns "app not verified", click Advanced → Continue. Copy the `{"access_token":...}` block it prints.
5. Add these repo secrets: `RCLONE_DRIVE_TOKEN` (that block), `GDRIVE_CLIENT_ID`, `GDRIVE_CLIENT_SECRET`.
