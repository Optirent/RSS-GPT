"""Append-only observations, delivery receipts and user confirmations.

RSS remains the public inventory; absence from it does not mean cancellation.
Only a receipt with evidence changes captured events to reported events.
"""
import argparse
import copy
import datetime as dt
import hashlib
import html
import json
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import parse_qs, urlsplit
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from optirent_filter import canonical_key

BASE = '45117bd9f935ae935ad7532fd75fedc1086b3aee'
FEED = 'docs/optirent-ausschreibungen.xml'
HISTORY = 'docs/optirent-ausschreibungen-historie.json'
DELTA = 'docs/optirent-ausschreibungen-neu.json'
BERLIN = ZoneInfo('Europe/Berlin')
EVENT_ID = re.compile(r'[0-9a-f]{64}')
COMMIT_ID = re.compile(r'[0-9a-f]{40}')


def clean(value):
    return ' '.join(unicodedata.normalize('NFKC', html.unescape(value or '')).split())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


FIELD_LABEL = re.compile(r'^\s*(?:Vergabestelle|Erfüllungsort|Ort|Angebotsfrist|Teilnahmefrist|Bewerbungsfrist|'
                         r'Ausschreibungsfrist|Frist(?: für den Eingang der (?:Angebote|Teilnahmeanträge))?|'
                         r'Vergabenummer|Bekanntmachungs-ID|CPV)\b[^:\n]{0,40}:', re.I)
PLACEHOLDERS = {'unbekannt', 'keine frist angegeben – prüfen', 'keine frist angegeben - prüfen'}
# Fields whose former value may be a defective import. Replacing a missing or
# defective value is a technical correction, not a new business event.
CORRECTABLE = {'buyer', 'location', 'deadline', 'procedure_id', 'publication', 'source_status',
               'external_id', 'cpv', 'rss_present'}
# Derived text and link metadata; a change alone is no business event. The record
# is updated silently (the key and the tender itself stay the same).
SECONDARY = {'description', 'rss_guid', 'sources', 'original_source'}


def valid(value):
    """Cleaned value, or None for empty values, placeholders and leaked captions."""
    value = clean(value)
    if (not value or value.endswith(':') or FIELD_LABEL.match(value)
            or value.casefold() in PLACEHOLDERS):
        return None
    return value


def missing(value):
    if value is None or value == [] or value == '':
        return True
    return isinstance(value, str) and valid(value) is None


def deadline_end(value):
    """Return the end of a recorded offer/participation deadline, or None if unknown.

    Accepts ISO timestamps and the RSS labels "dd.mm.yyyy HH:MM" and
    "dd.mm.yyyy (ohne Uhrzeit)". A date-only deadline ends with that Berlin day.
    Unknown or unparseable values never count as expired.
    """
    if not isinstance(value, str) or valid(value) is None:
        return None
    text = clean(value)
    match = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2}):(\d{2})(?:\s*Uhr)?)?(?:\s*\(ohne Uhrzeit\))?', text)
    try:
        if match:
            day, month, year, hour, minute = match.groups()
            if hour is None:
                return dt.datetime(int(year), int(month), int(day), 23, 59, 59, tzinfo=BERLIN)
            return dt.datetime(int(year), int(month), int(day), int(hour), int(minute), tzinfo=BERLIN)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            day = dt.date.fromisoformat(text)
            return dt.datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=BERLIN)
        parsed = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed.replace(tzinfo=BERLIN) if parsed.tzinfo is None else parsed


def sales_state(row, at):
    """Classify a record for sales work without treating unknown deadlines as expired."""
    end = deadline_end((row or {}).get('deadline'))
    if end is None:
        return 'unknown_deadline'
    return 'expired' if end <= at else 'active'


def identity(guid, links):
    """Use explicit IDs only; never infer distinct lots from free text."""
    for link in links:
        p = urlsplit(link)
        q = parse_qs(p.query)
        if (p.hostname or '').lower() in ('oeffentlichevergabe.de', 'www.oeffentlichevergabe.de') and q.get('noticeId'):
            nid = clean(q['noticeId'][0]).lower()
            lot = clean(q.get('lotId', [''])[0]).upper()
            return 'ov:' + nid + ':' + lot, nid, lot
    if guid.lower().startswith('ov:'):
        _, nid, lot = guid.split(':', 2)
        return 'ov:' + nid.lower() + ':' + lot.upper(), nid.lower(), lot.upper()
    # Keep original service.bund identity; URL canonicalization is done upstream.
    return canonical_key({'link': clean(guid)}), '', ''


