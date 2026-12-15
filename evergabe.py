"""Read the public e-Vergabe search and notice HTML using the portal's shared links."""
from collections import defaultdict
from datetime import datetime
from http.cookiejar import CookieJar
import re
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import build_opener, HTTPCookieProcessor, HTTPRedirectHandler, Request

from bs4 import BeautifulSoup

from oeffentlichevergabe import BERLIN, clean, relevance

BASE = 'https://www.evergabe-online.de'
SOURCE = 'evergabe-online.de'
USER_AGENT = 'OPTIRENT-Ausschreibungsradar/1.0'
CPV = '44211100-3'
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
ROOM = re.compile(r'(?:büro|pförtner|sanitär|wasch|schul|sozial|mannschafts|pausen|aufenthalts|raum|wc|miet|modul)[\s-]*container|raumzellen?|raummodule?|modulgebäude', re.I)
LOT = re.compile(r'\bLos\s+(\d{1,4})\b', re.I)


class IncompleteEvergabe(ValueError):
    """The public inventory could not be read and validated in full."""


def portal_id(url):
    parts = urlsplit(url)
    values = parse_qs(parts.query).get('id', [])
    if (parts.scheme == 'https' and parts.netloc in (SOURCE, 'www.' + SOURCE)
            and parts.path in ('/tenderdetails.html', '/tenderdocuments.html')
            and len(values) == 1 and re.fullmatch(r'[0-9]{1,12}', values[0])):
        return values[0]
    return ''


class PublicRedirects(HTTPRedirectHandler):
    def __init__(self, check):
        self.check = check

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicPortal:
    def __init__(self):
        self.rules = []
        self.interval = 1.25
        self.next_request = 0
        self.stop_at = monotonic() + 360
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), PublicRedirects(self.check))
        robots, _ = self.get('/robots.txt', 'text/plain')
        if not re.search(r'^User-agent:\s*\*\s*$', robots, re.I | re.M):
            raise IncompleteEvergabe('Unrecognized robots.txt')
        # Apply restrictive rules from the general group or a group for our crawler.
        agents, had_rules = [], False
        for line in robots.splitlines():
            key, _, value = line.split('#', 1)[0].partition(':')
            key, value = key.strip().lower(), value.strip()
            if key == 'user-agent':
                if had_rules:
                    agents, had_rules = [], False
                agents.append(value.lower())
            elif key in ('allow', 'disallow', 'crawl-delay'):
                had_rules = True
                if value and any(a == '*' or USER_AGENT.lower().startswith(a) for a in agents):
                    if key == 'crawl-delay':
                        self.interval = max(self.interval, float(value))
                    else:
                        pattern = re.escape(value.removesuffix('$')).replace(r'\*', '.*')
                        pattern += '$' if value.endswith('$') else ''
                        self.rules.append((len(value.replace('*', '').rstrip('$')), key == 'allow', pattern))
        if self.interval > 10:
            raise IncompleteEvergabe('Published crawl delay exceeds the daily request budget')

    def check(self, url):
        p = urlsplit(url)
        if (p.scheme != 'https' or p.netloc != 'www.' + SOURCE or p.fragment
                or p.path not in ('/robots.txt', '/search.html', '/tenderdetails.html')
                or 'jsessionid' in url.casefold()):
            raise IncompleteEvergabe('Unexpected public e-Vergabe URL')
        target = p.path + ('?' + p.query if p.query else '')
        if p.path != '/robots.txt' and not max((n, allowed) for n, allowed, pattern in
                [(0, True, ''), *self.rules] if re.match(pattern, target))[1]:
            raise IncompleteEvergabe(f'robots.txt disallows {p.path}')
        sleep(max(0, self.next_request - monotonic()))
        if monotonic() >= self.stop_at:
            raise IncompleteEvergabe('Public search timed out before it could be verified')
        self.next_request = monotonic() + self.interval

    def get(self, path, content_type='text/html', headers=None):
        url = urljoin(BASE, path)
        self.check(url)
        req = Request(url, headers={'User-Agent': USER_AGENT, **(headers or {})})
        try:
            with self.opener.open(req, timeout=20) as response:
                if response.headers.get_content_type() != content_type:
                    raise IncompleteEvergabe(f'Unexpected response type from {urlsplit(url).path}')
                data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise IncompleteEvergabe('Oversized e-Vergabe response')
                return data.decode(response.headers.get_content_charset() or 'utf-8'), response.url
        except HTTPError as exc:
            delay = exc.headers.get('Retry-After')
            suffix = f' (Retry-After: {delay})' if delay and len(delay) < 70 and delay.isascii() else ''
            raise IncompleteEvergabe(f'HTTP {exc.code} from {urlsplit(url).path}{suffix}') from exc


