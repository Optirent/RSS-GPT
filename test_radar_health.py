import datetime as dt
import unittest
from check_radar_health import problems


class RadarHealthTests(unittest.TestCase):
    def test_partial_service_requires_all_feeds_without_error(self):
        now = dt.datetime.fromisoformat('2026-12-03T08:00:00+01:00')
        status = dict(updated_at=now.isoformat(), service_status='partial', service_feed_count=25,
                      service_error=None, ov_status='complete', through='2026-12-02',
                      ted_status='complete', ted_through='2026-12-02')
        self.assertEqual(problems(status, now), [])
        status['service_feed_count'] = 24
        self.assertTrue(any('service.bund.de' in issue for issue in problems(status, now)))
        status.update(service_feed_count=25, service_error='offline')
        self.assertTrue(any('service.bund.de' in issue for issue in problems(status, now)))

    def test_current_and_stale_sources(self):
        now = dt.datetime.fromisoformat('2026-12-03T08:00:00+01:00')
        status = dict(updated_at=now.isoformat(), service_status='complete', ov_status='complete', through='2026-12-02',
                      ted_status='complete', ted_through='2026-12-02')
        self.assertEqual(problems(status, now), [])
        status['ted_through'] = '2026-12-01'
        self.assertTrue(any('TED' in issue for issue in problems(status, now)))
        status['ov_status'] = 'stale'
        self.assertTrue(any('öffentlichevergabe' in issue for issue in problems(status, now)))
        status['service_status'] = 'stale'
        self.assertTrue(any('service.bund.de' in issue for issue in problems(status, now)))
        status.update(evergabe_status='partial', evergabe_through=now.isoformat())
        self.assertTrue(any('evergabe-online.de' in issue for issue in problems(status, now)))

    def test_old_or_invalid_snapshot_is_rejected(self):
        now = dt.datetime.fromisoformat('2026-12-03T08:00:00+01:00')
        self.assertTrue(problems({}, now))
        self.assertTrue(problems(dict(updated_at='2026-12-02T08:00:00+01:00'), now))