def parse_feed(data, state=None):
    root = ET.fromstring(data)
    if root.tag != 'rss' or root.find('channel') is None:
        raise ValueError('Expected valid RSS channel')
    rows = []
    for item in root.findall('./channel/item'):
        guid = clean(item.findtext('guid') or item.findtext('link'))
        if not guid:
            raise ValueError('RSS entry has no identity')
        soup = BeautifulSoup(item.findtext('description') or '', 'html.parser')
        links = sorted(set(filter(None, [item.findtext('link')] +
                                 [a.get('href') for a in soup.find_all('a', href=True)])))
        key, nid, lot = identity(guid, links)
        if guid in (state or {}).get('evergabe_aliases', {}).values():
            key = guid
        lines = soup.get_text('\n', strip=True)
        def field(label):
            # Horizontal whitespace only: an empty value must not take the next caption.
            match = re.search(r'(?:^|\n)' + re.escape(label) + r'[ \t]*:[ \t]*([^\n]*)', lines, re.I)
            return valid(match.group(1)) if match else None
        title = clean(item.findtext('title'))
        rating = re.match(r'^\[(.*?)\]\s*', title)
        row = dict(key=key, notice_id=nid or None, lot_id=lot or None,
                         rss_guid=guid, title=title[rating.end():] if rating else title,
                         rating=rating.group(1) if rating else None,
                         buyer=field('Vergabestelle'), location=field('Erfüllungsort'), procedure_id=field('Vergabenummer'),
                         deadline=field('Angebotsfrist') or field('Teilnahmefrist'),
                         publication=clean(item.findtext('pubDate')) or None,
                         description=clean(soup.get_text(' ', strip=True)),
                         original_source=item.findtext('link'), sources=links,
                         status='in_feed')
        # Optional identifiers are only stored when the source provides them, so
        # existing records keep an identical representation.
        for name, label in (('external_id', 'Bekanntmachungs-ID'), ('cpv', 'CPV')):
            value = field(label)
            if value:
                row[name] = value
        rows.append(row)
    if len({r['key'] for r in rows}) != len(rows):
        raise ValueError('Ambiguous duplicate normalized identities')
    for row in rows:
        notice = (state or {}).get('notices', {}).get(row['notice_id'], {})
        if not notice:
            notice = (state or {}).get('ted', {}).get('state', {}).get('notices', {}).get(row['notice_id'], {})
        entries = [e for e in notice.get('entries', [])
                   if clean(e.get('lot_id')).upper() == (row['lot_id'] or '')]
        if len(entries) == 1:
            entry = entries[0]
            row.update(procedure_id=entry.get('procedure_id') or None,
                       version=entry.get('version') or None,
                       deadline=entry.get('deadline') or row['deadline'],
                       buyer=entry.get('buyer') or row['buyer'],
                       source_status=entry.get('kind'),
                       corrects=notice.get('corrects', []))
        ev = (state or {}).get('evergabe', {}).get('rows', {}).get(row['key'])
        if ev and (not entries or str(row.get('version', '')).isdigit() and str(ev['version']).isdigit()
                   and int(ev['version']) > int(row['version'])):
            row.update(notice_id=ev['notice_id'], lot_id=ev['lot_id'] or None,
                       procedure_id=ev['procedure_id'] or None, version=ev['version'] or None,
                       deadline=ev['deadline'] or None, source_status=ev['kind'], corrects=ev['corrects'])
    return rows


def initial():
    return dict(schema=1, records={}, events=[], snapshots=[], receipts=[])


def validate(history):
    if history.get('schema') != 1:
        raise ValueError('Unsupported history schema')
    records, events = history['records'], history['events']
    ids = [e['id'] for e in events]
    referenced = [eid for r in records.values() for eid in r['event_ids']]
    if len(ids) != len(set(ids)) or sorted(ids) != sorted(referenced):
        raise ValueError('History event index is inconsistent')
    receipts = {r['report_id']: r for r in history['receipts']}
    if len(receipts) != len(history['receipts']):
        raise ValueError('Duplicate receipt IDs')
    confirmations = history.get('seen_receipts', [])
    seen = {r['seen_id']: r for r in confirmations}
    if len(seen) != len(confirmations):
        raise ValueError('Duplicate user confirmation IDs')
    for e in events:
        if e['key'] not in records or e['id'] not in records[e['key']]['event_ids']:
            raise ValueError('Missing history record')
        if e['reported_at'] and (e['receipt_id'] not in receipts or
                                e['id'] not in receipts[e['receipt_id']]['event_ids']):
            raise ValueError('Reported event has no receipt')
        if e.get('archived') and (e['report_required'] or e['reported_at'] or e.get('seen_at')):
            raise ValueError('Archived event must not be open, reported or seen')
        seen_id = e.get('seen_id')
        if e.get('seen_at') or seen_id:
            if (seen_id not in seen or e['id'] not in seen[seen_id]['event_ids']
                    or e.get('seen_at') != seen[seen_id]['seen_at']):
                raise ValueError('Seen event has no matching user confirmation')


