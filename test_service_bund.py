"""service.bund.de JSON import, deadline classification, archiving and repair."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import evergabe
import radar
import radar_history as h
import radar_repair
from oeffentlichevergabe import BERLIN
from optirent_filter import canonical_key

URL = ('https://service.bund.de/ausschreibungen/ausschreibungen-detail?tx_tenders_tenders%5Baction%5D=tenderShow'
       '&tx_tenders_tenders%5Bcontroller%5D=Tender&tx_tenders_tenders%5BtenderUid%5D={uid}&cHash=13cd8216786c480bd402c08344353498')
# Public JSON export entry of "Reinraum für EM Labor" (service.bund.de, 15.12.2026).
REINRAUM = {
    'externalId': 'E97752359', 'title': 'Reinraum für EM Labor', 'slug': 'reinraum-fuer-em-labor',
    'remark': '<div><p><strong>d) Art des Auftrags:</strong> Reinraum für EM Labor</p><p><strong>e) Ort der Ausführung:'
              '</strong></p><p>Münchener Straße 20</p><p>82234 Wessling</p></div>',
    'creationDate': '2026-10-01T00:00:00+02:00', 'category': 'Lieferleistungen', 'procurementRegulation': 'UVgO',
    'tenderScope': 'National', 'place': 'Köln', 'postalCode': None, 'state': None,
    'contractingAuthority': 'Deutsches Zentrum für Luft- und Raumfahrt e.V. (DLR)',
    'documentRequestDeadline': '2026-11-02T10:00:00+01:00', 'bidDeadline': '2026-11-02T10:00:00+01:00',
    'cpv': '', 'detailUrl': URL.format(uid=22025)}
NOW = dt.datetime(2026, 12, 15, 9, tzinfo=BERLIN)
KEY = canonical_key({'link': REINRAUM['detailUrl']})


def item(**changes):
    value = copy.deepcopy(REINRAUM)
    value.update(changes)
    return value


def feed_row(source_item, now=NOW, status=None):
    """History row exactly as the radar derives it from the generated RSS."""
    row = radar.service_json_row(source_item, 'Raumcontainer')
    entry = dict(row, rating='Prüfen', reason='Treffer', sources=[row['source']], links=[row['url']],
                 guid=canonical_key({'link': row['url']}))
    parsed = h.parse_feed(radar.rss_bytes([entry], now))[0]
    if status:
        parsed.update(status=status, rss_present=False, source_status='Abgelaufen')
    return parsed


def broken_row():
    """The defective record stored on 14.12.2026 (labels as values, no deadline)."""
    return dict(key=KEY, notice_id=None, lot_id=None, rss_guid=KEY, title='Reinraum für EM Labor', rating='Prüfen',
                buyer='Erfüllungsort:', location='Angebotsfrist: Keine Frist angegeben – prüfen', procedure_id=None,
                deadline='Keine Frist angegeben – prüfen', publication='Thu, 01 Oct 2026 00:00:00 +0200',
                description='Prüfen – Treffer aus service.bund.de; Vergabestelle: Erfüllungsort: Angebotsfrist: Keine Frist',
                original_source=REINRAUM['detailUrl'], sources=[REINRAUM['detailUrl']], status='in_feed')


def run_meta(created='2026-12-15T08:00:00+01:00', run_id=1):
    return dict(created_at=created, id=run_id, actor={'login': 'reader'}, html_url='https://example.test/run')


class ServiceJsonTests(unittest.TestCase):
    def test_reinraum_extraction(self):
        row = radar.service_json_row(REINRAUM, 'Raumcontainer')
        self.assertEqual(row['title'], 'Reinraum für EM Labor')
        self.assertEqual(row['buyer'], 'Deutsches Zentrum für Luft- und Raumfahrt e.V. (DLR)')
        self.assertEqual(row['location'], 'Köln')
        self.assertEqual(row['deadline'], '2026-11-02T10:00:00+01:00')
        self.assertTrue(row['deadline_has_time'])
        self.assertEqual(row['deadline_kind'], 'Angebotsfrist')
        self.assertEqual(row['external_id'], 'E97752359')
        self.assertEqual(row['publication'], '2026-10-01T00:00:00+02:00')
        self.assertEqual(row['url'], REINRAUM['detailUrl'])  # full link incl. cHash
        self.assertIn('Wessling', row['description'])
        history_row = feed_row(REINRAUM)
        self.assertEqual((history_row['buyer'], history_row['location'], history_row['deadline'], history_row['external_id']),
                         (row['buyer'], 'Köln', '02.11.2026 10:00', 'E97752359'))

    def test_labels_are_never_stored_as_values(self):
        row = radar.service_json_row(item(contractingAuthority='Erfüllungsort:', place='Angebotsfrist: 01.01.2027'), 'x')
        self.assertEqual((row['buyer'], row['location']), ('', ''))
        entry = dict(row, rating='Prüfen', reason='', sources=['service.bund.de'], links=[row['url']], guid=KEY)
        parsed = h.parse_feed(radar.rss_bytes([entry], NOW))[0]
        self.assertIsNone(parsed['buyer'])
        self.assertIsNone(parsed['location'])

    def test_future_deadline_is_active(self):
        future = item(bidDeadline='2027-01-15T12:00:00+01:00')
        rows, _ = radar.merge_rows([], [radar.service_json_row(future, 'x')], NOW)
        self.assertEqual([(r['status'], r['deadline']) for r in rows], [('Aktuell', '2027-01-15T12:00:00+01:00')])

    def test_expired_deadline_leaves_active_feed(self):
        rows, _ = radar.merge_rows([], [radar.service_json_row(REINRAUM, 'x')], NOW)
        self.assertEqual(rows, [])

    def test_date_only_deadline_keeps_no_invented_time(self):
        row = radar.service_json_row(item(bidDeadline='2026-12-15T00:00:00+01:00'), 'x')
        self.assertFalse(row['deadline_has_time'])
        self.assertEqual(row['deadline'], '2026-12-15T23:59:59+01:00')
        entry = dict(row, rating='Prüfen', reason='', sources=['s'], links=[row['url']], guid=KEY)
        self.assertIn('15.12.2026 (ohne Uhrzeit)', radar.description_html(entry))
        self.assertEqual(len(radar.merge_rows([], [row], NOW.replace(hour=20))[0]), 1)
        self.assertEqual(len(radar.merge_rows([], [row], NOW + dt.timedelta(days=1))[0]), 0)
        self.assertEqual(h.sales_state({'deadline': '15.12.2026 (ohne Uhrzeit)'}, NOW.replace(hour=23)), 'active')
        self.assertEqual(h.sales_state({'deadline': '15.12.2026 (ohne Uhrzeit)'}, NOW + dt.timedelta(days=1)), 'expired')

    def test_unknown_deadline_is_review_not_expired(self):
        row = radar.service_json_row(item(bidDeadline=None), 'x')
        rows, _ = radar.merge_rows([], [row], NOW)
        self.assertEqual(rows[0]['status'], 'Status prüfen')
        self.assertEqual(h.sales_state({'deadline': None}, NOW), 'unknown_deadline')
        self.assertEqual(h.sales_state({'deadline': 'Keine Frist angegeben – prüfen'}, NOW), 'unknown_deadline')

    def test_invalid_structure_is_rejected(self):
        with self.assertRaises(radar.IncompleteService):
            radar.service_json_row({'title': 'x'}, 'x')
        with self.assertRaises(radar.IncompleteService):
            radar.service_json_row(item(detailUrl='https://example.test/x'), 'x')
        with self.assertRaises(radar.IncompleteService):
            radar.service_json_row(item(bidDeadline='morgen'), 'x')


class ServiceRefreshTests(unittest.TestCase):
    def setUp(self):
        terms = [('Raumcontainer', radar.service_feeds.JSON_BASE + '?q=Raumcontainer'),
                 ('Modulbau', radar.service_feeds.JSON_BASE + '?q=Modulbau')]
        patcher = patch('radar.service_feeds.json_urls', return_value=terms)
        patcher.start()
        self.addCleanup(patcher.stop)

    def urls(self):
        return []

    def test_partial_failure_keeps_rows_of_failed_search_and_complete_watermark(self):
        old = dict(radar.service_json_row(item(detailUrl=URL.format(uid=1), bidDeadline='2027-02-01T10:00:00+01:00'), 'Modulbau'))
        state = {'service': {canonical_key({'link': old['url']}): old},
                 'service_meta': {'last_complete': '2026-12-14T06:00:00+01:00'}}

        def fetch(url):
            if 'Modulbau' in url:
                raise URLError('offline')
            return json.dumps([REINRAUM]).encode()
        with patch('radar.request_bytes', side_effect=fetch):
            radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=lambda s: None)
        self.assertEqual(set(state['service']), {KEY, canonical_key({'link': old['url']})})
        meta = state['service_meta']
        self.assertFalse(meta['complete'])
        self.assertEqual(meta['queries_ok'], 1)
        self.assertEqual(meta['last_complete'], '2026-12-14T06:00:00+01:00')
        self.assertTrue(any('Modulbau' in e for e in meta['errors']))

    def test_complete_read_honours_crawl_delay_and_sets_watermark(self):
        state = {'service': {}}
        sleeps = []
        with patch('radar.request_bytes', return_value=json.dumps([REINRAUM]).encode()):
            radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=sleeps.append)
        self.assertEqual(sleeps, [30])
        self.assertTrue(state['service_meta']['complete'])
        self.assertEqual(state['service_meta']['last_complete'], NOW.isoformat())
        self.assertEqual(state['service'][KEY]['groups'], ['Modulbau', 'Raumcontainer'])

    def test_one_unreadable_entry_is_skipped_and_marks_partial(self):
        state = {'service': {}}
        body = json.dumps([REINRAUM, item(detailUrl='https://example.test/fremd', externalId='BAD')]).encode()
        with patch('radar.request_bytes', return_value=body):
            radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=lambda s: None)
        self.assertEqual(set(state['service']), {KEY})
        self.assertFalse(state['service_meta']['complete'])
        self.assertEqual(state['service_meta']['queries_ok'], 2)
        self.assertTrue(any('BAD' in e for e in state['service_meta']['errors']))
        self.assertNotIn('last_complete', state['service_meta'])

    def test_total_failure_raises_and_preserves_state(self):
        state = {'service': {'k': {'groups': ['Raumcontainer']}}}
        before = copy.deepcopy(state)
        with patch('radar.request_bytes', return_value=b'<html>not json</html>'):
            with self.assertRaises(radar.IncompleteService):
                radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=lambda s: None)
        self.assertEqual(state, before)

    def test_repeated_identical_import_is_idempotent(self):
        state = {'service': {}}
        with patch('radar.request_bytes', return_value=json.dumps([REINRAUM]).encode()):
            radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=lambda s: None)
            first = copy.deepcopy(state['service'])
            radar.refresh_service(state, self.urls(), NOW, Path('none'), sleep=lambda s: None)
        self.assertEqual(state['service'], first)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.h = h.initial()

    def capture(self, rows, when, sid):
        h.capture(self.h, rows, when.isoformat(), sid)

    def test_technical_correction_creates_no_event_and_is_logged(self):
        self.capture([broken_row()], NOW - dt.timedelta(days=1), 's1')
        future = feed_row(item(bidDeadline='2027-01-15T12:00:00+01:00'))
        self.capture([future], NOW, 's2')
        self.assertEqual(len(self.h['events']), 1)
        record = self.h['records'][KEY]
        self.assertEqual(record['current']['buyer'], 'Deutsches Zentrum für Luft- und Raumfahrt e.V. (DLR)')
        fields = record['corrections'][0]['fields']
        self.assertEqual(fields['buyer'], {'before': 'Erfüllungsort:', 'after': record['current']['buyer']})
        self.assertIn('deadline', fields)
        pending = h.delta(self.h)['pending_events']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['current']['location'], 'Köln')
        self.assertEqual(pending[0]['sales_state'], 'active')

    def test_leaked_label_of_record_outside_feed_is_blanked_without_event(self):
        self.capture([broken_row()], NOW - dt.timedelta(days=1), 's1')
        self.capture([], NOW, 's2')
        record = self.h['records'][KEY]
        self.assertEqual(record['current']['buyer'], '')
        self.assertEqual(record['corrections'][-1]['fields']['buyer'],
                         {'before': 'Erfüllungsort:', 'after': ''})
        kinds = [e['kind'] for e in self.h['events']]
        self.assertEqual(kinds, ['new', 'left_feed'])
        pending = h.delta(self.h)['pending_events']
        self.assertEqual(len(pending), 1)  # unknown deadline stays open
        self.assertEqual(pending[0]['sales_state'], 'unknown_deadline')
        self.capture([], NOW + dt.timedelta(hours=1), 's3')
        self.assertEqual(len(record['corrections']), 1)  # idempotent

    def test_correction_to_proven_past_deadline_archives_without_seen(self):
        self.capture([broken_row()], NOW - dt.timedelta(days=1), 's1')
        eid = self.h['events'][0]['id']
        self.capture([feed_row(REINRAUM, status='not_in_feed')], NOW, 's2')
        event = next(e for e in self.h['events'] if e['id'] == eid)
        self.assertFalse(event['report_required'])
        self.assertEqual(event['archived']['reason'], 'deadline_expired')
        self.assertEqual(event['archived']['deadline'], '02.11.2026 10:00')
        self.assertIsNone(event.get('seen_at'))
        self.assertIsNone(event['reported_at'])
        self.assertEqual(h.delta(self.h)['pending_events'], [])
        self.assertEqual(self.h['events'][-1]['kind'], 'left_feed')
        self.assertFalse(self.h['events'][-1]['report_required'])
        h.validate(self.h)

    def test_extension_after_expiry_reopens_as_new_change(self):
        self.capture([feed_row(item(bidDeadline='2026-12-10T10:00:00+01:00'))], NOW - dt.timedelta(days=10), 's1')
        first = self.h['events'][0]['id']
        self.capture([feed_row(item(bidDeadline='2026-12-10T10:00:00+01:00'), status='not_in_feed')], NOW, 's2')
        self.assertTrue(self.h['events'][0]['archived'])
        extended = feed_row(item(bidDeadline='2027-01-20T10:00:00+01:00'))
        self.capture([extended], NOW + dt.timedelta(hours=1), 's3')
        pending = h.delta(self.h)['pending_events']
        self.assertEqual(len(pending), 1)
        self.assertNotEqual(pending[0]['id'], first)
        self.assertEqual(pending[0]['kind'], 'reappeared')
        self.assertIn('deadline', pending[0]['changed_fields'])
        self.assertTrue(pending[0]['report_required'])
        self.assertTrue(next(e for e in self.h['events'] if e['id'] == first)['archived'])

    def test_extension_of_active_tender_is_reported(self):
        self.capture([feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00'))], NOW, 's1')
        self.capture([feed_row(item(bidDeadline='2027-01-20T10:00:00+01:00'))], NOW + dt.timedelta(hours=1), 's2')
        self.assertEqual(self.h['events'][-1]['kind'], 'changed')
        self.assertEqual(self.h['events'][-1]['changed_fields'], ['deadline'])
        self.assertEqual(len(h.delta(self.h)['pending_events']), 2)

    def test_business_change_is_reported(self):
        self.capture([feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00'))], NOW, 's1')
        changed = feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00', title='Reinraum für EM Labor – 2. Ausschreibung'))
        self.capture([changed], NOW + dt.timedelta(hours=1), 's2')
        self.assertEqual(self.h['events'][-1]['kind'], 'changed')
        self.assertIn('title', self.h['events'][-1]['changed_fields'])

    def test_unknown_deadline_events_stay_open(self):
        self.capture([feed_row(item(bidDeadline=None))], NOW - dt.timedelta(days=60), 's1')
        self.capture([feed_row(item(bidDeadline=None))], NOW, 's2')
        pending = h.delta(self.h)['pending_events']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['sales_state'], 'unknown_deadline')

    def test_age_alone_never_archives(self):
        self.capture([feed_row(item(bidDeadline=None, creationDate='2025-01-01T00:00:00+01:00'))], NOW, 's1')
        self.assertEqual(len(h.delta(self.h)['pending_events']), 1)

    def test_seen_confirmation_is_preserved_by_archiving(self):
        self.capture([feed_row(item(bidDeadline='2026-12-15T10:00:00+01:00'))], NOW - dt.timedelta(days=1), 's1')
        snapshot = h.delta(self.h)
        eid = snapshot['pending_events'][0]['id']
        h.confirm_seen(self.h, dict(snapshot_commit='a' * 40, mode='single', event_ids=[eid]), snapshot, run_meta())
        self.capture([feed_row(item(bidDeadline='2026-12-15T10:00:00+01:00'), status='not_in_feed')],
                     NOW + dt.timedelta(hours=2), 's2')
        event = self.h['events'][0]
        self.assertEqual(event['seen_id'], 'github-actions:1')
        self.assertTrue(event['report_required'])
        self.assertNotIn('archived', event)
        h.validate(self.h)

    def test_lots_are_archived_independently(self):
        ov = dict(key='ov:n1:LOT-0001', notice_id='n1', lot_id='LOT-0001', rss_guid='ov:n1:LOT-0001', title='Container',
                  status='in_feed', deadline='2026-12-01T10:00:00+01:00', procedure_id='P1')
        lot2 = dict(ov, key='ov:n1:LOT-0002', lot_id='LOT-0002', rss_guid='ov:n1:LOT-0002', deadline='2027-01-10T10:00:00+01:00')
        self.capture([ov, lot2], NOW, 's1')
        self.assertEqual(len(self.h['records']), 2)
        pending = h.delta(self.h)['pending_events']
        self.assertEqual([e['key'] for e in pending], ['ov:n1:LOT-0002'])

    def test_repeated_capture_is_idempotent(self):
        row = feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00'))
        self.capture([broken_row()], NOW - dt.timedelta(days=1), 's1')
        self.capture([row], NOW, 's2')
        state = copy.deepcopy(self.h)
        self.capture([row], NOW + dt.timedelta(hours=1), 's3')
        self.assertEqual(self.h['events'], state['events'])
        self.assertEqual(self.h['records'][KEY]['corrections'], state['records'][KEY]['corrections'])

    def test_confirmations_match_archived_queue_and_worker_invariant(self):
        expired = feed_row(item(bidDeadline='2026-12-10T10:00:00+01:00'))
        active = feed_row(item(detailUrl=URL.format(uid=2), bidDeadline='2027-01-10T10:00:00+01:00'))
        self.capture([expired, active], NOW - dt.timedelta(days=10), 's1')
        self.capture([feed_row(item(bidDeadline='2026-12-10T10:00:00+01:00'), status='not_in_feed'), active], NOW, 's2')
        snapshot = h.delta(self.h)
        open_ids = [e['id'] for e in snapshot['pending_events']]
        # The external seen service counts open events itself:
        worker_pending = [e for e in self.h['events'] if e['report_required'] and not e.get('seen_at') and not e['reported_at']]
        self.assertEqual(len(worker_pending), len(open_ids))
        archived_id = next(e['id'] for e in self.h['events'] if e.get('archived'))
        with self.assertRaises(ValueError):
            h.confirm_seen(self.h, dict(snapshot_commit='b' * 40, mode='single', event_ids=[archived_id]), snapshot, run_meta())
        self.assertEqual(h.confirm_seen(self.h, dict(snapshot_commit='b' * 40, mode='all', event_ids=open_ids),
                                        snapshot, run_meta(run_id=2)), 1)
        self.assertEqual(h.delta(self.h)['pending_events'], [])

    def test_bulk_confirmation_does_not_include_later_events(self):
        self.capture([feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00'))], NOW, 's1')
        snapshot = h.delta(self.h)
        selection = dict(snapshot_commit='c' * 40, mode='all', event_ids=[e['id'] for e in snapshot['pending_events']])
        # A radar update arrives between page load and confirmation.
        self.capture([feed_row(item(bidDeadline='2027-01-10T10:00:00+01:00')),
                      feed_row(item(detailUrl=URL.format(uid=3), bidDeadline='2027-01-12T10:00:00+01:00'))],
                     NOW + dt.timedelta(minutes=5), 's2')
        h.confirm_seen(self.h, selection, snapshot, run_meta('2026-12-15T09:10:00+01:00'))
        pending = h.delta(self.h)['pending_events']
        self.assertEqual(len(pending), 1)
        self.assertIn('tenderUid%5D=3', pending[0]['key'])


class RepairTests(unittest.TestCase):
    def test_dry_run_reports_without_spurious_events_or_lost_confirmations(self):
        history = h.initial()
        seen_row = dict(broken_row(), key=canonical_key({'link': URL.format(uid=5)}), rss_guid=canonical_key({'link': URL.format(uid=5)}),
                        original_source=URL.format(uid=5), sources=[URL.format(uid=5)], title='Gesehen')
        rows = [broken_row(), seen_row,
                dict(broken_row(), key=canonical_key({'link': URL.format(uid=6)}), rss_guid=canonical_key({'link': URL.format(uid=6)}),
                     original_source=URL.format(uid=6), sources=[URL.format(uid=6)], title='Läuft')]
        h.capture(history, rows, '2026-12-14T11:21:25+01:00', 's1')
        snapshot = h.delta(history)
        seen_id = next(e['id'] for e in snapshot['pending_events'] if e['after']['title'] == 'Gesehen')
        h.confirm_seen(history, dict(snapshot_commit='d' * 40, mode='single', event_ids=[seen_id]), snapshot, run_meta())
        export = {}
        for uid, deadline, title in ((22025, '2026-11-02T10:00:00+01:00', 'Reinraum für EM Labor'),
                                     (5, '2026-11-20T10:00:00+01:00', 'Gesehen'), (6, '2027-01-08T12:00:00+01:00', 'Läuft')):
            row = radar.service_json_row(item(detailUrl=URL.format(uid=uid), bidDeadline=deadline, title=title), 'x')
            export[canonical_key({'link': row['url']})] = row
        feed_items = [dict(radar.service_json_row(item(detailUrl=URL.format(uid=u), bidDeadline=None, title=t), 'x'),
                           rating='Prüfen', reason='', sources=['service.bund.de'], links=[URL.format(uid=u)],
                           guid=canonical_key({'link': URL.format(uid=u)}))
                      for u, t in ((22025, 'Reinraum für EM Labor'), (5, 'Gesehen'), (6, 'Läuft'))]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'docs').mkdir()
            (root / 'data').mkdir()
            (root / h.HISTORY).write_text(json.dumps(history), encoding='utf-8')
            (root / h.FEED).write_bytes(radar.rss_bytes(feed_items, NOW))
            (root / 'data/radar-state.json').write_text('{}', encoding='utf-8')
            before = (root / h.HISTORY).read_bytes()
            report = radar_repair.dry_run(root, export, [], NOW)
            self.assertEqual((root / h.HISTORY).read_bytes(), before)  # nothing written
        self.assertEqual(report['new_reportable_events'], 0)
        self.assertEqual(report['lost_confirmations'], [])
        self.assertEqual(report['before']['pending_events'], 2)
        self.assertEqual(report['after']['pending_events'], 1)
        self.assertEqual(report['archived_open_events'], 1)
        self.assertEqual(report['after']['seen_events'], 1)
        self.assertEqual(report['corrected_deadlines'], 3)
        states = {r['title']: r['state'] for r in report['service_records']}
        self.assertEqual(states, {'Reinraum für EM Labor': 'expired', 'Gesehen': 'expired', 'Läuft': 'active'})
        self.assertIn('Dry-Run', radar_repair.markdown(report))


class EvergabeFailureTests(unittest.TestCase):
    fields = ['Lieferung Sanitärcontainer, Los 02', 'R', 'Stadt', 'Ort', 'National', '', '']

    def detail(self):
        from test_evergabe import detail
        return detail('<div class="nat-form"></div>')

    def test_http_error_on_one_notice_is_isolated_and_retried(self):
        portal = Mock()
        def get(path):
            if 'id=912851' in path:
                raise evergabe.IncompleteEvergabe('HTTP 500') from HTTPError(path, 500, 'error', {}, None)
            return self.detail(), ''
        portal.get.side_effect = get
        with patch('evergabe.search', return_value={'912851': self.fields, '20': self.fields}):
            result = evergabe.refresh([], portal, {'through': 'old'})
        self.assertEqual(set(result['pending_details']), {'912851'})
        self.assertIn('HTTP 500', result['pending_details']['912851']['error'])
        self.assertEqual(result['details_read'], 1)
        self.assertEqual(result['through'], 'old')  # last complete read not advanced
        self.assertIn('20', {r['portal_id'] for r in result['rows'].values()})

    def test_no_readable_notice_page_keeps_last_inventory(self):
        portal = Mock()
        portal.get.return_value = ('<html>changed layout</html>', '')
        with patch('evergabe.search', return_value={'1': self.fields, '2': self.fields}):
            with self.assertRaisesRegex(evergabe.IncompleteEvergabe, 'No e-Vergabe notice page'):
                evergabe.refresh([], portal, {'through': 'old'})


class PageTests(unittest.TestCase):
    def test_page_has_review_view_archive_state_and_filters(self):
        status = dict(updated_at=NOW.isoformat(), updated_at_display='x', through='2026-12-14', ov_status='complete',
                      ted_through='2026-12-14', ted_status='complete', service_status='complete',
                      service_unknown_deadlines=4)
        page = radar.page_html(status).decode('utf-8')
        self.assertIn('<option value="pruefen">Frist unbekannt – prüfen</option>', page)
        self.assertIn('<option value="archiv">Archiv (Historie)</option>', page)
        self.assertIn('Technisch archiviert am', page)
        self.assertIn('id="deadline-filter"', page)
        self.assertIn('4 Bekanntmachungen ohne Angebotsfrist im Export', page)
        self.assertIn('Alle offenen Meldungen als gesehen markieren', page)


if __name__ == '__main__':
    unittest.main()


class ManualArchiveTests(unittest.TestCase):
    def setUp(self):
        self.h = h.initial()
        unknown = feed_row(item(bidDeadline=None, detailUrl=URL.format(uid=1), externalId='U1', title='Container ohne Frist'))
        active = feed_row(item(bidDeadline='2027-01-20T10:00:00+01:00', detailUrl=URL.format(uid=2), externalId='A1', title='Container mit Frist'))
        self.unknown, self.active = unknown, active
        h.capture(self.h, [unknown, active], (NOW - dt.timedelta(hours=2)).isoformat(), 's1')
        self.archive = {'schema': 1, 'entries': []}

    def apply(self):
        import radar_manual
        return radar_manual.archive_unknown(self.h, self.archive, NOW.isoformat(), 'chat:test', 'Nutzer', 'Anweisung im Chat')

    def test_unknown_confirmed_and_archived_active_untouched(self):
        selected, added = self.apply()
        self.assertEqual(len(selected), 1)
        self.assertEqual([e['key'] for e in added], [self.unknown['key']])
        pending = h.delta(self.h)['pending_events']
        self.assertEqual([e['key'] for e in pending], [self.active['key']])
        receipt = self.h['seen_receipts'][-1]
        self.assertEqual(receipt['event_ids'], selected)
        h.validate(self.h)
        with self.assertRaises(ValueError):
            self.apply()  # no double receipt

    def test_feed_drops_archived_until_deadline_known(self):
        self.apply()
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'data').mkdir()
            Path(d, radar.MANUAL_ARCHIVE).write_text(json.dumps(self.archive), encoding='utf-8')
            def row(uid, deadline, title):
                r = radar.service_json_row(item(bidDeadline=deadline, detailUrl=URL.format(uid=uid), title=title), 'Raumcontainer')
                return dict(r, rating='Prüfen', reason='Treffer', sources=[r['source']], links=[r['url']], guid=canonical_key({'link': r['url']}))
            rows = [row(1, None, 'Container ohne Frist'), row(2, '2027-01-20T10:00:00+01:00', 'Container mit Frist')]
            self.assertEqual(radar.drop_manually_archived(rows, {}, NOW, Path(d)), 1)
            self.assertEqual([r['title'] for r in rows], ['Container mit Frist'])
            rows = [row(1, '2027-02-01T10:00:00+01:00', 'Container ohne Frist')]
            self.assertEqual(radar.drop_manually_archived(rows, {}, NOW, Path(d)), 0)