def search(portal, parameters):
    body, result_url = portal.get('/search.html?' + urlencode({**parameters, 'publishDateRange': 'ALL'}))
    page = BeautifulSoup(body, 'html.parser')
    query = page.select_one('#keywordString')
    date_range = page.select_one('#publishDateRange option[selected]')
    if (not query or query.get('value') != parameters.get('searchString', '') or not date_range
            or date_range.get('value') != 'ALL' or ('cpv' in parameters and not any(
                node.get_text(strip=True) == parameters['cpv'] for node in page.select('.ev-cpv-codes-list strong')))):
        raise IncompleteEvergabe('The portal did not apply the requested search filters')
    base = re.search(r'Wicket\.Ajax\.baseUrl="([^"\r\n]+)"', body)
    table = page.select_one('#results #datatable')
    rows, expected = {}, None
    while True:
        if table is None:
            raise IncompleteEvergabe('Missing e-Vergabe result table')
        data_rows = table.select('tbody tr')
        label = table.select_one('.navigatorLabel')
        count = re.fullmatch(r'Zeige (\d+) bis (\d+) von (\d+)', label.get_text(' ', strip=True)) if label else None
        if label is not None and not count:
            raise IncompleteEvergabe('Unrecognized e-Vergabe result count')
        if not rows and not count and not data_rows and table.find(string=re.compile(r'^\s*Kein Ergebnis\s*$')):
            return rows
        start, end, size = map(int, count.groups()) if count else (1, len(data_rows), len(data_rows))
        if (start != len(rows) + 1 or end - start + 1 != len(data_rows) or not data_rows
                or end > size or (expected is not None and expected != size) or size > 200):
            raise IncompleteEvergabe('Inconsistent or oversized e-Vergabe result set')
        expected = size
        for row in data_rows:
            fields = [v.get_text(' ', strip=True) for v in row.find_all('td', recursive=False)]
            link = row.select_one('a[data-evid="search_list_result"][href]')
            identifier = portal_id(urljoin(BASE, link['href'])) if link else ''
            if not identifier or identifier in rows or len(fields) != 7:
                raise IncompleteEvergabe('Unexpected or repeated e-Vergabe result row')
            rows[identifier] = fields
        if len(rows) == expected:
            return rows
        # Use the same callback that the public "next page" control invokes.
        next_page = re.search(r'"u":"(\./search\.html\?[^"\r\n]*topToolbars-toolbars-1-span-navigator-next[^"\r\n]*)"', body)
        if not next_page or not base:
            raise IncompleteEvergabe('Missing callback for the next e-Vergabe page')
        body, _ = portal.get(next_page[1], 'text/xml', {'Wicket-Ajax': 'true',
                            'Wicket-Ajax-BaseURL': base[1], 'X-Requested-With': 'XMLHttpRequest', 'Referer': result_url})
        component = re.search(r'<component id="datatable"[^>]*><!\[CDATA\[(.*?)\]\]></component>', body, re.S)
        table = BeautifulSoup(component[1], 'html.parser').select_one('#datatable') if component else None