def capture(history, rows, observed_at, snapshot_id, metadata=None):
    validate(history)
    if any(s['id'] == snapshot_id for s in history['snapshots']):
        return
    stamp = dt.datetime.fromisoformat(observed_at)
    if stamp.tzinfo is None:
        raise ValueError('Observation must have timezone')
    if history['snapshots'] and stamp < dt.datetime.fromisoformat(history['snapshots'][-1]['observed_at']):
        raise ValueError('Cannot replay observations out of order')
    day = stamp.astimezone(BERLIN).date().isoformat()
    rows = copy.deepcopy(rows)
    original_keys = {r['key'] for r in rows}
    proposals = {}
    for row in rows:
        aliases = [r for r in history['records'].values()
                   if row['rss_guid'] in r['aliases'] and
                   (not r['current'].get('lot_id') or r['current']['lot_id'] == row.get('lot_id'))]
        if row['key'] not in history['records'] and len(aliases) == 1:
            target = aliases[0]['key']
            if target not in original_keys:
                proposals.setdefault(target, []).append(row)
    # An explicit current identity takes priority over an old RSS alias.
    # Ambiguous aliases stay separate, preserving every notice and lot.
    for target, candidates in proposals.items():
        if len(candidates) == 1:
            candidates[0]['key'] = target
    current = {r['key'] for r in rows}
    if len(current) != len(rows):
        raise ValueError('Duplicate identities')
    def event(record, kind, before, after, business=None):
        number = len(record['event_ids']) + 1
        eid = digest([record['key'], number, kind, after])
        changed = business if business is not None else sorted(
            k for k in set(before or {}) | set(after) if (before or {}).get(k) != after.get(k))
        history['events'].append(dict(id=eid, key=record['key'], kind=kind,
            observed_at=observed_at, day=day, snapshot_id=snapshot_id,
            changed_fields=changed, before=before, after=copy.deepcopy(after),
            report_required=kind != 'left_feed' and not (kind == 'reappeared' and changed == ['status']),
            reported_at=None, receipt_id=None))
        record['event_ids'].append(eid)
    for row in rows:
        row = copy.deepcopy(row)
        key = row['key']
        record = history['records'].get(key)
        if record is None:
            record = dict(key=key, first_seen=observed_at, last_seen=observed_at,
                          event_ids=[], aliases=[], current=None)
            history['records'][key] = record
        old = record['current']
        if old != row:
            if old is None:
                event(record, 'correction' if row.get('corrects') else 'new', None, row)
            else:
                changed = sorted(k for k in set(old) | set(row) if old.get(k) != row.get(k))
                corrections = [k for k in changed if k not in old or (k in CORRECTABLE and missing(old.get(k)))]
                business = [k for k in changed if k not in corrections and k not in SECONDARY]
                if corrections:
                    # Traceable technical correction of defective or missing source data.
                    record.setdefault('corrections', []).append(dict(
                        observed_at=observed_at, snapshot_id=snapshot_id,
                        fields={k: dict(before=old.get(k), after=row.get(k)) for k in corrections}))
                if business:
                    if row['status'] == 'not_in_feed' and old['status'] != 'not_in_feed':
                        kind = 'left_feed'
                    elif old['status'] == 'not_in_feed':
                        kind = 'reappeared'
                    else:
                        kind = 'changed'
                    event(record, kind, copy.deepcopy(old), row, business)
        record['current'] = row
        record['last_seen'] = observed_at
        record['aliases'] = sorted(set(record['aliases']) | {row['rss_guid']})
    for key, record in history['records'].items():
        if key not in current and record['current']['status'] != 'not_in_feed':
            old = copy.deepcopy(record['current'])
            record['current']['status'] = 'not_in_feed'
            event(record, 'left_feed', old, record['current'])
    strip_leaked_labels(history, observed_at, snapshot_id, skip=current)
    archive_expired(history, observed_at, snapshot_id)
    history['snapshots'].append(dict(id=snapshot_id, observed_at=observed_at, day=day,
                                   entries=len(rows), **(metadata or {})))


