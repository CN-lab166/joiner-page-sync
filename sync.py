"""Joiner page sync for Kit & Cam's Notion workspace.

Keeps two "mirror" databases current so every joiner page can show one list
across all four Claims databases:

  Balances            one row per claim with money owed (Due (USD) of half a cent or more)
  Ready for Shipping  one row per claim whose "Ready for Shipping GOs Only" formula is filled

Each run:
  1. asks the four Claims databases only for the rows that matter
  2. compares them with what the two mirrors already hold
  3. creates rows that are new, rewrites rows that changed, removes rows that no longer apply

It only ever touches mirror rows it created itself (rows with a Source claim).
Nothing in the Claims databases is ever written to.

Due dates and time zones: a claim's Payment Status formula shows its due date in
the time zone of whoever is looking, but Notion gives this script the finished
text in UTC. So the script does not copy that text as is. It stores the wording
with a placeholder (Status Text) and the real due date (Status Date), and the
Payment Status column in Balances is a formula that puts the two together.
Notion then shows the date in each viewer's own time zone, the same as on the claim.

It also sets up new Active Joiner pages: a page that is still blank gets the
"Active Joiner" template, and every section whose Username filter chip is empty
gets it filled in with that joiner. Pages created before this was added, and
pages that already have something on them, are left alone.

Settings come from the environment:
  NOTION_TOKEN   required. A Notion token with access to the databases below.
  DRY_RUN        optional. Set to 1 to print what would change without writing.
"""

import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = 'https://api.notion.com/v1/'
VERSION = '2025-09-03'

# Data source ids (the id of the table inside each database).
CLAIMS = {
    'know': '697aa1fc-d25e-82ac-8a4c-07c70eb700ff',      # KNOW Claims
    'suiatsu': '07caa1fc-d25e-83ba-b1d4-87ec00232610',   # Suiatsu Claims
    'tt': 'a9016c2a-6b39-4f51-a023-56712a6c5475',        # This & That Claims
    'kc': 'caf964d7-9160-449a-9241-00f0f74d6ba9',        # Kit & Cam's Claims
}
BALANCES = '441aa1fc-d25e-8139-bd99-000bd0cbc48c'
SHIPPING = '441aa1fc-d25e-81a6-a99a-000b624de625'

# Name of the relation from each Claims database to its admin GO database.
GO_RELATION = {'know': ' KNOW GO', 'suiatsu': 'GO', 'tt': 'GO', 'kc': 'GO', 'archive': 'GO'}

# The old HQ ("Archive Claims") is read too, but it is built differently from the four above:
# its claims point at the old joiner list, it has no Summary: formula, and its Payment Status
# says "Paid" once initials are paid even when EMS is still owed. See collect_archive().
JOINERS = 'c418c1de-4643-4f67-80d3-b4cb78aec995'   # Joiner Masterlist (the shared one)
ARCHIVED_PROFILE = 'Archived HQ Profile'           # its link to a joiner's page in the old joiner list
STILL_DUE = '\U0001F9FE Still Due'                  # same label the four Claims formulas use for a balance left over
# Trial switch: while this set has page ids in it, old HQ claims are shown only on those
# Joiner Masterlist pages. Empty it (set()) to show old HQ claims for every linked joiner.
ARCHIVE_ONLY_FOR = {'391aa1fcd25e808396c0cb7ab1c91e89'}   # Pinkhairband (GOM)

# Active Joiner pages (the pages the payment form's Username points at).
ACTIVE_JOINERS = 'f5c9648f-3066-4e84-82d5-ae66f20e48eb'          # Active Joiners Database
ACTIVE_JOINER_TEMPLATE = '442aa1fc-d25e-80a4-88ff-ed0f0ca519fe'  # its "Active Joiner" template
ARCHIVE_CLAIMS = '2f9aa1fc-d25e-805f-a390-000b51d0c0a2'          # Archive HQ claims
NOT_BEFORE = '2026-12-26T05:00:00Z'   # pages created before this are never touched
NEW_PAGE_DAYS = 14                    # only look at pages created this recently
RECHECK_HOURS = 48                    # keep checking a new page's filters for this long
VIEWS_VERSION = '2026-03-11'          # the view endpoints need this newer API version

