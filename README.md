# Joiner page sync

Keeps two Notion databases current so every joiner page can show one list across
all four Claims databases (This & That, Suiatsu, Kit & Cam's, KNOW):

- **Balances**: every claim with money owed
- **Ready for Shipping**: every claim that is ready to ship

Each run reads the four Claims databases, compares them with the two lists, and
adds, updates or removes rows so the lists match. It never writes to the Claims
databases, and it only touches rows it created itself.

It also sets up new **Active Joiner pages** (the pages the payment form's
Username points at). A new page that is still blank gets the "Active Joiner"
template, and each section's empty Username filter is filled in with that joiner.

## What starts a run

- **cron-job.org** presses "Run workflow" every 2 minutes. This is the main timer.
- **GitHub's own timer** (the `cron` line in `.github/workflows/sync.yml`) is the
  backup. GitHub runs it when it has room, roughly every 40 minutes.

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
- **Pause it:** pause the job on cron-job.org, and also Actions tab, "Joiner page
  sync", the "..." menu, Disable workflow. Pausing only one leaves the other running.
- **Change how often it runs:** edit the schedule on cron-job.org.

A normal run prints something like:

    Live run
    Balances            102 rows | new 2, changed 1, removed 3, unchanged 96
    Ready for Shipping   23 rows | new 0, changed 0, removed 0, unchanged 23
    Active Joiner pages   1 new  | template applied 1, filters filled 5, not linked to a joiner yet 0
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
  `Due Date`, `EMS Due Date`, and the GO relation in each Claims database.
- **Due dates and time zones:** a claim shows its due date in the time zone of
  whoever is looking, but Notion hands the script that text in UTC. So Payment
  Status in Balances is a formula, not copied text. The script fills two hidden
  helper columns, `Status Text` (the wording, with `DUEDATE` where the date goes)
  and `Status Date` (the real due date), and the formula puts them together:
  `if(empty(prop("Status Date")), prop("Status Text"), replace(replace(prop("Status Text"), "DUEDATE", formatDate(prop("Status Date"), "ddd MMM D, h A")), "DUEDAY", formatDate(prop("Status Date"), "MMM D")))`.
  Each joiner then sees the date in their own time zone, the same as on the claim.
  Leave the two helper columns in place. If the date format in the Claims formula
  ever changes, change it in this formula too. The script checks how the columns
  are set up on every run: if Payment Status is ever turned back into a plain text
  column, it goes back to copying the finished wording (with dates in UTC).
- **The old HQ (Archive Claims) is included too**, with three differences, because
  that table is built differently from the four newer Claims tables:
  - Its claims point at the old joiner list. A claim is shown on the joiner's page in
    the Joiner Masterlist, found through that page's `Archived HQ Profile` link. If a
    joiner has no such link, their old HQ claims are left out. Each run prints how many
    old HQ joiners were left out for that reason.
  - Its Payment Status reads "Paid" once initials are paid, even when EMS is still
    owed. For a claim that still has a balance, the script writes "Still Due" instead.
  - It has no `Summary:` formula, so the script writes the breakdown line itself
    (`Initials: $35.00 + EMS: $11.62`), following the old HQ's own `Due (USD)` formula.
  The old HQ writes dates as `MMM D`, so the Payment Status formula in Balances also
  swaps a second placeholder, `DUEDAY`, for the date in that format.
- **Trial switch for the old HQ:** `ARCHIVE_ONLY_FOR` near the top of `sync.py` lists the
  Joiner Masterlist pages that get old HQ rows. While it has page ids in it, only those
  pages do. Change it to `set()` to show old HQ claims for every linked joiner.
- **New comeback with its own Claims database?** Add one line to `CLAIMS` and one
  to `GO_RELATION` at the top of `sync.py`. Add its section to the Active Joiner
  template in Notion too, with an empty Username filter chip.
- **Active Joiner pages, what gets touched:** only pages created after
  December 26, 2026 (`NOT_BEFORE` in `sync.py`), and only within their first two
  weeks. A blank page gets the template. A section is only changed when its
  Username chip is there but empty, so anything already chosen by hand stays.
  Sections need to sit directly on the page, not inside a toggle.
- **Joiners with no archived profile:** their Archive HQ section is set to
  "Username is empty" so it shows nothing instead of everyone's archived claims.
- **If the Active Joiner template is ever replaced by a new one,** update
  `ACTIVE_JOINER_TEMPLATE` in `sync.py` with the new template's id.
- **If the cron-job.org timer stops,** the usual cause is its GitHub token
  expiring. Make a new fine-grained token (Actions: read and write, this
  repository only) and paste it into the job's Authorization header.
- GitHub can pause timers on repositories with no activity for a long stretch.
  If the lists stop updating, check the Actions tab first.