LABEL_FIELDS = ('buyer', 'location', 'deadline')


def strip_leaked_labels(history, observed_at, snapshot_id, skip=()):
    """Blank field values that are only a leaked caption (e.g. "Erfüllungsort:").

    Records that are no longer in any source keep their last imported values, so
    a defective import would stay visible forever. The value becomes unknown,
    which is logged as a technical correction; no event is created. Records seen
    in this snapshot (skip) carry freshly parsed values. Idempotent.
    """
    for key, record in history['records'].items():
        if key in skip:
            continue
        current = record['current']
        fixed = {}
        for field in LABEL_FIELDS:
            value = clean(current.get(field))
            if value and (value.endswith(':') or FIELD_LABEL.match(value)):
                fixed[field] = dict(before=current[field], after='')
                current[field] = ''
        if fixed:
            record.setdefault('corrections', []).append(dict(
                observed_at=observed_at, snapshot_id=snapshot_id, fields=fixed))


def archive_expired(history, observed_at, snapshot_id):
    """Remove open events of records with a proven past deadline from the queue.

    This is neither a seen confirmation nor a delivery receipt: seen_at, seen_id,
    reported_at and receipt_id stay untouched. The event keeps its ID and records
    why and when it was archived. Unknown deadlines are never archived. A later
    deadline extension creates a new reportable event.
    """
    at = dt.datetime.fromisoformat(observed_at)
    events = {e['id']: e for e in history['events']}
    archived = 0
    for record in history['records'].values():
        if sales_state(record['current'], at) != 'expired':
            continue
        for eid in record['event_ids']:
            item = events[eid]
            if is_pending(item):
                item['report_required'] = False
                item['archived'] = dict(at=observed_at, snapshot_id=snapshot_id, reason='deadline_expired',
                                        deadline=record['current'].get('deadline'))
                archived += 1
    return archived


def acknowledge(history, event_ids, report_id, evidence, reported_at):
    """A report is acknowledged only after delivery, never while drafting it."""
    if not event_ids or not report_id.strip() or not evidence.strip():
        raise ValueError('Explicit events, report ID and delivery evidence required')
    stamp = dt.datetime.fromisoformat(reported_at)
    if stamp.tzinfo is None:
        raise ValueError('Receipt requires timezone')
    events = {e['id']: e for e in history['events']}
    if set(event_ids) - events.keys():
        raise ValueError('Unknown event IDs; receipt not applied')
    if any(stamp < dt.datetime.fromisoformat(events[e]['observed_at']) for e in event_ids):
        raise ValueError('Receipt predates observation')
    receipt = dict(report_id=report_id, event_ids=sorted(set(event_ids)),
                   evidence=evidence, reported_at=reported_at)
    existing = next((r for r in history['receipts'] if r['report_id'] == report_id), None)
    if existing:
        if existing != receipt:
            raise ValueError('Conflicting receipt')
        return
    if any(events[e]['reported_at'] for e in event_ids):
        raise ValueError('Event already acknowledged by another receipt')
    history['receipts'].append(receipt)
    for eid in event_ids:
        events[eid].update(reported_at=reported_at, receipt_id=report_id)


def is_pending(event):
    return event['report_required'] and not (event['reported_at'] or event.get('seen_at'))