MIN_DUE = 0.005   # same cutoff the Payment Status formula uses

# Payment Status in Balances is a formula: Status Text with DATE_TOKEN or DAY_TOKEN swapped for
# Status Date, written the same way the claim's own formula writes it.
DATE_TOKEN = 'DUEDATE'   # a date written as formatDate(date, "ddd MMM D, h A")
DAY_TOKEN = 'DUEDAY'     # a date written as formatDate(date, "MMM D"), which the old HQ uses
DUE_DATES = ('Due Date', 'EMS Due Date', 'GO Due Date')   # the dates a claim's Payment Status can mention
DAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
PAUSE = 0.34      # seconds between writes, to stay under Notion's rate limit

TOKEN = os.environ.get('NOTION_TOKEN', '').strip()
DRY_RUN = os.environ.get('DRY_RUN', '').strip().lower() in ('1', 'true', 'yes')


def api(method, path, body=None, version=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        'Authorization': 'Bearer ' + TOKEN,
        'Notion-Version': version or VERSION,
        'Content-Type': 'application/json',
    })
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors='replace')[:300]
            if e.code in (409, 429, 500, 502, 503, 504) and attempt < 5:
                wait = float(e.headers.get('Retry-After') or 0) or 2.0 * (attempt + 1)
                time.sleep(min(wait, 30))
                continue
            raise RuntimeError('%s %s failed: %s %s' % (method, path.split('?')[0], e.code, detail))
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 5:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError('%s %s failed: %s' % (method, path.split('?')[0], e))


def query(data_source, filt=None):
    rows, cursor = [], None
    while True:
        body = {'page_size': 100}
        if filt:
            body['filter'] = filt
        if cursor:
            body['start_cursor'] = cursor
        res = api('POST', 'data_sources/%s/query' % data_source, body)
        rows.extend(res['results'])
        if not res.get('has_more'):
            return rows
        cursor = res['next_cursor']


def value(prop):
    """Plain value of a formula, text or title property."""
    if not prop:
        return ''
    kind = prop.get('type')
    if kind == 'formula':
        f = prop['formula']
        return f.get(f['type'])
    if kind in ('rich_text', 'title'):
        return ''.join(x.get('plain_text', '') for x in prop[kind])
    return prop.get(kind)


def clean(page_id):
    return (page_id or '').replace('-', '').lower()


def date_start(prop):
    """Start of the date in a date property or a date rollup, exactly as Notion gives it ('' if none)."""
    if not prop:
        return ''
    inner = prop.get(prop.get('type')) or {}
    if prop.get('type') == 'rollup':
        if inner.get('type') == 'array':
            inner = next((i.get('date') for i in inner.get('array', []) if i.get('date')), None) or {}
        else:
            inner = inner.get('date') or {}
    return inner.get('start') or ''


def moment(start):
    """A date's start as a UTC datetime. A date with no time counts as midnight, as it does in a formula."""
    if not start:
        return None
    if 'T' not in start:
        day = datetime.date.fromisoformat(start)
        return datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc)
    return datetime.datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(datetime.timezone.utc)


def utc_label(start):
    """How formatDate(date, "ddd MMM D, h A") reads when Notion works it out in UTC, e.g. 'Mon Dec 28, 2 AM'."""
    at = moment(start)
    return '%s %s %d, %d %s' % (DAYS[at.weekday()], MONTHS[at.month - 1], at.day,
                                at.hour % 12 or 12, 'AM' if at.hour < 12 else 'PM')


def utc_day_label(start):
    """How formatDate(date, "MMM D") reads when Notion works it out in UTC, e.g. 'Dec 21'."""
    at = moment(start)
    return '%s %d' % (MONTHS[at.month - 1], at.day)


