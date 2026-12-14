from datetime import datetime
import unittest
from unittest.mock import Mock, patch

import evergabe
import radar
import radar_history


def rows_table(first, last, total, identifiers):
    rows = ''.join(f'<tr><td><a data-evid="search_list_result" href="./tenderdetails.html?id={i}">A</a></td>'
                   '<td>R</td><td>Stadt</td><td>Ort</td><td>National</td><td></td><td>10.12.26</td></tr>'
                   for i in identifiers)
    return (f'<table id="datatable"><thead><tr><td class="navigatorLabel">Zeige {first} bis {last} von {total}'
            f'</td></tr></thead><tbody>{rows}</tbody></table>')


def search_page(table, term='Container', cpv=''):
    return (f'<input id="keywordString" value="{term}"><select id="publishDateRange">'
            f'<option selected value="ALL">Alle</option></select><ul class="ev-cpv-codes-list">{cpv}</ul>'
            f'<div id="results">{table}</div><script>Wicket.Ajax.baseUrl="search.html?0";'
            '{"u":"./search.html?0-1.0-searchPanel-results-topToolbars-toolbars-1-span-navigator-next"}</script>')


def detail(contents, date='10.12.2026 (letzte Änderung am 11.12.2026)'):
    entries = {'Veröffentlichungsdatum': date, 'Geschäftszeichen':'R', 'Letzte Änderung':'11.12.2026 10:00',
               'Abgabefrist Angebot':'15.12.2026 09:00'}
    fields = ''.join(f'<div class="form-group"><label>{key}:</label><p class="form-control-static">{value}</p></div>'
                     for key, value in entries.items())
    return f'<div class="procedure-info">{fields}</div><div id="htmlDocument">{contents}</div>'


