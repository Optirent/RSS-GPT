import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import radar_history as h
import radar
from test_radar import row, NOW


def sample(**changes):
    value = dict(key='ov:n1:LOT-0001', notice_id='n1', lot_id='LOT-0001',
                 rss_guid='ov:n1:LOT-0001', title='Container', status='in_feed',
                 deadline='2026-12-01', procedure_id='P1')
    value.update(changes)
    return value


class HistoryTests(unittest.TestCase):
    def test_ted_enrichment_retains_explicit_correction(self):
        import radar
        from test_radar import row, NOW
        r=dict(row(), guid='ov:N1:LOT-0001', sources=['TED'], links=['https://ted.europa.eu/de/notice/-/detail/1-2026'])
        entry=dict(notice_id='N1',lot_id='LOT-0001',procedure_id='P',version='01',deadline=r['deadline'],buyer=r['buyer'],kind='competition')
        state={'ted':{'state':{'notices':{'n1':{'entries':[entry],'corrects':['old-id']}}}}}
        parsed=h.parse_feed(radar.rss_bytes([r],NOW),state)
        self.assertEqual(parsed[0]['corrects'],['old-id'])

    def setUp(self):
        self.h = h.initial()

    def capture(self, rows, day=25, suffix=''):
        h.capture(self.h, rows, f'2026-11-{day:02}T08:00:00+01:00', str(day)+suffix)

    def test_missed_reports_survive_day_and_disappearance(self):
        self.capture([sample()])
        self.capture([], 26)
        self.assertEqual(len(h.delta(self.h)['pending_events']), 1)
        self.assertEqual(self.h['records'][sample()['key']]['current']['status'], 'not_in_feed')

    def test_reappearance_is_not_new_or_reportable_without_changes(self):
        self.capture([sample()])
        self.capture([], 26)
        self.capture([sample()], 27)
        self.assertEqual(self.h['events'][-1]['kind'], 'reappeared')
        self.assertFalse(self.h['events'][-1]['report_required'])
        self.assertEqual(h.delta(self.h)['counts']['new_entities'], 0)

    def test_changed_return_and_reused_id_are_retained(self):
        self.capture([sample()])
        self.capture([], 26)
        self.capture([sample(procedure_id='P2', deadline='2027-01-01')], 27)
        self.assertTrue(self.h['events'][-1]['report_required'])
        self.assertIn('procedure_id', self.h['events'][-1]['changed_fields'])
        self.assertEqual(len(h.delta(self.h)['pending_events']), 2)

    def test_revision_a_b_a_has_distinct_events(self):
        for day, value in [(25,'A'),(26,'B'),(27,'A')]:
            self.capture([sample(title=value)], day)
        self.assertEqual(len({e['id'] for e in self.h['events']}), 3)

    def test_day_accumulates_and_next_day_resets_only_daily(self):
        self.capture([sample()])
        self.capture([sample(title='Correction')], suffix='b')
        self.assertEqual(len(h.delta(self.h)['daily_events']), 2)
        self.capture([sample(title='Correction')], 26)
        self.assertEqual(h.delta(self.h)['daily_events'], [])
        self.assertEqual(len(h.delta(self.h)['pending_events']), 2)

    def test_receipt_is_exact_idempotent_and_preserves_newer_revision(self):
        self.capture([sample()])
        eid = self.h['events'][0]['id']
        self.capture([sample(title='Updated')], 26)
        args = ([eid], 'report1', 'Delivered message URL', '2026-11-26T09:00:00+01:00')
        h.acknowledge(self.h, *args)
        h.acknowledge(self.h, *args)
        self.assertEqual(len(h.delta(self.h)['pending_events']), 1)
        self.assertEqual(len(self.h['receipts']), 1)

    def test_invalid_receipt_does_not_partially_acknowledge(self):
        self.capture([sample()])
        before = copy.deepcopy(self.h)
        with self.assertRaises(ValueError):
            h.acknowledge(self.h, [self.h['events'][0]['id'], 'unknown'], 'R', 'proof', '2026-11-26T08:00:00Z')
        self.assertEqual(self.h, before)

    def test_seen_snapshot_keeps_later_revision_and_new_lot_open(self):
        self.capture([sample()])
        first = self.h['events'][0]['id']
        snapshot = h.delta(self.h)
        selection = dict(snapshot_commit='a' * 40, mode='all', event_ids=[first])
        run = dict(created_at='2026-11-26T09:00:00+01:00', id=123,
                   actor={'login': 'reader'}, html_url='https://github.com/example/repo/actions/runs/123')
        self.capture([sample(deadline='2027-01-01'),
                      sample(key='ov:n1:LOT-0002', rss_guid='ov:n1:LOT-0002', lot_id='LOT-0002')], 26)
        self.assertEqual(h.confirm_seen(self.h, selection, snapshot, run), 1)
        self.assertEqual(h.confirm_seen(self.h, selection, snapshot, run), 0)
        self.assertEqual(h.confirm_seen(self.h, selection, snapshot, dict(run, id=124)), 0)
        self.assertEqual(len(self.h['seen_receipts']), 1)
        self.assertEqual(self.h['events'][0]['seen_at'], run['created_at'])
        self.assertIsNone(self.h['events'][0]['reported_at'])
        self.assertEqual(self.h['receipts'], [])
        self.assertEqual({e['id'] for e in h.delta(self.h)['pending_events']},
                         {e['id'] for e in self.h['events'][1:]})
        self.assertEqual(len(self.h['records']), 2)

        h.acknowledge(self.h, [first], 'report', 'delivered message', '2026-11-26T09:01:00+01:00')
        self.assertEqual(self.h['events'][0]['receipt_id'], 'report')
        self.assertEqual(self.h['events'][0]['seen_id'], 'github-actions:123')
        h.validate(self.h)

    def test_seen_single_then_bulk_overlap_and_unchanged_return(self):
        second = sample(key='ov:n1:LOT-0002', rss_guid='ov:n1:LOT-0002', lot_id='LOT-0002')
        self.capture([sample(), second])
        snapshot = h.delta(self.h)
        first, other = (event['id'] for event in snapshot['pending_events'])
        selection = dict(snapshot_commit='b' * 40, mode='single', event_ids=[first])
        run = dict(created_at='2026-11-26T09:00:00+01:00', id=123,
                   actor={'login': 'reader'}, html_url='https://github.com/example/repo/actions/runs/123')
        self.assertEqual(h.confirm_seen(self.h, selection, snapshot, run), 1)
        self.assertEqual([e['id'] for e in h.delta(self.h)['pending_events']], [other])
        bulk = dict(snapshot_commit=selection['snapshot_commit'], mode='all',
                    event_ids_sha256=h.digest(sorted([first, other])))
        self.assertEqual(h.confirm_seen(self.h, bulk, snapshot, dict(run, id=124)), 1)
        self.assertEqual(self.h['events'][0]['seen_id'], 'github-actions:123')
        self.assertEqual(self.h['events'][1]['seen_id'], 'github-actions:124')
        self.capture([], 26)
        self.capture([sample(), second], 27)
        self.assertEqual(h.delta(self.h)['pending_events'], [])
        self.assertEqual(len(self.h['records']), 2)
        h.validate(self.h)

    def test_seen_rejects_partial_bulk_unknown_duplicate_and_pre_observation(self):
        self.capture([sample(),
                      sample(key='ov:n1:LOT-0002', rss_guid='ov:n1:LOT-0002', lot_id='LOT-0002')])
        snapshot = h.delta(self.h)
        first, other = (event['id'] for event in snapshot['pending_events'])
        run = dict(created_at='2026-11-26T09:00:00+01:00', id=123,
                   actor={'login': 'reader'}, html_url='https://github.com/example/repo/actions/runs/123')
        before = copy.deepcopy(self.h)
        for mode, ids, metadata in (
            ('all', [first], run),
            ('all', [first, other, '0' * 64], run),
            ('single', [first, first], run),
            ('single', ['0' * 64], run),
            ('single', [], run),
            ('all', [first, other], dict(run, created_at='2026-11-24T08:00:00Z')),
        ):
            with self.subTest(mode=mode, ids=ids), self.assertRaises(ValueError):
                h.confirm_seen(self.h, dict(snapshot_commit='c' * 40, mode=mode, event_ids=ids), snapshot, metadata)
            self.assertEqual(self.h, before)
        with self.assertRaises(ValueError):
            h.confirm_seen(self.h, dict(snapshot_commit='c' * 40, mode='all',
                                        event_ids_sha256=h.digest([first])), snapshot, run)
        self.assertEqual(self.h, before)

    def test_explicit_correction_not_counted_as_new(self):
        self.capture([sample()])
        self.capture([sample(key='ov:n2:LOT-0001', notice_id='n2', rss_guid='ov:n2:LOT-0001', corrects=['n1'])], 26)
        self.assertEqual(h.delta(self.h)['counts']['new_entities'], 0)
        self.assertEqual(self.h['events'][1]['kind'], 'correction')

    def test_lots_remain_separate(self):
        self.capture([sample(), sample(key='ov:n1:LOT-0002', lot_id='LOT-0002', rss_guid='ov:n1:LOT-0002')])
        self.assertEqual(len(self.h['records']), 2)

    def test_source_enrichment_keeps_known_rss_identity(self):
        self.capture([sample(key='https://service.bund.de/a', rss_guid='https://service.bund.de/a', notice_id=None, lot_id=None)])
        self.capture([sample(rss_guid='https://service.bund.de/a')], 26)
        self.assertEqual(len(self.h['records']), 1)
        self.assertEqual(self.h['events'][-1]['kind'], 'changed')

    def test_alias_collision_keeps_both_notice_ids_and_open_events(self):
        alias = 'https://service.bund.de/a'
        self.capture([sample(rss_guid=alias)])
        old_event = self.h['events'][0]['id']
        other = sample(key='ov:n2:LOT-0001', notice_id='n2', rss_guid=alias)
        self.capture([other, sample()], 26)
        self.assertEqual(set(self.h['records']), {'ov:n1:LOT-0001', 'ov:n2:LOT-0001'})
        self.assertIn(old_event, {event['id'] for event in h.delta(self.h)['pending_events']})
        self.assertEqual(self.h['records']['ov:n2:LOT-0001']['current']['notice_id'], 'n2')

    def test_multiple_candidates_for_old_alias_remain_separate(self):
        alias = 'https://service.bund.de/a'
        self.capture([sample(rss_guid=alias)])
        self.capture([sample(key='ov:n2:LOT-0001', notice_id='n2', rss_guid=alias),
                      sample(key='ov:n3:LOT-0001', notice_id='n3', rss_guid=alias)], 26)
        self.assertEqual(set(self.h['records']), {'ov:n1:LOT-0001', 'ov:n2:LOT-0001', 'ov:n3:LOT-0001'})

    def test_ids_normalize_tracking_subreport_and_lots(self):
        self.assertEqual(h.identity('ov:ABC:lot-0001', []), ('ov:abc:LOT-0001','abc','LOT-0001'))
        self.assertEqual(h.identity('https://www.service.bund.de/subreport15/x?utm_x=y', [])[0],
                         'https://www.service.bund.de/subreport/x')

    def test_invalid_feed_and_duplicate_ids_fail(self):
        with self.assertRaises(ValueError):
            h.parse_feed(b'<html/>')
        with self.assertRaises(ValueError):
            self.capture([sample(), sample()])
        self.assertEqual(self.h, h.initial())

    def test_replay_same_snapshot_is_noop(self):
        self.capture([sample()])
        old = copy.deepcopy(self.h)
        self.capture([sample()])
        self.assertEqual(self.h, old)

    def test_publish_missing_history_fails_before_any_file_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            status = dict(updated_at=NOW.isoformat(), updated_at_display='test', through='2026-11-01', new_items=1)
            r = dict(row(), guid='N1', sources=['ov'], links=[row()['url']])
            with self.assertRaises(ValueError):
                radar.publish({}, [r], status, root, {'new_guids':['N1']})
            self.assertEqual(list(root.iterdir()), [])

    def test_publish_invalid_history_fails_before_replacing_feed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root/'docs').mkdir()
            (root/h.HISTORY).write_text('{broken')
            (root/h.FEED).write_bytes(b'old')
            status = dict(updated_at=NOW.isoformat(), updated_at_display='test', through='2026-11-01', new_items=1)
            r = dict(row(), guid='N1', sources=['ov'], links=[row()['url']])
            with self.assertRaises(ValueError):
                radar.publish({}, [r], status, root, {'new_guids':['N1']})
            self.assertEqual((root/h.FEED).read_bytes(), b'old')


if __name__ == '__main__':
    unittest.main()