def split_status(status, props):
    """(wording with the due date swapped for DATE_TOKEN or DAY_TOKEN, that due date's start).
    If no due date of the claim appears in the wording, the wording is kept whole and the date is ''."""
    starts = [s for s in (date_start(props.get(name)) for name in DUE_DATES) if s]
    for start in starts:                      # the long form, "Mon Dec 28, 2 AM"
        if utc_label(start) in status:
            return status.replace(utc_label(start), DATE_TOKEN), start
    for start in starts:                      # the day-only form, "Dec 21" (not the start of "Dec 211")
        found = re.search(r'(?<![A-Za-z])%s(?!\d)' % re.escape(utc_day_label(start)), status)
        if found:
            return status[:found.start()] + DAY_TOKEN + status[found.end():], start
    return status, ''


_titles = {}


def page_title(page_id):
    if page_id not in _titles:
        page = api('GET', 'pages/' + page_id)
        name = ''
        for prop in page.get('properties', {}).values():
            if prop.get('type') == 'title':
                name = ''.join(x.get('plain_text', '') for x in prop['title'])
        _titles[page_id] = name or '(untitled)'
    return _titles[page_id]


def go_of(stack, props):
    """(GO page id, fallback name). The id is the joiner-facing GO page from the
    GO Page rollup. If a claim has none, fall back to the admin GO entry's name."""
    for item in props.get('GO Page', {}).get('rollup', {}).get('array', []):
        related = item.get('relation') or []
        if related:
            return related[0]['id'], ''
    admin = props.get(GO_RELATION[stack], {}).get('relation', [])
    if admin:
        return None, page_title(admin[0]['id'])
    return None, '(no GO)'


def base_row(stack, page):
    props = page['properties']
    go_id, go_name = go_of(stack, props)
    return {
        'source': '%s:%s' % (stack, page['id']),
        'claim_url': page.get('url', ''),
        'go_id': go_id,
        'go_name': go_name,
        'claims': (value(props.get('Claims')) or '')[:2000],
        'joiners': sorted(clean(r['id']) for r in props.get('Username', {}).get('relation', [])),
    }


def collect():
    """Read the four Claims databases and the old HQ. Returns (rows owed, rows ready to ship)."""
    owed, ship = [], []
    owed_filter = {'property': 'Due (USD)', 'formula': {'number': {'greater_than_or_equal_to': MIN_DUE}}}
    # Narrow to GOs marked Ready for Shipping, then let the workspace's own
    # "Ready for Shipping GOs Only" formula make the final call on each claim.
    ship_filter = {'property': 'GO Status', 'rollup': {'any': {'select': {'equals': 'Ready for Shipping'}}}}
    for stack, source in CLAIMS.items():
        for page in query(source, owed_filter):
            props = page['properties']
            due = value(props.get('Due (USD)')) or 0
            if due < MIN_DUE:
                continue
            row = base_row(stack, page)
            status = (value(props.get('Payment Status')) or '')[:2000]
            status_text, status_date = split_status(status, props)
            row.update({
                'due': round(due, 2),
                'status': status,              # the finished wording, with its date in UTC
                'status_text': status_text,    # the wording with DATE_TOKEN where the date goes
                'status_date': status_date,    # the due date itself ('' if the wording has none)
                'summary': (value(props.get('Summary:')) or '')[:2000],
            })
            owed.append(row)
        for page in query(source, ship_filter):
            if value(page['properties'].get('Ready for Shipping GOs Only')):
                ship.append(base_row(stack, page))
    collect_archive(owed, ship, owed_filter, ship_filter)
    return owed, ship


def usd(amount):
    return '${:,.2f}'.format(amount)


def archive_joiners():
    """Old joiner list page -> Joiner Masterlist page, from each joiner's Archived HQ Profile link."""
    column = api('GET', 'data_sources/' + JOINERS)['properties'][ARCHIVED_PROFILE]['id']
    people, cursor = {}, None
    while True:
        body = {'page_size': 100}
        if cursor:
            body['start_cursor'] = cursor
        res = api('POST', 'data_sources/%s/query?filter_properties=%s' % (JOINERS, urllib.parse.quote(column)), body)
        for page in res['results']:
            for link in page['properties'].get(ARCHIVED_PROFILE, {}).get('relation', []):
                people[clean(link['id'])] = clean(page['id'])
        if not res.get('has_more'):
            return people
        cursor = res['next_cursor']