def confirm_seen(history, selection, snapshot_delta, run):
    """Apply exactly the IDs the user selected from an immutable published queue."""
    snapshot_commit = selection['snapshot_commit']
    if not COMMIT_ID.fullmatch(snapshot_commit):
        raise ValueError('Expected an immutable snapshot commit')
    snapshot_pending = snapshot_delta['pending_events']
    open_ids = {event['id'] for event in snapshot_pending if is_pending(event)}
    if (snapshot_delta['schema'] != 1 or len(open_ids) != len(snapshot_pending)
            or len(open_ids) != snapshot_delta['counts']['pending_events']):
        raise ValueError('Snapshot does not contain a complete open queue')
    mode = selection['mode']
    if 'event_ids' in selection:
        event_ids = selection['event_ids']
        if not isinstance(event_ids, list) or not event_ids or any(
            not isinstance(eid, str) or not EVENT_ID.fullmatch(eid) for eid in event_ids
        ) or len(set(event_ids)) != len(event_ids):
            raise ValueError('Expected explicit, distinct event IDs')
        selected = set(event_ids)
    elif (mode == 'all' and open_ids
          and selection.get('event_ids_sha256') == digest(sorted(open_ids))):
        # A digest binds the same exact sorted ID list when GitHub's input is too small.
        selected = open_ids
    else:
        raise ValueError('Expected a non-empty event selection matching the snapshot')
    if mode == 'single':
        if len(selected) != 1 or not selected <= open_ids:
            raise ValueError('Single confirmation must select one open event from the snapshot')
    elif mode != 'all' or selected != open_ids:
        raise ValueError('Bulk confirmation must match the open IDs of the snapshot exactly')

    events = {e['id']: e for e in history['events']}
    if not selected <= events.keys() or any(not events[eid]['report_required'] for eid in selected):
        raise ValueError('Selection contains an unknown or non-reportable event')
    seen_at = run['created_at']
    stamp = dt.datetime.fromisoformat(seen_at)
    if stamp.tzinfo is None or any(
        stamp < dt.datetime.fromisoformat(events[eid]['observed_at']) for eid in selected
    ):
        raise ValueError('Expected a proven confirmation time after observation')
    receipt = dict(seen_id=f"github-actions:{run['id']}", event_ids=sorted(selected),
                   seen_at=seen_at, snapshot_commit=snapshot_commit,
                   actor=run['actor']['login'], evidence=run['html_url'])
    existing = next((r for r in history.get('seen_receipts', [])
                     if r['seen_id'] == receipt['seen_id']), None)
    if existing is not None:
        if existing != receipt:
            raise ValueError('Conflicting user confirmation')
        return 0
    unseen = [events[eid] for eid in selected if not events[eid].get('seen_at')]
    if not unseen:
        return 0
    history.setdefault('seen_receipts', []).append(receipt)
    for event in unseen:
        event.update(seen_at=seen_at, seen_id=receipt['seen_id'])
    return len(unseen)


def delta(history):
    latest = history['snapshots'][-1] if history['snapshots'] else None
    day = latest['day'] if latest else None
    daily = [e for e in history['events'] if e['day'] == day]
    pending = [e for e in history['events'] if is_pending(e)]
    new = [e for e in daily if e['kind'] == 'new']
    procedures = {e['after'].get('procedure_id') for e in new} - {None, ''}
    at = dt.datetime.fromisoformat(latest['observed_at']) if latest else None
    def compact(event):
        # The report input stays small; complete before/after content is in history.
        record = history['records'][event['key']]
        return {**{k:v for k,v in event.items() if k not in ('before','after')},
                'current_status': record['current']['status'],
                'first_seen': record['first_seen'],
                'last_seen': record['last_seen'],
                # Sales classification of the record's latest (corrected) data.
                'sales_state': sales_state(record['current'], at) if at else 'unknown_deadline',
                'current': {k:v for k,v in record['current'].items() if k != 'description'},
                'after': {k:v for k,v in event['after'].items() if k != 'description'}}
    pending_compact = list(map(compact, pending))
    return dict(schema=1, day=day, snapshot=latest, daily_events=list(map(compact,daily)),
                pending_events=pending_compact, counts=dict(daily_events=len(daily),
                pending_events=len(pending), captured_entities=len(history['records']),
                pending_active=sum(e['sales_state'] == 'active' for e in pending_compact),
                pending_unknown_deadline=sum(e['sales_state'] == 'unknown_deadline' for e in pending_compact),
                archived_events=sum(bool(e.get('archived')) for e in history['events']),
                expired_records=sum(sales_state(r['current'], at) == 'expired' for r in history['records'].values()) if at else 0,
                seen_events=sum(bool(e.get('seen_at')) for e in history['events']),
                new_rss_entries=len({e['after']['rss_guid'] for e in new if e['after'].get('rss_present',True)}),
                new_entities=len(new), identified_procedures_among_new=len(procedures),
                new_with_unknown_procedure=sum(not e['after'].get('procedure_id') for e in new),
                explicit_lot_ids_among_new=len({(e['after'].get('notice_id'),e['after']['lot_id'])
                                               for e in new if e['after'].get('lot_id')})),
                migration=history.get('migration'),
                limitations=['LOT-0000 is a source lot ID, not evidence of separate specialist lots.',
                             'Feed absence is not cancellation; procedure IDs may be unknown.',
                             'User confirmations close open events without recording report delivery.',
                             'Events of records with a proven past deadline are archived (field "archived", '
                             'report_required false) and leave pending_events; this is no seen or delivery receipt.',
                             'pending_events entries with sales_state "unknown_deadline" need a manual deadline check.'])


