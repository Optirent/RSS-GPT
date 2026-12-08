"""Fail the workflow if the published radar's sources are not current."""
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo


def problems(status, now):
    today = now.astimezone(ZoneInfo('Europe/Berlin')).date()
    target = today - dt.timedelta(days=1)
    errors = []
    if status.get('service_status') != 'complete':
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
    return errors


if __name__ == '__main__':
    data = json.loads(Path('docs/radar-status.json').read_text(encoding='utf-8'))
    failures = problems(data, dt.datetime.now(dt.timezone.utc))
    if failures:
        raise SystemExit('\n'.join(failures))
    print('Radar snapshot and both source watermarks are current.')