def archive_summary(props, due):
    """The breakdown line for an old HQ claim, worded like the Summary: formula of the other four.
    Follows the old HQ's own Due (USD) formula. If the parts do not add up to the balance, say only the balance."""
    number = lambda name: value(props.get(name)) or 0
    parts = []
    if not props.get('Initials Paid', {}).get('checkbox'):
        if number('CAD GO Initals') > 0:
            initials = number('CAD GO Initals') / 1.39
        elif number('GO Initials') > 0:
            initials = number('GO Initials')
        else:
            initials = number('Initials')
        if initials > 0:
            parts.append(('Initials', initials))
    if not props.get('EMS Paid', {}).get('checkbox'):
        ems = number('GO EMS') if number('GO EMS') > 0 else number('EMS')
        if ems > 0:
            parts.append(('EMS', ems))
    if not parts or abs(sum(amount for _, amount in parts) - due) > 0.011:
        return 'Balance: ' + usd(due)
    return ' + '.join('%s: %s' % (name, usd(amount)) for name, amount in parts)


def collect_archive(owed, ship, owed_filter, ship_filter):
    """Add the old HQ's claims. A claim is shown on the joiner's page in the Joiner Masterlist,
    found through that joiner's Archived HQ Profile link; a claim whose joiner has no such link is left out."""
    people = archive_joiners()
    left_out = set()

    def row_for(page):
        row = base_row('archive', page)
        old_profiles = row['joiners']
        row['joiners'] = sorted(people[p] for p in old_profiles if p in people)
        if not row['joiners']:
            left_out.update(old_profiles or ['(no username)'])
            return None
        if ARCHIVE_ONLY_FOR:
            row['joiners'] = [j for j in row['joiners'] if j in ARCHIVE_ONLY_FOR]
            if not row['joiners']:
                return None
        return row

    counts = [0, 0]
    for page in query(ARCHIVE_CLAIMS, owed_filter):
        props = page['properties']
        due = value(props.get('Due (USD)')) or 0
        if due < MIN_DUE:
            continue
        row = row_for(page)
        if not row:
            continue
        status = (value(props.get('Payment Status')) or '')[:2000]
        if not status or status.startswith('\u2705'):   # the old HQ says Paid once initials are paid
            status = STILL_DUE
        status_text, status_date = split_status(status, props)
        row.update({'due': round(due, 2), 'status': status, 'status_text': status_text,
                    'status_date': status_date, 'summary': archive_summary(props, due)})
        owed.append(row)
        counts[0] += 1
    for page in query(ARCHIVE_CLAIMS, ship_filter):
        if value(page['properties'].get('Ready for Shipping GOs Only')):
            row = row_for(page)
            if row:
                ship.append(row)
                counts[1] += 1
    print('Old HQ%s: with a balance %d, ready to ship %d. Left out: claims of %d old HQ joiners '
          'with no Archived HQ Profile link on a Joiner Masterlist page.'
          % (' (trial, %d page only)' % len(ARCHIVE_ONLY_FOR) if ARCHIVE_ONLY_FOR else '',
             counts[0], counts[1], len(left_out)))


def text(s):
    return [{'type': 'text', 'text': {'content': s}}] if s else []


# How the Payment Status columns in Balances are set up. main() fills this in from the database itself.
STATUS = {'as_text': True, 'split': False}


def read_status_setup():
    """Look at the Balances columns so the script writes what is there to be written."""
    cols = api('GET', 'data_sources/' + BALANCES)['properties']
    STATUS['as_text'] = cols.get('Payment Status', {}).get('type') == 'rich_text'
    STATUS['split'] = (cols.get('Status Text', {}).get('type') == 'rich_text'
                       and cols.get('Status Date', {}).get('type') == 'date')
    if not STATUS['as_text'] and not STATUS['split']:
        print('WARNING: Payment Status in Balances cannot be filled in: it is not a text column, '
              'and the Status Text and Status Date columns it would be built from are missing.')


