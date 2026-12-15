"""Fail the workflow if the published radar's sources are not current."""
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo


def problems(status, now):
    today = now.astimezone(ZoneInfo('Europe/Berlin')).date()
    target = today - dt.timedelta(days=1)
    errors = []
    service_read = (status.get('service_status') == 'partial'
                    and status.get('service_feed_count') == 25
                    and status.get('service_error') is None)
    if status.get('service_status') != 'complete' and not service_read:
        errors.append('service.bund.de: status is not complete')
    try:
        updated = dt.datetime.fromisoformat(status['updated_at'])
        if updated.tzinfo is None or updated.astimezone(ZoneInfo('Europe/Berlin')).date() != today:
            errors.append('Radar snapshot is not from today in Berlin')
    except (KeyError, TypeError, ValueError):
        errors.append('Missing or invalid radar update timestamp')
    for label, status_key, through_key in (
        ('öffentlichevergabe.de', 'ov_status', 'through'),
        ('TED', 'ted_status', 'ted_through'),
    ):
        if status.get(status_key) != 'complete':
            errors.append(f'{label}: status is not complete')
        try:
            if dt.date.fromisoformat(status[through_key]) < target:
                errors.append(f'{label}: coverage is older than {target}')
        except (KeyError, TypeError, ValueError):
            errors.append(f'{label}: missing or invalid coverage date')
    if 'evergabe_status' in status:
        if status['evergabe_status'] != 'complete':
            errors.append('evergabe-online.de: status is not complete')
        try:
            checked = dt.datetime.fromisoformat(status['evergabe_through'])
            if checked.tzinfo is None or checked.astimezone(ZoneInfo('Europe/Berlin')).date() != today:
                errors.append('evergabe-online.de: public search snapshot is not from today')
        except (KeyError, TypeError, ValueError):
            errors.append('evergabe-online.de: missing or invalid search timestamp')
    return errors


if __name__ == '__main__':
    data = json.loads(Path('docs/radar-status.json').read_text(encoding='utf-8'))
    failures = problems(data, dt.datetime.now(dt.timezone.utc))
    if failures:
        raise SystemExit('\n'.join(failures))
    if data.get('service_status') == 'partial':
        print('::warning::service.bund.de: nicht alle Suchen gelesen; letzter bekannter Bestand für fehlgeschlagene Suchen.')
    if data.get('service_unknown_deadlines'):
        print(f"::notice::service.bund.de: {data['service_unknown_deadlines']} Bekanntmachungen ohne Angebotsfrist im Export (Prüfgruppe).")
    print('Radar snapshot and source watermarks are current.')