def payloads(history):
    validate(history)
    return {name: (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()
            for name, data in [(HISTORY, history), (DELTA, delta(history))]}


def migrate(root, base=BASE, head='HEAD'):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args])
    git('merge-base', '--is-ancestor', base, head)
    commits = [base] + git('rev-list', '--reverse', '--first-parent',
                           base + '..' + head, '--', FEED).decode().splitlines()
    history = initial()
    for sha in commits:
        data = git('show', sha + ':' + FEED)
        when = git('show', '-s', '--format=%cI', sha).decode().strip()
        blob = git('rev-parse', sha + ':' + FEED).decode().strip()
        state = None
        exists = subprocess.run(['git', '-C', str(root), 'cat-file', '-e',
                                 sha + ':data/radar-state.json'], capture_output=True)
        if exists.returncode == 0:
            state = json.loads(git('show', sha + ':data/radar-state.json'))
        capture(history, parse_feed(data, state), when, sha, dict(feed_blob=blob, feed_sha256=hashlib.sha256(data).hexdigest()))
    history['migration'] = dict(base_commit=base, head_commit=git('rev-parse', head).decode().strip(),
        snapshots=len(commits), complete=True, reporting_status='unknown_pending',
        policy='No historical event is marked reported without a delivery receipt.')
    if base == BASE:
        baseline = [e for e in history['events'] if e['snapshot_id'] == base]
        if len(baseline) != 82 or history['snapshots'][0]['feed_blob'] != '78d9116ef6faee08b41dc5dada6c60e97cd26278':
            raise ValueError('Baseline does not match the explicitly reported 82 entries')
        acknowledge(history, [e['id'] for e in baseline], 'baseline-2026-11-06',
                    'Existing automation 6ae8879c8a748191acf204ba2ef41b12 explicitly declares these exact 82 baseline entries reported; configuration inspected 2026-11-25.',
                    history['snapshots'][0]['observed_at'])
        history['migration']['baseline_reported'] = 82
    return history


def apply_seen_dispatch(history, root, selection, run):
    commit = selection['snapshot_commit']
    if not COMMIT_ID.fullmatch(commit):
        raise ValueError('Expected an immutable snapshot commit')
    if run['event'] != 'workflow_dispatch' or run['head_branch'] != 'main':
        raise ValueError('Expected an authenticated GitHub Actions dispatch on main')
    git = ['git', '-C', str(root)]
    subprocess.run([*git, 'merge-base', '--is-ancestor', commit, 'HEAD'], check=True)
    snapshot = json.loads(subprocess.check_output([*git, 'show', f'{commit}:{DELTA}']))
    return confirm_seen(history, selection, snapshot, run)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('command', choices=['migrate', 'ack', 'seen'])
    p.add_argument('--root', type=Path, default=Path('.'))
    p.add_argument('--base', default=BASE)
    p.add_argument('--head', default='HEAD')
    p.add_argument('--receipt', type=Path)
    p.add_argument('--event', type=Path)
    p.add_argument('--run', type=Path)
    args = p.parse_args()
    path = args.root / HISTORY
    if args.command == 'migrate':
        if path.exists():
            raise ValueError('Refusing to overwrite existing history and receipts')
        history = migrate(args.root, args.base, args.head)
    else:
        history = json.loads(path.read_text(encoding='utf-8'))
        validate(history)
        if args.command == 'ack':
            acknowledge(history, **json.loads(args.receipt.read_text(encoding='utf-8')))
        else:
            event = json.loads(args.event.read_text(encoding='utf-8'))
            selection = json.loads(event['inputs']['selection'])
            run = json.loads(args.run.read_text(encoding='utf-8'))
            applied = apply_seen_dispatch(history, args.root, selection, run)
            print(f'{applied} Ereignisse neu als gesehen bestätigt.')
            if not applied:
                return
    for name, data in payloads(history).items():
        target = args.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    print(json.dumps(delta(history)['counts']))


if __name__ == '__main__':
    main()