def properties(row, stamp, with_money):
    source = text(row['source'])
    if row['claim_url']:
        source[0]['text']['link'] = {'url': row['claim_url']}   # admin click-through to the claim
    if row['go_id']:
        go = [{'type': 'mention', 'mention': {'type': 'page', 'page': {'id': row['go_id']}}}]
    else:
        go = text(row['go_name'])
    out = {
        'N/A': {'title': []},   # Notion requires a title; it is left blank on purpose
        'GO Page': {'rich_text': go},
        'Claims': {'rich_text': text(row['claims'])},
        'Username': {'relation': [{'id': j} for j in row['joiners']]},
        'Source claim': {'rich_text': source},
        'Last synced': {'date': {'start': stamp}},
    }
    if with_money:
        out['Due (USD)'] = {'number': row['due']}
        out['Summary:'] = {'rich_text': text(row['summary'])}
        if STATUS['as_text']:     # Payment Status is a plain text column: copy the finished wording
            out['Payment Status'] = {'rich_text': text(row['status'])}
        if STATUS['split']:       # Payment Status is a formula built from these two
            out['Status Text'] = {'rich_text': text(row['status_text'])}
            out['Status Date'] = {'date': {'start': row['status_date']} if row['status_date'] else None}
    return out


def fingerprint_wanted(row, with_money):
    fp = [clean(row['go_id']) or row['go_name'], row['claims'], row['joiners']]
    if with_money:
        fp += [row['due'], row['summary']]
        if STATUS['as_text']:
            fp += [row['status']]
        if STATUS['split']:
            fp += [row['status_text'], moment(row['status_date'])]
    return fp


def fingerprint_existing(page, with_money):
    props = page['properties']
    go = ''
    for item in props.get('GO Page', {}).get('rich_text', []):
        if item.get('type') == 'mention' and item['mention'].get('type') == 'page':
            go = clean(item['mention']['page']['id'])
        else:
            go = item.get('plain_text', '')
        break
    fp = [go, value(props.get('Claims')) or '',
          sorted(clean(r['id']) for r in props.get('Username', {}).get('relation', []))]
    if with_money:
        fp += [props.get('Due (USD)', {}).get('number'), value(props.get('Summary:')) or '']
        if STATUS['as_text']:
            fp += [value(props.get('Payment Status')) or '']
        if STATUS['split']:
            fp += [value(props.get('Status Text')) or '', moment(date_start(props.get('Status Date')))]
    return fp


def reconcile(name, mirror, rows, with_money, stamp):
    wanted = {r['source']: r for r in rows}
    existing = {}
    for page in query(mirror):
        key = value(page['properties'].get('Source claim'))
        if key:                       # rows without a Source claim were not made by this script
            existing[key] = page
    created = changed = removed = same = 0
    for key, row in wanted.items():
        page = existing.get(key)
        if page is None:
            if not DRY_RUN:
                api('POST', 'pages', {'parent': {'type': 'data_source_id', 'data_source_id': mirror},
                                      'properties': properties(row, stamp, with_money)})
                time.sleep(PAUSE)
            created += 1
        elif fingerprint_existing(page, with_money) != fingerprint_wanted(row, with_money):
            if not DRY_RUN:
                api('PATCH', 'pages/' + page['id'], {'properties': properties(row, stamp, with_money)})
                time.sleep(PAUSE)
            changed += 1
        else:
            same += 1
    for key, page in existing.items():
        if key not in wanted:
            if not DRY_RUN:
                api('PATCH', 'pages/' + page['id'], {'in_trash': True})
                time.sleep(PAUSE)
            removed += 1
    print('%-19s %3d rows | new %d, changed %d, removed %d, unchanged %d'
          % (name, len(wanted), created, changed, removed, same))


def top_blocks(page_id):
    return api('GET', 'blocks/%s/children?page_size=100' % page_id)['results']