class EvergabeTests(unittest.TestCase):
    def test_partial_detail_preserves_old_row_and_retries_until_recovered(self):
        fields = ['Lieferung Sanitärcontainer, Los 02', 'R', 'Stadt', 'Ort', 'National', '', '']
        old, = evergabe.describe('10', fields, ['Container'], detail('<div class="nat-form"></div>'))
        previous = {'through':'2026-12-12T21:48:00+01:00', 'rows':{old['guid']:old}}
        portal = Mock()
        portal.get.side_effect = lambda path: ('<html>invalid</html>', '') if 'id=10' in path else (detail('<div class="nat-form"></div>'), '')
        with patch('evergabe.search',return_value={'10':fields,'20':fields}):
            partial = evergabe.refresh([],portal,previous)
        self.assertEqual(partial['through'],previous['through'])
        self.assertEqual(partial['rows'][old['guid']],old)
        self.assertIn('20', {row['portal_id'] for row in partial['rows'].values()})
        self.assertEqual(set(partial['pending_details']),{'10'})
        self.assertIn('10',partial['pending_details']['10']['error'])
        portal.get.side_effect = None
        portal.get.return_value = (detail('<div class="nat-form"></div>'), '')
        with patch('evergabe.search',return_value={}):
            recovered = evergabe.refresh([],portal,partial)
        self.assertEqual(recovered['pending_details'],{})
        self.assertIn('10',{row['portal_id'] for row in recovered['rows'].values()})
        self.assertNotEqual(recovered['through'],previous['through'])

    def test_search_failure_remains_fatal_and_preserves_input(self):
        previous={'through':'2026-12-12T21:48:00+01:00','rows':{}}
        with patch('evergabe.search',side_effect=evergabe.IncompleteEvergabe('bad search')):
            with self.assertRaisesRegex(evergabe.IncompleteEvergabe,'bad search'):
                evergabe.refresh([],Mock(),previous)
        self.assertEqual(previous,{'through':'2026-12-12T21:48:00+01:00','rows':{}})

    def test_global_detail_failure_is_not_mistaken_for_one_bad_notice(self):
        portal=Mock()
        portal.get.side_effect=evergabe.IncompleteEvergabe('Public search timed out before it could be verified')
        fields=['Container', 'R', 'Stadt', 'Ort', 'National', '', '']
        with patch('evergabe.search',return_value={'10':fields}):
            with self.assertRaisesRegex(evergabe.IncompleteEvergabe,'timed out'):
                evergabe.refresh([],portal)

    def test_public_page_validation_and_pagination(self):
        portal = Mock()
        portal.get.side_effect = [(search_page(rows_table(1,1,2,['10'])), evergabe.BASE + '/search.html?0'),
            (f'<ajax-response><component id="datatable"><![CDATA[{rows_table(2,2,2,["20"])}]]></component></ajax-response>', '')]
        self.assertEqual(list(evergabe.search(portal, {'searchString':'Container'})), ['10', '20'])
        self.assertEqual(portal.get.call_args.args[2]['Wicket-Ajax'], 'true')

    def test_empty_filter_and_unapplied_cpv_are_distinct(self):
        portal = Mock()
        empty = '<table id="datatable"><tbody></tbody><tfoot><tr><td>Kein Ergebnis</td></tr></tfoot></table>'
        portal.get.return_value = (search_page(empty, term='', cpv='<li><strong>44211100-3</strong></li>'), '')
        self.assertEqual(evergabe.search(portal, {'cpv': evergabe.CPV}), {})
        portal.get.return_value = (search_page(empty, term=''), '')
        with self.assertRaisesRegex(evergabe.IncompleteEvergabe, 'did not apply'):
            evergabe.search(portal, {'cpv': evergabe.CPV})

    def test_unexpected_partial_page_is_an_error(self):
        portal = Mock()
        portal.get.side_effect = [(search_page(rows_table(1,1,2,['10'])), ''), ('<ajax-response/>', '')]
        with self.assertRaisesRegex(evergabe.IncompleteEvergabe, 'Missing .* result table'):
            evergabe.search(portal, {'searchString':'Container'})

    def test_national_lot_and_source_revision_reach_history(self):
        fields = ['Lieferung Sanitärcontainer, Los 02', 'R', 'Stadt', 'Ort', 'National', '', '']
        rows = evergabe.describe('10', fields, ['Container'], detail('<div class="nat-form"></div>'))
        item, = rows
        self.assertEqual(item['deadline'], '2026-12-15T09:00:00+01:00')
        self.assertEqual(item['lot_id'], 'Los 2')
        clock = datetime.fromisoformat('2026-12-11T12:00:00+01:00')
        event, = radar_history.parse_feed(radar.rss_bytes(rows, clock), {'evergabe': {'rows': {item['guid']:item}}})
        self.assertEqual((event['key'], event['notice_id'], event['version']), (item['url'], '10', '11.12.2026 10:00'))

    def test_eforms_uses_reference_lot_and_explicit_correction(self):
        nid = '80c54ca4-a1cb-4b8c-8096-25d5ac84ba0d'
        prev = '44183ae6-5c45-4dd1-88c9-a548375ddc98'
        sections = f'''<section title="block04"><section title="block0401">
          <span class="label">Interne Referenz-ID Los</span><span class="value">LOT-0002</span>
          <section><span class="label">Interne Kennung</span><span class="value">Los Containerbau</span></section>
          <section><span class="label">Frist für den Eingang der Angebote</span>
            <span class="value">16/12/2026</span><span class="value">08:15</span></section>
          </section></section><section><span class="label">Kennung/Fassung der Bekanntmachung</span>
          <span class="value">{nid}</span><span class="value">02</span></section>
          <section><span class="label">Fassung der zu ändernden vorigen Bekanntmachung</span>
          <span class="value">{prev}-01</span></section>'''
        row, = evergabe.describe('10', ['Lieferung Container', 'R', 'Stadt', 'Ort', 'EU', '', ''], ['Container'], detail(sections))
        self.assertEqual(row['guid'], f'ov:{nid}:LOT-0002')
        self.assertEqual(row['corrects'], [prev])
        self.assertEqual(row['deadline'], '2026-12-16T08:15:00+01:00')
        self.assertEqual(evergabe.matching_keys(row, [(f'ov:{nid}:LOT-0001', row)]), set())

    def test_existing_e_vergabe_guid_survives_official_export_and_disappearance(self):
        portal_item, = evergabe.describe('10', ['Lieferung Sanitärcontainer, Los 02', 'R', 'Stadt', 'Ort',
                                               'National', '', ''], ['Container'], detail('<div class="nat-form"></div>'))
        nid = '80c54ca4-a1cb-4b8c-8096-25d5ac84ba0d'
        structured_guid = f'ov:{nid}:LOT-0000'
        public_url = 'https://oeffentlichevergabe.de/ui/de/search/details?noticeId=' + nid + '&lotId=LOT-0000'
        official = dict(portal_item, notice_id=nid, lot_id='LOT-0000', url=public_url,
                        links=[public_url], guid=structured_guid, version='1',
                        documents=[portal_item['url']], sources=['öffentlichevergabe.de'])
        clock = datetime.fromisoformat('2026-12-11T12:00:00+01:00')
        portal_state = {'rows':{portal_item['guid']:portal_item}}
        aliases = {}
        rows = [dict(official)]
        _, matches = radar.add_evergabe(rows, [official], portal_state, clock, {portal_item['guid']}, aliases)
        self.assertEqual(matches, 1)
        self.assertEqual(rows[0]['guid'], portal_item['guid'])
        rows = [dict(official, links=[public_url], sources=['öffentlichevergabe.de'])]
        radar.add_evergabe(rows, [official], {'rows':{}}, clock, {portal_item['guid']}, aliases)
        history_row, = radar_history.parse_feed(radar.rss_bytes(rows, clock), {'evergabe_aliases':aliases})
        self.assertEqual(history_row['key'], portal_item['guid'])


if __name__ == '__main__':
    unittest.main()
