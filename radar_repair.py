"""Dry run of the service.bund.de correction against the current history.

Reads the structured service.bund.de JSON export for the 25 configured search
terms (or a saved copy), rebuilds the affected service.bund.de entries with the
corrected import and replays one capture on a COPY of the published history.
No production file is written. The report lists every affected record, the
reason, the corrected values and the effect on open events, and verifies that
no seen confirmation or delivery receipt changes.

The productive correction is the next regular radar run with the same code: it
performs exactly this capture on the live history.

    python radar_repair.py --out data/repair-reports/<name>          # live export
    python radar_repair.py --cache DIR --out DIR                     # saved export
"""
import argparse
import configparser
import copy
import datetime as dt
import json
from pathlib import Path
import time

import radar
import radar_history as rh
import service_feeds
from optirent_filter import canonical_key
from oeffentlichevergabe import BERLIN


def load_export(root, cache=None, save=None, sleep=time.sleep):
    cfg = configparser.ConfigParser()
    cfg.read(root / 'config.ini', encoding='utf-8')
    urls = [u.strip() for u in cfg.get('source001', 'url').strip('"').split(',') if u.strip()]
    found, errors = {}, []
    for index, (term, url) in enumerate(service_feeds.json_urls(urls)):
        name = term.replace(' ', '_') + '.json'
        try:
            if cache:
                data = (Path(cache) / name).read_bytes()
            else:
                if index:
                    sleep(service_feeds.CRAWL_DELAY)
                data = radar.request_bytes(url)
            if save:
                Path(save).mkdir(parents=True, exist_ok=True)
                (Path(save) / name).write_bytes(data)
            items = json.loads(data)
            if not isinstance(items, list):
                raise radar.IncompleteService('not a result list')
            for item in items:
                try:
                    row = radar.service_json_row(item, term)
                except radar.IncompleteService as exc:
                    errors.append(f'{term}: Eintrag {item.get("externalId") if isinstance(item, dict) else "?"}: {exc}')
                    continue
                key = canonical_key({'link': row['url']})
                if key in found:
                    found[key]['groups'] = sorted(set(found[key]['groups']) | {term})
                else:
                    found[key] = row
        except (OSError, ValueError) as exc:
            errors.append(f'{term}: {type(exc).__name__}: {exc}')
    return found, errors


def is_service(key):
    return key.startswith('https://service.bund.de/')


def plan(history, feed_bytes, state, export, now):
    """Build the observation the corrected radar would capture."""
    current = rh.parse_feed(feed_bytes, state)
    observed, report = [], []
    for row in current:
        record = history['records'].get(row['key'])
        merged = any('service.bund.de' not in s for s in row.get('sources') or [])
        if not is_service(row['key']) or merged:
            observed.append(row)
            continue
        new = export.get(row['key'])
        if new is None:
            # No longer returned by any search: the regular run drops it from the
            # active feed (left_feed, no cancellation, no report).
            report.append(dict(key=row['key'], title=row['title'], reason='not_in_export', state='not_in_feed'))
            continue
        end = dt.datetime.fromisoformat(new['deadline']) if new['deadline'] else None
        item = dict(new, rating='Prüfen', sources=[new['source']], links=[new['url']],
                    guid=canonical_key({'link': new['url']}),
                    reason='Treffer aus den service.bund.de-Suchfeeds.' if end else
                    'Treffer aus service.bund.de; fehlende Fristen und Einzelheiten bitte in der Originalquelle prüfen.')
        if end and end <= now:
            item['reason'] = 'Treffer aus den service.bund.de-Suchfeeds; Angebotsfrist abgelaufen.'
        parsed = rh.parse_feed(radar.rss_bytes([item], now), state)[0]
        state_name = 'unknown_deadline' if not end else ('expired' if end <= now else 'active')
        if state_name == 'expired':
            parsed.update(status='not_in_feed', rss_present=False, source_status='Abgelaufen')
        observed.append(parsed)
        old = (record or {}).get('current') or row
        report.append(dict(key=row['key'], title=row['title'], state=state_name,
                           reason=('Frist nachweislich abgelaufen' if state_name == 'expired' else
                                   'Frist läuft' if state_name == 'active' else 'Frist im Export nicht angegeben'),
                           before=dict(buyer=old.get('buyer'), location=old.get('location'), deadline=old.get('deadline')),
                           after=dict(buyer=parsed.get('buyer'), location=parsed.get('location'),
                                      deadline=parsed.get('deadline'), external_id=parsed.get('external_id'))))
    keys = {r['key'] for r in observed}
    # Records outside the RSS feed that the regular run re-adds unchanged.
    for record in history['records'].values():
        if record['current']['status'] in ('ted_only', 'evergabe_only') and record['key'] not in keys:
            observed.append(copy.deepcopy(record['current']))
    return observed, report