def native_date(text):
    text = clean(text)
    for form in ('%d.%m.%Y %H:%M', '%d.%m.%Y', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
        try:
            return datetime.strptime(text, form).replace(tzinfo=BERLIN)
        except ValueError:
            continue
    return None


def values(section, label):
    for cell in section.select('section'):
        marker = cell.select_one(':scope > .label')
        if marker and marker.get_text(' ', strip=True) == label:
            yield from (v.get_text(' ', strip=True) for v in cell.select(':scope > .value'))


def first(section, label):
    return next(values(section, label), '')


def describe(identifier, fields, matches, body):
    title, reference, buyer, location, method, _, _ = fields
    page = BeautifulSoup(body, 'html.parser')
    details = page.select_one('#htmlDocument')
    labels = {}
    for group in page.select('.procedure-info .form-group'):
        label, value = group.select_one('label'), group.select_one('.form-control-static')
        if label and value:
            labels[label.get_text(' ', strip=True).rstrip(':')] = value.get_text(' ', strip=True)
    publication_match = re.fullmatch(r'(\d{2}\.\d{2}\.\d{4})(?: \(letzte Änderung am \d{2}\.\d{2}\.\d{4}\))?',
                                     clean(labels.get('Veröffentlichungsdatum', '')))
    published = native_date(publication_match[1]) if publication_match else None
    if not details or not published or clean(labels.get('Geschäftszeichen')) != clean(reference):
        raise IncompleteEvergabe(f'Unrecognized HTML notice for e-Vergabe ID {identifier}')
    change = labels.get('Letzte Änderung', '')
    url = f'{BASE}/tenderdetails.html?id={identifier}'
    form_values = list(values(details, 'Kennung/Fassung der Bekanntmachung'))
    eforms = bool(form_values)
    planning = bool(re.search(r'vorinformation|markterkundung', method + ' ' + title, re.I))
    kind = 'planning' if planning else 'competition'
    deadlines = []
    for label, deadline_kind in (('Abgabefrist Angebot', 'Angebotsfrist'), ('Abgabefrist Teilnahme-Antrag', 'Teilnahmefrist')):
        raw = labels.get(label)
        if raw:
            date = native_date(raw)
            if date is None:
                raise IncompleteEvergabe(f'Invalid offer/participation deadline for e-Vergabe ID {identifier}')
            deadlines.append((date, deadline_kind, ':' in raw))
    preparation = details.select_one('section[title="block0201"]')
    procedure = first(preparation, 'Kennung des Verfahrens') if preparation else ''
    scopes = []
    correction_refs = []
    if eforms:
        if len(form_values) != 2 or not re.fullmatch(UUID, form_values[0], re.I) or not form_values[1].isdigit():
            raise IncompleteEvergabe(f'Invalid eForms notice identifier for e-Vergabe ID {identifier}')
        notice_id, version = form_values
        lot_sections = [node for node in details.select('section[title="block0401"], section[title="block0301"]')
                        if (label := node.select_one(':scope > .label')) and
                        label.get_text(strip=True) in ('Interne Referenz-ID Los', 'Interne Referenz-ID Part')]
        if not lot_sections and not planning:
            raise IncompleteEvergabe(f'No structured lots in e-Vergabe ID {identifier}')
        for lot in lot_sections or [preparation or details]:
            lot_value = lot.select_one(':scope > .value')
            lot_id = lot_value.get_text(strip=True) if lot_sections and lot_value else ''
            if lot_sections and not re.fullmatch(r'(?:LOT|PAR)-[0-9]{4}', lot_id):
                raise IncompleteEvergabe(f'Unrecognized lot in e-Vergabe ID {identifier}')
            codes = sorted({v for label in ('Hauptklassifizierungscode', 'Zusätzlicher Klassifizierungscode')
                            for v in values(lot, label) if re.fullmatch(r'[0-9]{8}', v)})
            desc = first(lot, 'Beschreibung')
            if len(lot_sections) == 1 and preparation:
                desc += ' ' + first(preparation, 'Beschreibung')
            lot_deadlines = []
            for label, deadline_kind in (('Frist für den Eingang der Angebote', 'Angebotsfrist'),
                                         ('Frist für den Eingang der Teilnahmeanträge', 'Teilnahmefrist')):
                parts = list(values(lot, label))
                if parts:
                    parsed = native_date(' '.join(parts[:2]))
                    if parsed:
                        lot_deadlines.append((parsed, deadline_kind, any(':' in p for p in parts)))
            scopes.append((lot_id, first(lot, 'Titel') or title, desc, codes,
                           lot_deadlines or (deadlines if len(lot_sections) <= 1 else [])))
        label = 'Fassung der zu ändernden vorigen Bekanntmachung'
        correction_refs.extend(m[0].lower() for text in values(details, label) if (m := re.search(UUID, text, re.I)))
    else:
        form = details.select_one('.nat-form')
        if not form:
            raise IncompleteEvergabe(f'Unknown notice layout for e-Vergabe ID {identifier}')
        notice_id, version = identifier, change
        procedure = reference
        lot = LOT.search(title) or LOT.search(reference)
        lot_id = f'Los {int(lot[1])}' if lot else ''
        scope = ' '.join(chapter.get_text(' ', strip=True) for chapter in form.select('.chapter')
                         if (heading := chapter.select_one('.chapter-headline')) and
                         re.search(r'Art und Umfang der Leistung|Beschreibung der Leistung', heading.get_text(' ', strip=True), re.I))
        scopes.append((lot_id, title, scope, [], deadlines))

    rows = []
    for lot_id, heading, scope, codes, ends in scopes:
        rating, reason = relevance(heading, scope, kind)
        cpv_match = CPV.split('-')[0] in codes or len(scopes) == 1 and 'CPV 44211100' in matches
        if rating != 'Nicht passend' and not (ROOM.search(heading + ' ' + scope) or cpv_match or rating == 'Passend'):
            rating, reason = 'Nicht passend', 'Kein konkreter Raumcontainer- oder Modulbauumfang im Bekanntmachungstext belegt.'
        if re.search(r'metallbauarbeiten|flüssiggasanlage|abroll(?:container|kipper)', heading, re.I):
            rating, reason = 'Nicht passend', 'Der Auftrag betrifft ein anderes Gewerk oder Transporttechnik.'
        if rating == 'Prüfen' and ROOM.search(scope):
            reason = 'Die Leistungsbeschreibung nennt Raumcontainer oder modulare Raumeinheiten.'
        end, deadline_kind, exact = min(ends) if ends else (None, '', False)
        if end and not exact:
            end = end.replace(hour=23, minute=59, second=59)
        guid = f'ov:{notice_id.lower()}:{lot_id}' if eforms else url
        rows.append(dict(guid=guid, notice_id=notice_id.lower(), procedure_id=procedure,
                         lot_id=lot_id, version=version, corrects=sorted(set(correction_refs) - {notice_id.lower()}),
                         portal_id=identifier, title=heading, buyer=buyer, location=location,
                         description=f'Geschäftszeichen {reference}.' if reference else '',
                         deadline=end.isoformat() if end else '', deadline_kind=deadline_kind,
                         deadline_has_time=exact, publication=published.isoformat(), kind=kind,
                         cpv=codes, rating=rating, reason=reason, documents=[], source=SOURCE,
                         groups=sorted(matches), url=url, sources=[SOURCE], links=[url]))
    if len({r['guid'] for r in rows}) != len(rows):
        raise IncompleteEvergabe(f'Repeated lot identities in e-Vergabe ID {identifier}')
    return rows


def refresh(terms, portal=None, previous=None):
    portal = portal or PublicPortal()
    previous = previous or {}
    queries = [({'searchString': term}, term) for term in [*terms, 'Container']]
    queries.append(({'cpv': CPV}, 'CPV 44211100'))
    hits, matches, counts = {}, defaultdict(list), {}
    for parameters, label in queries:
        found = search(portal, parameters)
        counts[label] = len(found)
        for identifier, fields in found.items():
            if identifier in hits and hits[identifier] != fields:
                raise IncompleteEvergabe(f'Vergabe ID {identifier} changed during the search')
            hits[identifier] = fields
            matches[identifier].append(label)
    if len(hits) > 180:
        raise IncompleteEvergabe('Too many e-Vergabe details for one bounded run')
    # Retry unresolved notices even if they disappeared from the latest search.
    for identifier, pending in previous.get('pending_details', {}).items():
        if identifier not in hits:
            hits[identifier] = pending['fields']
            matches[identifier] = pending['matches']
    if len(hits) > 180:
        raise IncompleteEvergabe('Too many e-Vergabe details including retries')
    rows, pending_details, details_read = {}, {}, 0
    for identifier, fields in hits.items():
        detail_error = None
        try:
            body, _ = portal.get('/tenderdetails.html?id=' + identifier)
        except IncompleteEvergabe as exc:
            # An HTTP error on one notice page affects only that notice. Time
            # budget, robots.txt and URL checks are systemic and stay fatal.
            if not isinstance(exc.__cause__, HTTPError):
                raise
            detail_error = f'Unavailable e-Vergabe ID {identifier}: HTTP {exc.__cause__.code}'
        if detail_error is None:
            try:
                parsed = describe(identifier, fields, matches[identifier], body)
            except IncompleteEvergabe as exc:
                detail_error = str(exc)
        if detail_error:
            pending_details[identifier] = dict(fields=fields, matches=list(matches[identifier]), error=detail_error,
                                               first_failed=previous.get('pending_details', {}).get(identifier, {}).get(
                                                   'first_failed', datetime.now(BERLIN).isoformat()))
            print(f'WARNUNG: e-Vergabe ID {identifier} wird erneut geprüft: {detail_error}', flush=True)
            continue
        details_read += 1
        for row in parsed:
            current = rows.get(row['guid'])
            if current and current['version'] == row['version']:
                raise IncompleteEvergabe(f'Ambiguous e-Vergabe notice identity {row["guid"]}')
            if not current or int(row['version']) > int(current['version']):
                rows[row['guid']] = row
    if hits and not details_read and len(pending_details) > 1:
        # No notice page at all could be read: the page structure is no longer
        # reliably interpretable. Keep the last valid inventory.
        raise IncompleteEvergabe(f'No e-Vergabe notice page could be read ({len(pending_details)} failures)')
    # Preserve previously known lots of failed notices, including all their IDs.
    for key, row in previous.get('rows', {}).items():
        if row.get('portal_id') in pending_details:
            if key in rows and rows[key] != row:
                raise IncompleteEvergabe(f'Conflicting retained e-Vergabe identity {key}')
            rows[key] = row
    attempted_at = datetime.now(BERLIN).isoformat()
    return {'through': previous.get('through') if pending_details else attempted_at,
            'attempted_at': attempted_at, 'query_counts': counts, 'notices': len(hits),
            'details_read': details_read,
            'pending_details': pending_details, 'rows': rows}


def matching_keys(row, references):
    """Only share an identity with an exact eForms lot or the same official portal link."""
    if row['guid'].startswith('ov:'):
        return {key for key, _ in references if key == row['guid']}
    return {key for key, ref in references
            if row['portal_id'] in {portal_id(url) for url in [ref['url'], *ref['documents']]}
            and ((not row['lot_id'] and ref.get('lot_id') in (None, '', 'LOT-0000'))
                 or row['lot_id'] in {f'Los {int(m[1])}' for m in LOT.finditer(ref['title'])})}
