# Joiner page sync

Keeps two Notion databases current so every joiner page can show one list across
all four Claims databases (This & That, Suiatsu, Kit & Cam's, KNOW):

- **Balances**: every claim with money owed
- **Ready for Shipping**: every claim that is ready to ship

GitHub runs `sync.py` on a timer. Each run reads the four Claims databases,
compares them with the two lists, and adds, updates or removes rows so the lists
match. It never writes to the Claims databases, and it only touches rows it
created itself.

## Setup

1. In Notion, create a token for this script (Settings, then Developer).
2. In this repository: Settings, then Secrets and variables, then Actions, then
   New repository secret. Name it `NOTION_TOKEN` and paste the token as the value.
3. Open the Actions tab, pick "Joiner page sync", and choose Run workflow to test it.

The token only ever lives in that secret. Never put it in a file here.

## Everyday use

- **Is it running?** The Actions tab lists every run with a green check or a red X.
- **Run it right now:** Actions tab, "Joiner page sync", Run workflow.
- **Preview without changing anything:** same button, tick "Preview only".
- **Pause it:** Actions tab, "Joiner page sync", the "..." menu, Disable workflow.
- **Change how often it runs:** edit the `cron` line in `.github/workflows/sync.yml`.

A normal run prints something like:

    Live run
    Balances            102 rows | new 2, changed 1, removed 3, unchanged 96
    Ready for Shipping   23 rows | new 0, changed 0, removed 0, unchanged 23
    Finished in 18 seconds

## Things to know

- **Last synced** on a row is the last time that row was written, not the last
  time the script ran. Rows that have not changed are left untouched.
- **If a run fails**, nothing is half-written: the script reads everything first
  and stops before writing if any read fails. GitHub emails the repository owner
  about failed runs. The usual cause is an expired or revoked Notion token.
- **If a property is renamed in Notion**, update the matching name in `sync.py`.
  The script reads these by name: `Due (USD)`, `Payment Status`, `Summary:`,
  `Claims`, `Username`, `GO Page`, `GO Status`, `Ready for Shipping GOs Only`,
  and the GO relation in each Claims database.
- **New comeback with its own Claims database?** Add one line to `CLAIMS` and one
  to `GO_RELATION` at the top of `sync.py`.
- GitHub can pause timers on repositories with no activity for a long stretch.
  If the lists stop updating, check the Actions tab first.