def counts(history, at):
    d = rh.delta(history)
    return dict(records=len(history['records']),
                in_feed=sum(r['current']['status'] == 'in_feed' for r in history['records'].values()),
                in_feed_known_deadline=sum(r['current']['status'] == 'in_feed' and rh.sales_state(r['current'], at) == 'active'
                                           for r in history['records'].values()),
                in_feed_unknown_deadline=sum(r['current']['status'] == 'in_feed' and rh.sales_state(r['current'], at) == 'unknown_deadline'
                                             for r in history['records'].values()),
                pending_events=d['counts']['pending_events'],
                seen_events=d['counts']['seen_events'],
                reported_events=sum(bool(e['reported_at']) for e in history['events']),
                archived_events=sum(bool(e.get('archived')) for e in history['events']),
                events=len(history['events']))


def dry_run(root, export, export_errors, now):
    history = json.loads((root / rh.HISTORY).read_text(encoding='utf-8'))
    rh.validate(history)
    state = json.loads((root / 'data/radar-state.json').read_text(encoding='utf-8'))
    feed = (root / rh.FEED).read_bytes()
    before_history = copy.deepcopy(history)
    before = counts(history, now)
    before_pending = {e['id'] for e in history['events'] if rh.is_pending(e)}
    observed, records = plan(history, feed, state, export, now)
    simulated = copy.deepcopy(history)
    rh.capture(simulated, observed, now.isoformat(), 'dry-run:' + now.isoformat(), {'dry_run': True})
    rh.validate(simulated)
    after = counts(simulated, now)
    old_ids = {e['id'] for e in before_history['events']}
    new_events = [e for e in simulated['events'] if e['id'] not in old_ids]
    archived = [e for e in simulated['events'] if e.get('archived') and e['id'] in before_pending]
    # Invariants: confirmations and receipts are preserved exactly.
    events_after = {e['id']: e for e in simulated['events']}
    lost_seen = [e['id'] for e in before_history['events']
                 if (e.get('seen_at'), e.get('seen_id'), e['reported_at'], e['receipt_id']) !=
                 (events_after[e['id']].get('seen_at'), events_after[e['id']].get('seen_id'),
                  events_after[e['id']]['reported_at'], events_after[e['id']]['receipt_id'])]
    by_key = {}
    for e in archived:
        by_key.setdefault(e['key'], []).append(e['id'])
    for item in records:
        item['archived_open_events'] = by_key.pop(item['key'], [])
    others = [dict(key=k, title=simulated['records'][k]['current']['title'], reason='Frist nachweislich abgelaufen (andere Quelle)',
                   state='expired', deadline=simulated['records'][k]['current'].get('deadline'), archived_open_events=v)
              for k, v in sorted(by_key.items())]
    corrected = [r for r in records if r.get('before') and r['before'] != {k: r['after'][k] for k in r['before']}]
    return dict(
        generated_at=now.isoformat(), mode='dry-run', history_snapshot=before_history['snapshots'][-1]['id'],
        export_terms_failed=export_errors, export_notices=len(export),
        before=before, after=after,
        new_events=[dict(id=e['id'], key=e['key'], kind=e['kind'], report_required=e['report_required'],
                         changed_fields=e['changed_fields'], archived=bool(e.get('archived'))) for e in new_events],
        new_reportable_events=sum(e['report_required'] for e in new_events),
        archived_open_events=len(archived),
        corrected_records=len(corrected),
        corrected_deadlines=sum(r['before']['deadline'] != r['after']['deadline'] for r in corrected),
        corrected_buyer_or_location=sum((r['before']['buyer'], r['before']['location']) !=
                                        (r['after']['buyer'], r['after']['location']) for r in corrected),
        lost_confirmations=lost_seen,
        service_records=records, other_expired_records=others)


