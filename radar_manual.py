"""Manual decision: confirm and archive all notices without a known deadline.

Run only on an explicit instruction of the user. It
- confirms every open event whose notice has no known deadline as seen
  (one traceable seen receipt with the exact event IDs), and
- adds every active notice without a known deadline to
  data/radar-manual-archive.json; the next radar run removes those notices from
  the active feed. A notice returns as soon as a source provides a deadline.

History, earlier confirmations and delivery receipts stay untouched.
"""
import argparse
import datetime as dt
import json
from pathlib import Path

import radar
import radar_history as h


def archive_unknown(history, archive, now, seen_id, actor, evidence, snapshot_commit=None):
    h.validate(history)
    at = dt.datetime.fromisoformat(now)
    events = {e['id']: e for e in history['events']}
    unknown = {key for key, r in history['records'].items()
               if h.sales_state(r['current'], at) == 'unknown_deadline'}
    selected = sorted(e['id'] for e in history['events'] if h.is_pending(e) and e['key'] in unknown)
    if any(r['seen_id'] == seen_id for r in history.get('seen_receipts', [])):
        raise ValueError('Seen receipt already exists')
    if selected:
        history.setdefault('seen_receipts', []).append(dict(
            seen_id=seen_id, event_ids=selected, seen_at=now, snapshot_commit=snapshot_commit,
            actor=actor, evidence=evidence))
        for eid in selected:
            events[eid].update(seen_at=now, seen_id=seen_id)
    known = {e['key'] for e in archive['entries']}
    added = []
    for key in sorted(unknown):
        record = history['records'][key]
        if record['current']['status'] != 'in_feed' or key in known:
            continue
        entry = dict(key=key, title=record['current']['title'], archived_at=now,
                     reason='Frist unbekannt; vom Nutzer als gelesen bestätigt und archiviert',
                     seen_id=seen_id)
        archive['entries'].append(entry)
        added.append(entry)
    h.validate(history)
    return selected, added


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--root', type=Path, default=Path('.'))
    p.add_argument('--now', required=True, help='ISO time with timezone')
    p.add_argument('--seen-id', required=True)
    p.add_argument('--actor', required=True)
    p.add_argument('--evidence', required=True)
    p.add_argument('--snapshot-commit')
    args = p.parse_args()
    history_path = args.root / h.HISTORY
    history = json.loads(history_path.read_text(encoding='utf-8'))
    archive_path = args.root / radar.MANUAL_ARCHIVE
    archive = (json.loads(archive_path.read_text(encoding='utf-8')) if archive_path.exists()
               else {'schema': 1, 'entries': []})
    selected, added = archive_unknown(history, archive, args.now, args.seen_id, args.actor, args.evidence,
                                     args.snapshot_commit)
    for name, data in h.payloads(history).items():
        (args.root / name).write_bytes(data)
    archive_path.write_text(json.dumps(archive, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'seen_events': len(selected), 'archived_notices': len(added)}))


if __name__ == '__main__':
    main()