def setup_active_joiners():
    """Give new Active Joiner pages the template and fill in each section's Username chip."""
    now = datetime.datetime.now(datetime.timezone.utc)
    since = max((now - datetime.timedelta(days=NEW_PAGE_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ'), NOT_BEFORE)
    pages = query(ACTIVE_JOINERS, {'timestamp': 'created_time', 'created_time': {'on_or_after': since}})
    applied = filled = waiting = 0
    for page in pages:
        joiner = [r['id'] for r in page['properties'].get('Joiner Page', {}).get('relation', [])]
        if len(joiner) != 1:
            waiting += 1              # not linked to exactly one joiner page yet, so there is nothing to filter by
            continue
        created = datetime.datetime.fromisoformat(page['created_time'].replace('Z', '+00:00'))
        blocks = top_blocks(page['id'])
        if not blocks:
            applied += 1
            if DRY_RUN:
                continue
            api('PATCH', 'pages/' + page['id'],
                {'template': {'type': 'template_id', 'template_id': ACTIVE_JOINER_TEMPLATE}})
            last = -1                 # the sections arrive a moment later; wait until they stop appearing
            for _ in range(20):
                time.sleep(3)
                blocks = top_blocks(page['id'])
                count = sum(1 for b in blocks if b['type'] == 'child_database')
                if count and count == last:
                    break
                last = count
        elif now - created > datetime.timedelta(hours=RECHECK_HOURS):
            continue                  # an older page that already has content: leave it alone
        archive = None                # looked up only if an Archive HQ section needs it
        for block in blocks:
            if block['type'] != 'child_database':
                continue
            for item in api('GET', 'views?database_id=' + block['id'], version=VIEWS_VERSION)['results']:
                view = api('GET', 'views/' + item['id'], version=VIEWS_VERSION)
                source = view.get('data_source_id')
                if source not in CLAIMS.values() and source != ARCHIVE_CLAIMS:
                    continue
                username = [p['property_id'] for p in view['configuration'].get('properties', [])
                            if p['property_name'] == 'Username']
                chips = dict(view.get('quick_filters') or {})
                if len(username) != 1 or chips.get(username[0], None) != {}:
                    continue          # only an empty Username chip is filled; anything already chosen stays
                if source == ARCHIVE_CLAIMS:
                    if archive is None:
                        archive = [r['id'] for r in api('GET', 'pages/' + joiner[0])['properties']
                                   .get('Archived HQ Profile', {}).get('relation', [])]
                    # no archived profile: show nothing rather than everyone's archived claims
                    want = {'relation': {'contains': archive[0]}} if archive else {'relation': {'is_empty': True}}
                else:
                    want = {'relation': {'contains': joiner[0]}}
                filled += 1
                if DRY_RUN:
                    continue
                chips[username[0]] = want
                api('PATCH', 'views/' + item['id'], {'quick_filters': chips}, version=VIEWS_VERSION)
                time.sleep(PAUSE)
    print('%-19s %3d new  | template applied %d, filters filled %d, not linked to a joiner yet %d'
          % ('Active Joiner pages', len(pages), applied, filled, waiting))


def main():
    if not TOKEN:
        sys.exit('NOTION_TOKEN is not set.')
    started = time.time()
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    owed, ship = collect()          # read everything first; if any read fails, nothing is written
    read_status_setup()
    print('DRY RUN, nothing will be written' if DRY_RUN else 'Live run')
    unmatched = sum(1 for r in owed if not r['status_date'] and (' AM' in r['status'] or ' PM' in r['status']))
    if unmatched:
        print('NOTE: %d Payment Status texts mention a time that matches no due date on the claim, '
              'so they are shown as Notion gave them (UTC).' % unmatched)
    reconcile('Balances', BALANCES, owed, True, stamp)
    reconcile('Ready for Shipping', SHIPPING, ship, False, stamp)
    setup_active_joiners()
    print('Finished in %.0f seconds' % (time.time() - started))


if __name__ == '__main__':
    main()