def markdown(report):
    b, a = report['before'], report['after']
    lines = ['# Dry-Run: Bereinigung service.bund.de', '',
             f"Erstellt: {report['generated_at']} · Historienstand: `{report['history_snapshot']}`", '',
             '| Kennzahl | vorher | nachher (simuliert) |', '|---|---:|---:|']
    for key, label in (('in_feed', 'Aktive Einträge (RSS)'), ('in_feed_known_deadline', 'davon mit laufender Frist'),
                       ('in_feed_unknown_deadline', 'davon Frist unbekannt'), ('pending_events', 'Offene Meldungen'),
                       ('seen_events', 'Gesehen-Bestätigungen'), ('reported_events', 'Zustellbestätigungen'),
                       ('archived_events', 'Technisch archivierte Ereignisse'), ('records', 'Historische Datensätze')):
        lines.append(f'| {label} | {b[key]} | {a[key]} |')
    lines += ['', f"- Neue Ereignisse: {len(report['new_events'])}, davon meldepflichtig: {report['new_reportable_events']}",
              f"- Archivierte offene Ereignisse: {report['archived_open_events']}",
              f"- Korrigierte Datensätze: {report['corrected_records']} (Fristen {report['corrected_deadlines']}, "
              f"Vergabestelle/Ort {report['corrected_buyer_or_location']})",
              f"- Veränderte Bestätigungen: {len(report['lost_confirmations'])} (muss 0 sein)",
              f"- Fehlgeschlagene Suchbegriffe: {len(report['export_terms_failed'])}", '',
              '## service.bund.de-Datensätze', '', '| Zustand | Titel | Frist vorher → nachher | Vergabestelle nachher | archiviert |',
              '|---|---|---|---|---:|']
    for r in sorted(report['service_records'], key=lambda r: (r['state'], r['title'])):
        before = (r.get('before') or {}).get('deadline') or '—'
        after = (r.get('after') or {}).get('deadline') or '—'
        buyer = (r.get('after') or {}).get('buyer') or '—'
        title = r['title'].replace('|', '/')
        lines.append(f"| {r['state']} | {title} | {before} → {after} | {buyer.replace('|', '/')} | {len(r['archived_open_events'])} |")
    if report['other_expired_records']:
        lines += ['', '## Weitere nachweislich abgelaufene Datensätze mit offenen Ereignissen', '',
                  '| Titel | Frist | archiviert |', '|---|---|---:|']
        for r in report['other_expired_records']:
            lines.append(f"| {r['title'].replace('|', '/')} | {r['deadline']} | {len(r['archived_open_events'])} |")
    return '\n'.join(lines) + '\n'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--root', type=Path, default=Path('.'))
    p.add_argument('--cache')
    p.add_argument('--save-cache')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--now')
    args = p.parse_args()
    now = dt.datetime.fromisoformat(args.now) if args.now else dt.datetime.now(BERLIN)
    export, errors = load_export(args.root, args.cache, args.save_cache)
    if not export:
        raise SystemExit('No service.bund.de export could be read: ' + '; '.join(errors[:3]))
    report = dry_run(args.root, export, errors, now)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'dry-run.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (args.out / 'dry-run.md').write_text(markdown(report), encoding='utf-8')
    print(markdown(report).split('## service.bund.de')[0])
    if report['lost_confirmations']:
        raise SystemExit('Dry run would change existing confirmations')


if __name__ == '__main__':
    main()
