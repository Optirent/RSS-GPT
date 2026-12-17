"""Daily OPTIRENT feed: service.bund.de RSS + official eForms exports.

An incomplete eForms import never advances the verified watermark. During eForms outages, service.bund.de may refresh with an explicit stale-source warning.
Persistent state is committed together with the feed by the workflow.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import configparser
import copy
import csv
import datetime as dt
from email.utils import format_datetime, parsedate_to_datetime
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from urllib.error import URLError
import xml.etree.ElementTree as ET
import zipfile

import feedparser
from bs4 import BeautifulSoup
from jinja2 import Template
from oeffentlichevergabe import BERLIN, NS, clean, txt, parse_notice, relevance
from optirent_filter import canonical_key, keep_entry, offer_deadline, source_content
import radar_history
import ted
import service_feeds
import evergabe

API='https://oeffentlichevergabe.de/api/notice-exports'
PUBLIC='https://optirent.github.io/RSS-GPT/'
ACTIVE=('Aktuell','Status prüfen')

def initial_state():
    return {'schema':1,'last_day':None,'notices':{},'superseded':[], 'outcomes':{},'service':{}}

def request_bytes(url):
    for attempt in range(3):
        try:
            req=Request(url,headers={'User-Agent':'OPTIRENT-Ausschreibungsradar/1.0 (public procurement monitoring)'})
            with urlopen(req,timeout=180) as response:
                return response.read()
        except (URLError,TimeoutError):
            if attempt==2: raise
            time.sleep(2**attempt)

def version_key(version, publication):
    return (int(version) if str(version).isdigit() else 0, publication)

def ingest(state, xml, publication, root=None, matched_by_source=False):
    if root is None:root=ET.fromstring(xml)
    nid,ver,proc,kind,entries=parse_notice(xml,publication,root,matched_by_source=matched_by_source)
    if not nid: raise ValueError('Notice without identifier')
    old=state['notices'].get(nid)
    if old and version_key(old['version'],old['publication']) > version_key(ver,publication):
        return
    refs={clean(e.text).rsplit('-',1)[0] for e in root.iter() if e.tag.split('}')[-1]=='ChangedNoticeIdentifier' and clean(e.text)}
    if refs-{nid}:
        state['superseded']=sorted(set(state['superseded']) | (refs-{nid}))
    # Retain an empty corrected record: disappearance of a keyword must remove the old entry.
    if entries or old:
        state['notices'][nid]={'version':ver,'publication':publication,'procedure':proc,'kind':kind,'entries':entries,
                               'corrects':sorted(refs-{nid})}
    if kind=='result' and proc:
        for result in root.findall('.//efac:LotResult',NS):
            lot=txt(result,'efac:TenderLot/cbc:ID')
            decision=txt(result,'cbc:TenderResultCode')
            if lot and decision in ('selec-w','clos-nw','open-nw'):
                key=proc+'|'+lot
                previous=state['outcomes'].get(key)
                if not previous or publication>=previous['publication']:
                    state['outcomes'][key]={'decision':decision,'publication':publication,'notice_id':nid}

class IncompleteExportError(ValueError):
    """The two official export formats do not describe the same notice set."""


def apply_export(state, csv_body, xml_body):
    with zipfile.ZipFile(io.BytesIO(csv_body)) as z:
        if not z.namelist(): pubs={}
        else:
            pubs={(r['noticeIdentifier'],r['noticeVersion'].lstrip('0') or '0'):r['publicationDate'] for r in csv.DictReader(io.TextIOWrapper(z.open('notice.csv'),encoding='utf-8-sig'))}
    seen=set()
    with zipfile.ZipFile(io.BytesIO(xml_body)) as z:
        for name in z.namelist():
            if not name.endswith('.xml'): continue
            data=z.read(name);root=ET.fromstring(data)
            key=(txt(root,'cbc:ID'),txt(root,'cbc:VersionID').lstrip('0') or '0')
            if key not in pubs: raise IncompleteExportError('XML notice missing from publication index: '+str(key))
            ingest(state,data,pubs[key],root);seen.add(key)
    if seen!=set(pubs): raise IncompleteExportError(f'Incomplete export: {len(pubs)} CSV notices, {len(seen)} XML notices; {len(set(pubs)-seen)} missing, {len(seen-set(pubs))} extra')
    return len(seen)

def refresh_ov(state, through, bootstrap_since, bootstrap_cache=None):
    """Atomically import only verified exports, retrying the same failed day."""
    imports=[]
    if state['last_day'] and dt.date.fromisoformat(state['last_day'])>through:
        raise ValueError('Stored watermark is ahead of the requested export day')
    if state['last_day']:
        # Replay three days: retries and late corrections remain idempotent.
        start=max(dt.date.fromisoformat(bootstrap_since),dt.date.fromisoformat(state['last_day'])-dt.timedelta(days=2))
        periods=[('pubDay',(start+dt.timedelta(days=i)).isoformat()) for i in range((through-start).days+1)]
    else:
        first=dt.date.fromisoformat(bootstrap_since).replace(day=1)
        periods=[]
        while first<=through:
            periods.append(('pubMonth',first.strftime('%Y-%m')))
            first=(first.replace(day=28)+dt.timedelta(days=4)).replace(day=1)
    working=copy.deepcopy(state)
    for param,period in periods:
        attempts=3 if param=='pubDay' else 1
        for attempt in range(attempts):
            candidate=copy.deepcopy(working)
            try:
                bodies=[]
                for fmt in ('csv.zip','eforms.zip'):
                    path=Path(bootstrap_cache)/f'{period}-{fmt}' if bootstrap_cache and param=='pubMonth' else None
                    bodies.append(path.read_bytes() if path and path.exists() else request_bytes(f'{API}?{param}={period}&format={fmt}'))
                count=apply_export(candidate,*bodies)
            except (IncompleteExportError, URLError, TimeoutError, zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
                if attempt+1==attempts: raise
                delay=(15,45)[attempt]
                print(f'{period}: {exc}; retrying same daily export in {delay}s '
                      f'(attempt {attempt+2}/{attempts})',flush=True)
                time.sleep(delay)
            else:
                break
        working.clear();working.update(candidate)
        imports.append({'period':period,'source_period':period,'notices':count,
                        'sha256':[hashlib.sha256(b).hexdigest() for b in bodies]})
        print(f'öffentlichevergabe: {period}, {count} Bekanntmachungen',flush=True)
    working['last_day']=through.isoformat()
    known_procedures={n['procedure'] for n in working['notices'].values() if n['procedure']}
    working['outcomes']={key:v for key,v in working['outcomes'].items() if key.rsplit('|',1)[0] in known_procedures}
    state.clear();state.update(working)
    return imports

def external_url(url):
    p=urlsplit(url)
    if p.scheme not in ('http','https') or not p.hostname:return ''
    params=[(k,v) for k,v in parse_qsl(p.query,keep_blank_values=True) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid')]
    return urlunsplit(('https',p.netloc.lower(),p.path.rstrip('/'),urlencode(sorted(params)),''))

# Field captions that must never be stored as field values.
FIELD_LABEL=re.compile(r'^\s*(?:Vergabestelle|Erfüllungsort|Ort|Angebotsfrist|Teilnahmefrist|Bewerbungsfrist|'
                       r'Ausschreibungsfrist|Frist(?: für den Eingang der (?:Angebote|Teilnahmeanträge))?|'
                       r'Vergabenummer|Bekanntmachungs-ID|CPV)\b[^:\n]{0,40}:',re.I)

def field_value(value):
    """Return a cleaned source value, or '' for empty values and leaked captions."""
    value=clean(html.unescape(value or ''))
    if (not value or value.endswith(':') or FIELD_LABEL.match(value) or value.startswith('Keine Frist angegeben')
            or value.casefold()=='unbekannt'):
        return ''
    return value

def service_row(entry):
    body=source_content(entry); soup=BeautifulSoup(body,'html.parser')
    lines=soup.get_text('\n',strip=True)
    def field(label):
        # Horizontal whitespace only: an empty value must not swallow the next caption.
        m=re.search(re.escape(label)+r'[ \t]*:[ \t]*([^\n]*)',lines,re.I)
        return field_value(m.group(1)) if m else ''
    end=offer_deadline(entry)
    pub=entry.get('published') or entry.get('updated') or ''
    try: pub=parsedate_to_datetime(pub).isoformat()
    except (ValueError,TypeError): pub=''
    return dict(title=clean(html.unescape(entry.get('title',''))),url=entry.get('link',''),buyer=field('Vergabestelle'),
        location=field('Erfüllungsort'),description=soup.get_text(' ',strip=True),deadline=end.isoformat() if end else '',
        deadline_kind='Teilnahmefrist' if 'Teilnahmefrist' in lines else 'Angebotsfrist',deadline_has_time=True,
        publication=pub,source='service.bund.de',groups=['service.bund.de'],kind='competition',lot_id='',notice_id='',
        documents=[a.get('href','') for a in soup.find_all('a',href=True)],service_body=body)

def fetch_service(url):
    body=request_bytes(url)
    # HTML error pages and malformed RSS must not count as a successful empty feed.
    root=ET.fromstring(body)
    if root.tag.split('}')[-1] != 'rss' or root.find('channel') is None:raise ValueError('Source returned no valid RSS channel')
    self_link=root.find('./channel/{http://www.w3.org/2005/Atom}link[@rel="self"]')
    requested=parse_qs(urlsplit(url).query).get('q', [])
    returned=parse_qs(urlsplit(self_link.get('href','') if self_link is not None else '').query).get('q', [])
    if len(requested)!=1 or returned!=requested:
        raise ValueError('service.bund.de RSS does not confirm the requested search term')
    parsed=feedparser.parse(body)
    rows=[]
    for entry in parsed.entries:
        if not entry.get('link') or not external_url(entry['link']) or not canonical_key({'link':entry['link']}):
            raise ValueError('service.bund.de RSS entry has no valid identity')
        rows.append(service_row(entry))
    return rows

SERVICE_FIELDS=('externalId','title','creationDate','contractingAuthority','place','bidDeadline','cpv','detailUrl')

class IncompleteService(ValueError):
    """A service.bund.de export could not be read or interpreted reliably."""

def service_deadline(value):
    """Parse the structured bid deadline in Europe/Berlin without inventing a time.

    The export renders deadlines that the portal shows as a bare date as local
    midnight. Such values are kept as date-only deadlines that end with the day.
    """
    if value in (None,''):
        return None,False
    if not isinstance(value,str):
        raise IncompleteService('Unrecognized bidDeadline value')
    try:
        parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError as exc:
        raise IncompleteService('Unrecognized bidDeadline value') from exc
    parsed=parsed.replace(tzinfo=BERLIN) if parsed.tzinfo is None else parsed.astimezone(BERLIN)
    if (parsed.hour,parsed.minute,parsed.second)==(0,0,0):
        return parsed.replace(hour=23,minute=59,second=59),False
    return parsed,True

def service_json_row(item, term):
    if not isinstance(item,dict) or any(k not in item for k in SERVICE_FIELDS):
        raise IncompleteService('service.bund.de JSON entry lacks expected fields')
    url=item['detailUrl'] if isinstance(item['detailUrl'],str) else ''
    if not external_url(url) or not canonical_key({'link':url}).startswith('https://service.bund.de/ausschreibungen/'):
        raise IncompleteService('service.bund.de JSON entry has no valid identity')
    title=field_value(item['title'] if isinstance(item['title'],str) else '')
    if not title:
        raise IncompleteService('service.bund.de JSON entry has no title')
    end,has_time=service_deadline(item['bidDeadline'])
    publication=''
    if isinstance(item['creationDate'],str) and item['creationDate']:
        try:
            publication=dt.datetime.fromisoformat(item['creationDate'].replace('Z','+00:00')).isoformat()
        except ValueError as exc:
            raise IncompleteService('Unrecognized creationDate value') from exc
    remark=item.get('remark') if isinstance(item.get('remark'),str) else ''
    soup=BeautifulSoup(remark,'html.parser')
    place=item['place'] if isinstance(item['place'],str) else ''
    cpv=sorted({c for c in re.findall(r'\b\d{8}(?:-\d)?\b',item['cpv'] or '')}) if isinstance(item['cpv'],str) else []
    return dict(title=title,url=url,buyer=field_value(item['contractingAuthority'] if isinstance(item['contractingAuthority'],str) else ''),
        location=field_value(place.splitlines()[0] if place.strip() else ''),description=soup.get_text(' ',strip=True),
        deadline=end.isoformat() if end else '',deadline_kind='Angebotsfrist' if end else '',deadline_has_time=has_time,
        publication=publication,source='service.bund.de',groups=[term],kind='competition',lot_id='',notice_id='',
        external_id=field_value(str(item['externalId'] or '')),cpv=cpv,
        category=field_value(item.get('category') if isinstance(item.get('category'),str) else ''),
        procedure_type=field_value(item.get('procedureType') if isinstance(item.get('procedureType'),str) else ''),
        regulation=field_value(item.get('procurementRegulation') if isinstance(item.get('procurementRegulation'),str) else ''),
        documents=[a.get('href','') for a in soup.find_all('a',href=True)],service_body='')

def fetch_service_json(term, url):
    body=request_bytes(url)
    try:
        data=json.loads(body)
    except (ValueError,UnicodeDecodeError) as exc:
        raise IncompleteService(f'service.bund.de returned no JSON for "{term}"') from exc
    if not isinstance(data,list):
        raise IncompleteService(f'service.bund.de JSON for "{term}" is not a result list')
    rows,errors={},[]
    for item in data:
        try:
            row=service_json_row(item,term)
        except IncompleteService as exc:
            # One unreadable entry must not discard the whole search.
            ident=item.get('externalId') if isinstance(item,dict) else None
            errors.append(f'{term}: Eintrag {ident or "ohne ID"}: {exc}')
            continue
        rows[canonical_key({'link':row['url']})]=row
    if data and not rows:
        raise IncompleteService(f'No readable entry in service.bund.de JSON for "{term}"')
    return rows,errors

def refresh_service(state, urls, now, previous_feed, sleep=time.sleep):
    """Read all 25 searches; a failed search keeps its previously known rows.

    Raises IncompleteService only if no search could be read at all, so the last
    valid inventory is preserved unchanged.
    """
    previous=state.get('service') or {}
    meta=dict(state.get('service_meta') or {})
    attempted=now.isoformat()
    found,errors,ok_terms=({},[],[])
    queries=service_feeds.json_urls(urls)
    for index,(term,url) in enumerate(queries):
        if index:
            sleep(service_feeds.CRAWL_DELAY)
        try:
            rows,entry_errors=fetch_service_json(term,url)
        except (IncompleteService, URLError, TimeoutError, OSError) as exc:
            errors.append(f'{term}: {type(exc).__name__}: {exc}')
            continue
        errors.extend(entry_errors)
        ok_terms.append(term)
        for key,row in rows.items():
            if key in found:
                found[key]['groups']=sorted(set(found[key]['groups'])|{term})
            else:
                found[key]=row
    if not ok_terms:
        raise IncompleteService('No service.bund.de search could be read: '+'; '.join(errors[:3]))
    failed=set(term for term,_ in queries)-set(ok_terms)
    # Feed absence is no cancellation: rows of failed searches remain until read again.
    for key,row in previous.items():
        if key not in found and failed & set(row.get('groups') or []):
            found[key]=row
    state['service']=found
    complete=not errors
    meta.update(attempted_at=attempted,last_success=attempted,queries=len(queries),queries_ok=len(ok_terms),
                errors=errors,notices=len(found),complete=complete)
    if complete:
        meta['last_complete']=attempted
    state['service_meta']=meta
    print(f'service.bund.de: {len(ok_terms)}/{len(queries)} Suchen gelesen, {len(found)} Bekanntmachungen gespeichert',flush=True)

def ov_rows(state, now):
    rows=[]
    replaced=set(state['superseded'])
    for nid,n in state['notices'].items():
        for original in n['entries']:
            row=dict(original);row['source']='öffentlichevergabe.de'
            row['rating'],row['reason']=relevance(row['title'],row['description'],row['kind'])
            # Apply established exclusions as well, except site logistics which remain reviewable.
            from optirent_filter import UNRELATED_TRADES
            if UNRELATED_TRADES.search(row['title']) and not re.search('baulogistik|baustelleneinrichtung',row['title'],re.I):
                row['rating']='Nicht passend';row['reason']='Separat ausgeschriebenes Nebengewerk.'
            end=dt.datetime.fromisoformat(row['deadline']) if row['deadline'] else None
            outcome=state['outcomes'].get(n['procedure']+'|'+row['lot_id'])
            if nid in replaced: row['status']='Ersetzt'
            elif row['kind'] not in ('competition','planning','consultation'):row['status']='Archiv'
            elif end and end<=now:row['status']='Abgelaufen'
            elif outcome and outcome['publication']>=row['publication'] and outcome['decision'] in ('selec-w','clos-nw'):
                row['status']='Abgeschlossen'
            elif not end:
                row['status']='Status prüfen';row['rating']='Prüfen';row['reason']+=' Keine auslesbare Angebots-/Teilnahmefrist.'
            else:row['status']='Aktuell'
            rows.append(row)
    return rows

def norm(s):
    return re.sub(r'[^\w]+','',unicodedata.normalize('NFKC',html.unescape(s)).casefold())

def signature(row):
    # No title-only matching, and no merging of different lots inside one source.
    if not row['buyer'] or not row['deadline']:return None
    return (norm(row['title']),norm(row['buyer']),dt.datetime.fromisoformat(row['deadline']).isoformat())

def merge_rows(ov, service, now):
    active=[dict(r,sources=[r['source']],links=[r['url']],guid='ov:'+r['notice_id']+':'+r['lot_id']) for r in ov if r['status'] in ACTIVE and r['rating']!='Nicht passend']
    by_signature={};by_document={}
    for row in active:
        if signature(row):by_signature.setdefault(signature(row),[]).append(row)
        for link in [row['url']]+row['documents']:
            if external_url(link):by_document.setdefault(external_url(link),[]).append(row)
    # Known closed/non-relevant original offers suppress exact stale cross-source copies.
    blocked={signature(r) for r in ov if r['status'] in ('Abgeschlossen','Abgelaufen') or r['rating']=='Nicht passend'}-{None}
    merged=0
    from optirent_filter import UNRELATED_TRADES
    for source in service:
        row=dict(source)
        # A proven past deadline removes the entry from the active feed; an
        # unknown deadline never counts as expired.
        if row['deadline'] and dt.datetime.fromisoformat(row['deadline'])<=now:continue
        if UNRELATED_TRADES.search(row['title']):continue
        if signature(row) in blocked and signature(row) not in by_signature:continue
        candidates=by_signature.get(signature(row),[]) if signature(row) else []
        if not candidates:
            found={id(r):r for url in [row['url']]+row['documents'] for r in by_document.get(external_url(url),[])}
            candidates=list(found.values())
        if len(candidates)==1:
            target=candidates[0]
            if row['url'] not in target['links']:target['links'].append(row['url'])
            if row['source'] not in target['sources']:target['sources'].append(row['source'])
            # Preserve the original RSS identity when enriching an existing service.bund item.
            target['guid']=canonical_key({'link':row['url']});merged+=1
        else:
            row.update(status='Aktuell' if row['deadline'] else 'Status prüfen',rating='Prüfen',reason='Treffer aus service.bund.de; fehlende Fristen und Einzelheiten bitte in der Originalquelle prüfen.' if not row['deadline'] else 'Treffer aus den service.bund.de-Suchfeeds.',sources=[row['source']],links=[row['url']],guid=canonical_key({'link':row['url']}))
            active.append(row)
    active.sort(key=lambda r:(r['rating']!='Passend',r['deadline'] or '9999',r['title']))
    return active,merged

def track_new(seen_state, rows, now):
    """Persist all previously exposed RSS identities, including disappeared ones.

    A second run on the same date retains the day's new entries, while a new
    calendar day resets the daily list without forgetting earlier identities.
    """
    today=now.date().isoformat()
    previous=set(seen_state.get('seen_guids',[]))
    recent=set(seen_state.get('new_guids',[])) if seen_state.get('day')==today else set()
    current={row['guid'] for row in rows}
    newly_discovered=current-previous
    seen_state.update(schema=1,day=today,seen_guids=sorted(previous|current),
                      new_guids=sorted(recent|newly_discovered))
    return recent|newly_discovered


def add_evergabe(rows, reference_rows, source, now, seen_guids, aliases):
    if not source:
        return [], 0
    native_key = lambda r: 'ov:' + r['notice_id'].lower() + ':' + r['lot_id'].upper()
    active = {native_key(r) if r.get('notice_id') else r['guid']: r for r in rows}
    references = [(native_key(r), r) for r in reference_rows if r.get('notice_id')]
    references.extend((r['guid'], r) for r in rows if not r.get('notice_id'))
    ev_rows = list(source['rows'].values())
    ev_replacements = {f'ov:{nid}:{r["lot_id"]}' for r in ev_rows for nid in r['corrects']}
    extras, merged = [], 0
    for row in ev_rows:
        end = dt.datetime.fromisoformat(row['deadline']) if row['deadline'] else None
        keys = evergabe.matching_keys(row, references)
        key = next(iter(keys)) if len(keys) == 1 else None
        target = active.get(key)
        if target is not None:
            if row['url'] not in target['links']:
                target['links'].append(row['url'])
            if evergabe.SOURCE not in target['sources']:
                target['sources'].append(evergabe.SOURCE)
            if row['guid'] in seen_guids and target['guid'] not in seen_guids:
                # The same notice appeared on e-Vergabe before the official export caught up.
                aliases.setdefault(target['guid'], row['guid'])
            if (row['guid'] == key and str(target.get('version','')).isdigit()
                    and int(row['version']) > int(target['version'])):
                for field in ('deadline', 'deadline_has_time', 'deadline_kind', 'title', 'version'):
                    target[field] = row[field]
            merged += 1
        elif key is None and row['rating'] != 'Nicht passend':
            expired = end and end <= now
            superseded = row['guid'] in ev_replacements
            if not expired and not superseded:
                rows.append(dict(row, status='Aktuell' if end else 'Status prüfen'))
            else:
                item = radar_history.parse_feed(rss_bytes([row], now), {'evergabe':source})[0]
                item.update(status='evergabe_only', rss_present=False,
                            source_status='Ersetzt' if superseded else 'Abgelaufen')
                extras.append(item)
    if ev_replacements:
        rows[:] = [r for r in rows if not r.get('notice_id') or native_key(r) not in ev_replacements]
    rows[:] = [r for r in rows if evergabe.SOURCE not in r['sources'] or not r['deadline']
               or dt.datetime.fromisoformat(r['deadline']) > now]
    occupied = {r['guid'] for r in rows}
    for row in rows:
        alias = aliases.get(row['guid'])
        if alias and alias not in occupied:
            row['guid'] = alias
            occupied.add(alias)
    return extras, merged


def deadline_label(r):
    if not r['deadline']:return 'Keine Frist angegeben – prüfen'
    value=dt.datetime.fromisoformat(r['deadline']).astimezone(BERLIN)
    return value.strftime('%d.%m.%Y %H:%M') if r['deadline_has_time'] else value.strftime('%d.%m.%Y')+' (ohne Uhrzeit)'

def description_html(r):
    e=html.escape
    # Values follow the caption on the same line; the web view reads the first three.
    extra=''
    if r.get('external_id'):extra+=f'<br>Bekanntmachungs-ID: {e(r["external_id"])}'
    if r.get('cpv'):extra+=f'<br>CPV: {e(", ".join(r["cpv"]))}'
    parts=[f'<p><b>{e(r["rating"])}</b> – {e(r["reason"])}</p>',f'<p>Vergabestelle: {e(r["buyer"] or "unbekannt")}<br>Erfüllungsort: {e(r["location"] or "unbekannt")}<br>{e(r["deadline_kind"] or "Frist")}: {e(deadline_label(r))}{extra}</p>',f'<p>{e(r["description"])}</p>',f'<p>Quellen: {e(", ".join(r["sources"]))}<br>Suchgruppen: {e(", ".join(r["groups"]))}</p>']
    parts+=['<p><a href="'+e(url,quote=True)+'">Originalbekanntmachung</a></p>' for url in r['links'] if external_url(url)]
    return ''.join(parts)

def rss_bytes(rows, now, source_warning=''):
    root=ET.Element('rss',version='2.0');ch=ET.SubElement(root,'channel')
    ET.SubElement(ch,'title').text='OPTIRENT – Aktuelle Ausschreibungen'
    ET.SubElement(ch,'link').text=PUBLIC
    ET.SubElement(ch,'description').text=('Container- und Modulbau aus öffentlichen Vergabequellen. Prüffälle sind gekennzeichnet.'+(' '+source_warning if source_warning else ''))
    ET.SubElement(ch,'lastBuildDate').text=format_datetime(now)
    for r in rows:
        item=ET.SubElement(ch,'item');ET.SubElement(item,'title').text=f'[{r["rating"]}] {r["title"]}'
        ET.SubElement(item,'link').text=r['url'];ET.SubElement(item,'guid',isPermaLink='false').text=r['guid']
        ET.SubElement(item,'description').text=description_html(r)
        if r['publication']:
            ET.SubElement(item,'pubDate').text=format_datetime(dt.datetime.fromisoformat(r['publication'].replace('Z','+00:00')))
    data=ET.tostring(root,encoding='utf-8',xml_declaration=True);ET.fromstring(data)
    if len({r['guid'] for r in rows})!=len(rows):raise ValueError('Duplicate RSS identities')
    return data

PAGE = Template(r'''<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OPTIRENT Ausschreibungsradar</title>
<style>
  body { font: 1rem/1.5 system-ui, sans-serif; color: #173442; background: #f1f5f7; margin: 0 }
  main { max-width: 66rem; margin: auto; padding: clamp(1rem, 3vw, 2rem) }
  a { color: #00607c }
  h1, h2, h3 { line-height: 1.2; margin: 0 0 .65rem }
  p { margin: .55rem 0 }
  header, form { margin-bottom: 1.5rem }
  header ul { padding-left: 1.25rem }
  .warning { color: #86320d }
  form { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 2fr) minmax(0, 1fr) minmax(0, 1fr); gap: .75rem }
  label { display: grid; gap: .25rem; font-weight: 600 }
  input, select, button { font: inherit; color: inherit; background: white; padding: .6rem;
    border: 1px solid #8198a3; border-radius: .35rem; min-width: 0; width: 100%; box-sizing: border-box }
  button { cursor: pointer; width: auto }
  button:disabled { cursor: wait; opacity: .65 }
  dialog { width: min(32rem, calc(100% - 3rem)); box-sizing: border-box; color: inherit;
    border: 1px solid #8198a3; border-radius: .55rem; padding: 1.25rem }
  dialog::backdrop { background: rgb(23 52 66 / 45%) }
  dialog textarea { box-sizing: border-box; width: 100%; font: .85rem/1.5 monospace }
  :focus-visible { outline: 3px solid #007898; outline-offset: 3px }
  article { padding: 1.1rem; background: white; border: 1px solid #cbdce4;
    border-radius: .55rem; margin: .85rem 0; overflow-wrap: anywhere }
  article small { display: block; color: #405d6a; margin-bottom: .45rem }
  details { margin-top: .55rem }
  summary { cursor: pointer }
  footer { margin-top: 1.5rem }
  [hidden] { display: none }
  @media (max-width: 44rem) { form { grid-template-columns: 1fr } }
</style>
</head>
<body>
<main>
  <header>
    <h1>OPTIRENT Ausschreibungsradar</h1>
    <p>Datenstand <time id="snapshot" datetime="{{ updated_at }}">{{ updated_at_display }}</time></p>
    <p id="stale" class="warning" hidden>Der angezeigte Abrufstand stammt von einem früheren Berliner Kalendertag.</p>
    <ul aria-label="Quellenstatus">
      {% for source in sources %}
      <li{% if not source.complete %} class="warning"{% endif %}>
        <strong>{{ source.name }}</strong> · {{ source.coverage }}{% if source.error %} · {{ source.error }}{% endif %}
      </li>
      {% endfor %}
    </ul>
    <p><a href="optirent-ausschreibungen.xml">RSS-Feed abonnieren</a> · <a href="radar-status.json">Abrufstatus</a></p>
  </header>
  <form id="filters" hidden>
    <label>Ansicht
      <select id="scope">
        <option value="neu">Neue Ausschreibungen</option>
        <option value="aktiv">Alle aktiven Ausschreibungen</option>
        <option value="pruefen">Frist unbekannt – prüfen</option>
        <option value="offen">Offene Meldungen</option>
        <option value="aenderungen">Änderungen und Berichtigungen</option>
        <option value="archiv">Archiv (Historie)</option>
      </select>
    </label>
    <label>Suche <input type="search" id="search" placeholder="Titel, Ort oder Vergabestelle"></label>
    <label>Einstufung
      <select id="rating"><option value="">Alle</option><option>Passend</option><option>Prüfen</option></select>
    </label>
    <label>Frist
      <select id="deadline-filter"><option value="">Alle</option><option value="active">Frist läuft</option>
        <option value="unknown_deadline">Frist unbekannt</option><option value="expired">Frist abgelaufen</option></select>
    </label>
  </form>
  <noscript><p>Für die Ansichten ist JavaScript erforderlich. Der <a href="optirent-ausschreibungen.xml">aktive RSS-Feed</a>,
    die <a href="optirent-ausschreibungen-neu.json">Tagesdatei mit offenen Ereignissen</a> und die
    <a href="optirent-ausschreibungen-historie.json">Historie</a> sind direkt verfügbar.</p></noscript>
  <section aria-labelledby="heading">
    <h2 id="heading"></h2>
    <p id="scope-note"></p>
    <p id="count" role="status"></p>
    <button id="seen-all" type="button" hidden>Alle offenen Meldungen als gesehen markieren</button>
    <button id="seen-device" type="button" hidden>Diesen Browser freigeben</button>
    <p id="seen-status" role="status" hidden></p>
    <p id="error" class="warning" role="alert" hidden></p>
    <button id="retry" type="button" hidden>Erneut laden</button>
    <div id="results"></div>
  </section>
  <footer>
    „Prüfen“ umfasst unter anderem unklare Leistungen, Vorinformationen und Einträge ohne gesicherte Frist.
    Maßgeblich sind die Originalunterlagen.
  </footer>
  <dialog id="seen-dialog" aria-labelledby="seen-title" aria-describedby="seen-summary">
    <h2 id="seen-title">Alle offenen Meldungen bestätigen</h2>
    <p id="seen-summary"></p>
    <button id="seen-cancel" type="button" autofocus>Abbrechen</button>
    <button id="seen-confirm" type="button">Als gesehen bestätigen</button>
  </dialog>
  <dialog id="device-dialog" aria-labelledby="device-title">
    <h2 id="device-title">Diesen Browser einmalig freigeben</h2>
    <p>Für die einmalige Einrichtung benötigt die Radar-Verwaltung diesen öffentlichen Geräteschlüssel.</p>
    <label>Öffentlicher Geräteschlüssel <textarea id="device-key" rows="3" readonly spellcheck="false"></textarea></label>
    <p><button id="device-copy" type="button">Geräteschlüssel kopieren</button>
      <button id="device-check" type="button">Freigabe prüfen</button></p>
    <p id="device-status" role="status"></p>
    <button id="device-close" type="button" autofocus>Schließen</button>
  </dialog>
</main>
<script>
const feedFile = 'optirent-ausschreibungen.xml';
const deltaFile = 'optirent-ausschreibungen-neu.json';
const historyFile = 'optirent-ausschreibungen-historie.json';
const seenEndpoint = 'https://optirent-radar-gesehen.freshash4096.chatgpt.site/v1/seen';
const eventLabels = {
  new: 'Neuaufnahme', changed: 'Änderung', correction: 'Berichtigung',
  reappeared: 'Wieder im Bestand', left_feed: 'Aus dem Feed verschwunden'
};
const fieldLabels = {
  title: 'Titel', deadline: 'Frist', buyer: 'Vergabestelle', location: 'Erfüllungsort',
  procedure_id: 'Verfahrenskennung', lot_id: 'Los-ID', notice_id: 'Bekanntmachungs-ID',
  rating: 'Einstufung', status: 'Bestand', source_status: 'Quellenstatus',
  sources: 'Quellen', corrects: 'Berichtigungsverweis', description: 'Beschreibung',
  publication: 'Veröffentlichung', version: 'Version', original_source: 'Originalquelle',
  rss_present: 'RSS-Vorkommen', rss_guid: 'RSS-Kennung', key: 'Datensatzkennung'
};
const views = {
  neu: {file: deltaFile, unit: 'Neuaufnahmen'},
  aktiv: {file: feedFile, unit: 'aktive Ausschreibungen mit laufender Frist',
    note: 'Aktiver Feed mit belegter, noch laufender Angebots- oder Teilnahmefrist. Einträge ohne belegte Frist stehen unter „Frist unbekannt – prüfen“.'},
  pruefen: {file: feedFile, unit: 'Einträge ohne belegte Frist',
    note: 'Aktive Einträge, für die die Quelle keine Angebots- oder Teilnahmefrist liefert. Bitte die Frist in der Originalbekanntmachung prüfen. Eine unbekannte Frist gilt nicht als abgelaufen.'},
  offen: {file: deltaFile, unit: 'offene Meldeereignisse',
    note: 'Ereignisse ohne Gesehen- oder Zustellbestätigung. Ereignisse zu nachweislich abgelaufenen Ausschreibungen werden technisch archiviert (keine Gesehen-Bestätigung) und stehen in der Historie. Einträge mit unbekannter Frist bleiben offen.'},
  aenderungen: {file: historyFile, unit: 'Änderungs- und Berichtigungsereignisse',
    note: 'Erfasste Änderungen und Berichtigungen aus der Historie, einschließlich bereits gemeldeter Ereignisse.'},
  archiv: {file: historyFile, unit: 'Bekanntmachungs-/Losdatensätze',
    note: 'Alle historisch erfassten Datensätze mit ihrem letzten erfassten Stand. Das Verschwinden aus dem Feed belegt keine Aufhebung.'}
};

const byId = id => document.getElementById(id);
const scope = byId('scope'), search = byId('search'), rating = byId('rating'), deadlineFilter = byId('deadline-filter');
const results = byId('results'), count = byId('count'), error = byId('error'), retry = byId('retry');
const seenAll = byId('seen-all'), seenStatus = byId('seen-status'), seenDialog = byId('seen-dialog');
const deviceButton = byId('seen-device'), deviceDialog = byId('device-dialog');
const deviceKey = byId('device-key'), deviceStatus = byId('device-status');
const snapshot = byId('snapshot').dateTime;
const berlinDate = new Intl.DateTimeFormat('sv-SE', {timeZone: 'Europe/Berlin'});
const dateTime = new Intl.DateTimeFormat('de-DE', {
  timeZone: 'Europe/Berlin', dateStyle: 'medium', timeStyle: 'short'
});
const sourceCache = new Map();
let activeView;
let visibleCards = [];
let requestNumber = 0;
let openQueue;
let checkingQueue = false;
let deviceReady = false;
let bulkSelection;

if (berlinDate.format(new Date(snapshot)) < berlinDate.format(new Date())) byId('stale').hidden = false;

function readFeed(xml) {
  const root = new DOMParser().parseFromString(xml, 'application/xml').documentElement;
  const channel = root.querySelector('channel');
  if (root.localName !== 'rss' || root.querySelector('parsererror') || !channel?.querySelector('lastBuildDate')) {
    throw new Error('Ungültiger RSS-Feed');
  }
  return Array.from(channel.querySelectorAll('item'), item => {
    const text = field => item.querySelector(field)?.textContent || '';
    const [, rating, title] = text('title').match(/^\[(.*?)\]\s*(.*)$/s) || ['', '', text('title')];
    if (!text('guid') || !title) throw new Error('Unvollständiger RSS-Eintrag');
    const body = document.createElement('template');
    body.innerHTML = text('description');
    const [assessment, fields, description, groups] = body.content.querySelectorAll('p');
    // The existing RSS renderer separates these text nodes with <br>.
    const [buyer, location, deadline] = Array.from(fields?.childNodes || [])
      .filter(node => node.nodeType === Node.TEXT_NODE).map(node => node.textContent);
    const original = text('link');
    const key = text('guid');
    let [, noticeId, lotId] = key.match(/^ov:([^:]+):(.*)$/) || [];
    for (const link of [original, ...Array.from(body.content.querySelectorAll('a[href]'), a => a.getAttribute('href'))]) {
      const url = httpUrl(link);
      if (url?.hostname.replace(/^www\./, '') === 'oeffentlichevergabe.de') {
        noticeId ||= url.searchParams.get('noticeId');
        lotId ||= url.searchParams.get('lotId');
      }
    }
    const known = value => value && value !== 'unbekannt' ? value : '';
    return {
      key, title, rating, notice_id: noticeId, lot_id: lotId, publication: text('pubDate'),
      original_source: original, buyer: known(buyer?.replace(/^Vergabestelle:\s*/, '').trim()),
      location: known(location?.replace(/^Erfüllungsort:\s*/, '').trim()), deadline_text: deadline?.trim(),
      deadline: /Keine Frist/.test(deadline || '') ? '' : (deadline || '').replace(/^[^:]*:\s*/, '').trim(),
      description: [assessment, description, groups].map(p => p?.textContent).filter(Boolean).join('\n'),
      sources: Array.from(body.content.querySelectorAll('a[href]'), a => a.getAttribute('href'))
    };
  });
}

function readJson(data, file) {
  const event = value => typeof value?.id === 'string' && typeof value.key === 'string'
    && typeof value.kind === 'string' && typeof value.after?.title === 'string';
  const index = (list, expected) => Array.isArray(list) && list.length === expected
    && list.every(event) && new Set(list.map(item => item.id)).size === list.length;
  if (data?.schema !== 1) throw new Error('Unbekanntes Datenformat');
  if (file === deltaFile) {
    if (!index(data.daily_events, data.counts?.daily_events)
      || !index(data.pending_events, data.counts?.pending_events)
      || (data.day !== null && !/^\d{4}-\d{2}-\d{2}$/.test(data.day))
      || !Number.isInteger(data.counts.identified_procedures_among_new)
      || !Number.isInteger(data.counts.explicit_lot_ids_among_new)) {
      throw new Error('Unvollständige Tagesdatei');
    }
  } else {
    const records = data.records;
    if (!records || typeof records !== 'object' || Array.isArray(records)
      || !Array.isArray(data.snapshots) || !index(data.events, data.events?.length)) {
      throw new Error('Unvollständige Historie');
    }
    const events = new Map(data.events.map(item => [item.id, item]));
    const referenced = new Set();
    for (const [key, record] of Object.entries(records)) {
      if (record?.key !== key || typeof record.current?.title !== 'string' || !Array.isArray(record.event_ids)) {
        throw new Error('Unvollständiger Archivdatensatz');
      }
      for (const id of record.event_ids) {
        if (events.get(id)?.key !== key || referenced.has(id)) throw new Error('Fehlender Ereignisverweis');
        referenced.add(id);
      }
    }
    if (referenced.size !== events.size) throw new Error('Unvollständiger Ereignisindex');
    return {...data, eventsById: events};
  }
  return data;
}

function load(file) {
  if (!sourceCache.has(file)) {
    const url = new URL(file, document.baseURI);
    url.searchParams.set('stand', snapshot);
    const timeout = AbortSignal.timeout(15000);
    const fromPages = () => fetch(url, {cache: 'no-cache', signal: timeout}).then(async response => {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return file === feedFile ? readFeed(await response.text()) : readJson(await response.json(), file);
    });
    const source = file === deltaFile ? currentQueue().then(({data}) => data).catch(fromPages) : fromPages();
    sourceCache.set(file, source.catch(problem => {
      sourceCache.delete(file);
      throw problem;
    }));
  }
  return sourceCache.get(file);
}

async function currentQueue() {
  const options = {cache: 'no-store', signal: AbortSignal.timeout(15000)};
  const tip = await fetch('https://api.github.com/repos/Optirent/RSS-GPT/branches/main?check=' + Date.now(), options);
  if (!tip.ok) throw new Error('GitHub HTTP ' + tip.status);
  const commit = (await tip.json()).commit?.sha;
  if (!/^[0-9a-f]{40}$/.test(commit)) throw new Error('Ungültiger GitHub-Datenstand');
  const response = await fetch('https://raw.githubusercontent.com/Optirent/RSS-GPT/' + commit
    + '/docs/' + deltaFile, options);
  if (!response.ok) throw new Error('Tagesdatei HTTP ' + response.status);
  const data = readJson(await response.json(), deltaFile);
  const ids = new Set(data.pending_events.map(event => event.id));
  if (data.pending_events.some(event => !/^[0-9a-f]{64}$/.test(event.id)
    || !event.report_required || event.reported_at || event.seen_at)) {
    throw new Error('Ungültige offene Ereignisse im GitHub-Datenstand');
  }
  return {commit, data, ids};
}

function seenMessage(message) {
  seenStatus.textContent = message;
  seenStatus.hidden = !message;
}

function bytes64(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function sha256(bytes) {
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join('');
}

function openDeviceStore() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('optirent-radar-access', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('device');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function accessDevice(storeMode, operation) {
  const db = await openDeviceStore();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction('device', storeMode);
      const request = operation(transaction.objectStore('device'));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onabort = () => reject(transaction.error);
    });
  } finally {
    db.close();
  }
}

async function deviceCredentials(create) {
  const existing = await accessDevice('readonly', store => store.get('credentials'));
  if (existing || !create) return existing;
  const pair = await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, false, ['sign', 'verify']);
  const bytes = await crypto.subtle.exportKey('raw', pair.publicKey);
  const device = {id: await sha256(bytes), publicKey: bytes64(bytes), privateKey: pair.privateKey};
  await accessDevice('readwrite', store => store.put(device, 'credentials'));
  return device;
}

async function requestSeen(device, selection) {
  const body = JSON.stringify({...selection, device_id: device.id, request_id: crypto.randomUUID(), issued_at: Date.now()});
  const signature = await crypto.subtle.sign({name: 'ECDSA', hash: 'SHA-256'},
    device.privateKey, new TextEncoder().encode(body));
  const response = await fetch(seenEndpoint, {
    method: 'POST', headers: {'Content-Type': 'application/json', 'X-Radar-Signature': bytes64(signature)},
    body, cache: 'no-store', signal: AbortSignal.timeout(20000)
  });
  const data = await response.json();
  if (!response.ok) {
    const messages = {
      device: 'Dieser Browser ist noch nicht freigegeben.',
      device_time: 'Bitte prüfen Sie die Uhrzeit des Geräts.',
      snapshot: 'Die offene Liste hat sich geändert. Bitte prüfen Sie Ihre Auswahl erneut.'
    };
    if (data.error === 'device') deviceReady = false;
    throw new Error(messages[data.error] || 'Die zentrale Speicherung konnte nicht bestätigt werden.');
  }
  return data;
}

async function showDevice() {
  try {
    const device = await deviceCredentials(true);
    deviceKey.value = JSON.stringify({[device.id]: device.publicKey});
    deviceStatus.textContent = '';
    if (!deviceDialog.open) deviceDialog.showModal();
  } catch {
    seenMessage('Der Browser konnte den Geräteschlüssel nicht speichern.');
  }
}

async function checkDevice(showStatus = false) {
  try {
    const device = await deviceCredentials(false);
    if (!device) return;
    deviceReady = (await requestSeen(device, {mode: 'verify_device'})).ready === true;
    if (deviceReady) {
      deviceButton.hidden = true;
      if (deviceDialog.open) deviceDialog.close();
      if (showStatus && scope.value === 'offen') seenMessage('Dieser Browser ist für die zentrale Speicherung freigegeben.');
    }
  } catch (problem) {
    if (showStatus) deviceStatus.textContent = problem.message;
  }
}

async function saveSeen({selection, data, selected}) {
  seenMessage('Gesehen-Bestätigung wird zentral gespeichert …');
  try {
    const device = await deviceCredentials(false);
    const result = await requestSeen(device, selection);
    if (result.saved !== true || !/^[0-9a-f]{40}$/.test(result.commit)) {
      throw new Error('Die zentrale Speicherung konnte nicht bestätigt werden.');
    }
    deviceReady = true;
    // The response confirms the repository write. Refresh from that commit even
    // if GitHub Pages has yet to rebuild.
    sourceCache.delete(historyFile);
    const remaining = data.pending_events.filter(event => !selected.has(event.id));
    sourceCache.set(deltaFile, Promise.resolve({
      ...data, pending_events: remaining, counts: {...data.counts, pending_events: remaining.length}
    }));
    try {
      const resultUrl = 'https://raw.githubusercontent.com/Optirent/RSS-GPT/' + result.commit + '/docs/' + deltaFile;
      const updated = await fetch(resultUrl, {signal: AbortSignal.timeout(3500)});
      if (updated.ok) sourceCache.set(deltaFile, Promise.resolve(readJson(await updated.json(), deltaFile)));
    } catch {}
    if (scope.value === 'offen') {
      await show();
      seenMessage(selected.size === 1 ? 'Meldung als gesehen gespeichert.'
        : selected.size + ' Meldungen als gesehen gespeichert.');
    }
  } catch (problem) {
    if (scope.value === 'offen') {
      seenMessage(problem.message);
      deviceButton.hidden = deviceReady;
    }
  }
}

async function prepareSeen(event) {
  if (checkingQueue || !openQueue) return;
  const viewRequest = requestNumber;
  const displayed = openQueue;
  checkingQueue = seenAll.disabled = true;
  seenMessage('Offene Meldungen werden mit GitHub abgeglichen …');
  try {
    if (!await deviceCredentials(false)) {
      seenMessage('');
      await showDevice();
      return;
    }
    const {commit, data, ids} = await currentQueue();
    if (viewRequest !== requestNumber) return;
    const selectionChanged = event ? !ids.has(event.id)
      : displayed.length !== ids.size || displayed.some(entry => !ids.has(entry.id));
    if (selectionChanged) {
      sourceCache.set(deltaFile, Promise.resolve(data));
      await show();
      if (activeView === 'offen') seenMessage('Die offene Liste wurde aktualisiert. Bitte prüfen Sie die Auswahl und klicken Sie erneut.');
      return;
    }
    const eventIds = event ? [event.id] : [...ids].sort();
    const selection = {snapshot_commit: commit, mode: event ? 'single' : 'all', event_ids: eventIds};
    if (JSON.stringify(selection).length > 65000) {
      selection.event_ids_sha256 = await sha256(new TextEncoder().encode(JSON.stringify(eventIds)));
      delete selection.event_ids;
      if (viewRequest !== requestNumber) return;
    }
    const prepared = {selection, data, selected: new Set(eventIds)};
    if (event) {
      await saveSeen(prepared);
      return;
    }
    byId('seen-summary').textContent = eventIds.length + ' offene Meldungen als gesehen bestätigen? '
      + 'Die Auswahl umfasst auch Treffer außerhalb der aktuellen Filter.';
    bulkSelection = prepared;
    seenMessage('');
    seenDialog.showModal();
  } catch (problem) {
    if (viewRequest === requestNumber) seenMessage('Auswahl nicht verfügbar. ' + problem.message);
  } finally {
    checkingQueue = seenAll.disabled = false;
  }
}

function element(tag, text) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  return node;
}

function httpUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' || url.protocol === 'http:') return url;
  } catch {}
  return null;
}

function sourceName(url) {
  const host = url.hostname.replace(/^www\./, '');
  if (host === 'ted.europa.eu') return 'TED';
  if (host === 'oeffentlichevergabe.de') return 'öffentlichevergabe.de';
  return host;
}

function stamp(value, dateOnly = false) {
  if (!value) return 'unbekannt';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return value;
  if (dateOnly) return berlinDate.format(date).split('-').reverse().join('.');
  return dateTime.format(date);
}

function deadlineInfo(row) {
  if (row.deadline_text) return row.deadline_text;
  if (!row.deadline || /Keine Frist/.test(row.deadline)) return 'Keine Frist angegeben – prüfen';
  // German dates (dd.mm.yyyy) must not pass through Date(), which reads them as US dates.
  if (/^\d{2}\.\d{2}\.\d{4}/.test(row.deadline)) return 'Erfasste Frist: ' + row.deadline;
  // The compact history format lacks a date-only flag. A synthesized end of day
  // must not be presented as a time supplied by the authority.
  const dayOnly = /^\d{4}-\d{2}-\d{2}(?:$|T23:59:59)/.test(row.deadline);
  return 'Erfasste Frist: ' + stamp(row.deadline, dayOnly);
}

function deadlinePassed(row) {
  const legacy = row.deadline?.match(/^(\d{2})\.(\d{2})\.(\d{4})(?: (\d{2}:\d{2}))?/);
  if (legacy) {
    const [, day, month, year, time] = legacy;
    const berlinMinutes = new Intl.DateTimeFormat('sv-SE', {
      timeZone: 'Europe/Berlin', dateStyle: 'short', timeStyle: 'short'
    }).format(new Date(snapshot));
    return [year, month, day].join('-') + ' ' + (time || '23:59') < berlinMinutes;
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(row.deadline || '')) {
    return row.deadline < berlinDate.format(new Date(snapshot));
  }
  return Date.parse(row.deadline) <= Date.parse(snapshot);
}

// active | unknown_deadline | expired. An unknown deadline never counts as expired.
function deadlineState(row, event) {
  if (event?.sales_state) return event.sales_state;
  const value = row?.deadline || '';
  if (!value || /Keine Frist|^unbekannt$/i.test(value)) return 'unknown_deadline';
  const legacy = /^\d{2}\.\d{2}\.\d{4}/.test(value);
  if (!legacy && !Number.isFinite(Date.parse(value))) return 'unknown_deadline';
  return deadlinePassed(row) ? 'expired' : 'active';
}

function eventName(event) {
  return eventLabels[event.kind] || event.kind;
}

function eventState(event) {
  const states = [];
  if (event.seen_at) states.push('Gesehen am ' + stamp(event.seen_at));
  if (event.reported_at) states.push('Gemeldet am ' + stamp(event.reported_at));
  if (event.archived) states.push('Technisch archiviert am ' + stamp(event.archived.at)
    + ' (Frist abgelaufen' + (event.archived.deadline ? ': ' + event.archived.deadline : '') + '; keine Gesehen-Bestätigung)');
  return states.join(' · ') || (event.report_required ? 'Offen' : 'Ohne Meldepflicht');
}

function windowStatus(row, currentStatus) {
  const labels = {in_feed: 'Im aktiven Feed', ted_only: 'TED-only · außerhalb des aktiven Feeds',
    not_in_feed: 'Nicht mehr im aktiven Feed'};
  const status = labels[currentStatus] || currentStatus;
  const sourceStatus = ['Abgelaufen', 'Abgeschlossen', 'Ersetzt', 'Archiv', 'Status prüfen'].includes(row.source_status)
    ? row.source_status : '';
  return [status, sourceStatus, !sourceStatus && deadlinePassed(row) ? 'Frist abgelaufen' : ''].filter(Boolean).join(' · ');
}

function linksFor(row) {
  const urls = [row.original_source, ...(row.sources || [])].map(httpUrl).filter(Boolean);
  return [...new Map(urls.map(url => [url.href, url])).values()];
}

function detailValue(field, value) {
  if (field === 'deadline' && value) return deadlineInfo({deadline: value}).replace('Erfasste Frist: ', '');
  if (Array.isArray(value)) return value.join(', ') || '—';
  return value == null || value === '' ? '—' : String(value);
}

function revision(event) {
  const changed = event.changed_fields || [];
  const block = element('div');
  if (event.after.corrects?.length) {
    block.append(element('p', 'Berichtigt Bekanntmachung ' + event.after.corrects.join(', ')));
  }
  if (event.before && changed.length) {
    const list = element('ul');
    for (const field of changed) {
      const label = fieldLabels[field] || field;
      const value = ['description', 'sources'].includes(field) ? ''
        : ': ' + detailValue(field, event.before[field]) + ' → ' + detailValue(field, event.after[field]);
      list.append(element('li', label + value));
    }
    block.append(list);
  }
  return block;
}

function renderCard(row, event, record, history) {
  const card = element('article');
  card.dataset.key = event?.key || record?.key || row.key;
  if (event) card.dataset.eventId = event.id;
  const links = linksFor(row);
  const metadata = [event && eventName(event), row.rating || 'Ohne Einstufung',
    [...new Set(links.map(sourceName))].join(', ')].filter(Boolean).join(' · ');
  card.append(element('small', metadata));
  const title = element('h3');
  const titleText = row.title || 'Ausschreibung ohne Titel';
  if (links.length) {
    const link = element('a', titleText);
    link.href = links[0].href;
    title.append(link);
  } else {
    title.textContent = titleText;
  }
  const state = deadlineState(row, event);
  card.dataset.deadline = state;
  card.append(title, element('p', 'Vergabestelle: ' + (row.buyer || 'unbekannt')
    + ' · Ort: ' + (row.location || 'unbekannt')),
    element('p', deadlineInfo(row) + (state === 'unknown_deadline' ? ' · Frist unbekannt – prüfen' : '')));
  const availability = windowStatus(record?.current || row, event?.current_status || record?.current.status || row.status);
  if (availability) card.append(element('p', availability));
  const firstSeen = event?.first_seen || record?.first_seen;
  card.append(element('p', 'Veröffentlicht am ' + stamp(row.publication, true)
    + (firstSeen ? ' · Erstmals erfasst am ' + stamp(firstSeen) : '')));
  if (event) card.append(element('p', 'Ereignis erfasst am ' + stamp(event.observed_at) + ' · ' + eventState(event)));
  if (record && !event) card.append(element('p', 'Zuletzt erfasst am ' + stamp(record.last_seen)));
  if (row.lot_id || row.procedure_id) {
    card.append(element('small', 'Verfahrenskennung: ' + (row.procedure_id || 'unbekannt')
      + ' · Los-ID: ' + (row.lot_id || 'unbekannt')));
  }
  const details = element('details');
  details.append(element('summary', record && !event ? 'Verlauf und Quellen' : 'Details und Quellen'));
  if (row.notice_id) details.append(element('p', 'Bekanntmachungs-ID: ' + row.notice_id));
  if (row.description) details.append(element('p', row.description));
  const sources = element('ul');
  for (const url of links) {
    const item = element('li');
    const link = element('a', 'Original bei ' + sourceName(url));
    link.href = url.href;
    item.append(link);
    sources.append(item);
  }
  if (links.length) details.append(sources);
  if (event) details.append(revision(event));
  if (record && !event) {
    const timeline = element('ol');
    for (const id of [...record.event_ids].reverse()) {
      const entry = history.eventsById.get(id);
      const item = element('li', stamp(entry.observed_at) + ': ' + eventName(entry) + ' · ' + eventState(entry));
      item.append(revision(entry));
      timeline.append(item);
    }
    details.append(timeline);
  }
  card.append(details);
  return card;
}

function newerFirst(left, right) {
  return Date.parse(right) - Date.parse(left);
}

function viewRows(view, data) {
  if (view === 'aktiv') return data.filter(row => deadlineState(row) !== 'unknown_deadline').map(row => ({row}));
  if (view === 'pruefen') return data.filter(row => deadlineState(row) === 'unknown_deadline').map(row => ({row}));
  if (view === 'archiv') return Object.values(data.records)
    .sort((a, b) => newerFirst(a.last_seen, b.last_seen) || a.current.title.localeCompare(b.current.title, 'de'))
    .map(record => ({row: record.current, record, history: data}));
  const events = view === 'offen' ? data.pending_events : view === 'neu'
    ? data.daily_events.filter(event => event.kind === 'new')
    : data.events.filter(event => event.kind === 'changed' || event.kind === 'correction');
  // Show the latest corrected data of the record; the event keeps its original
  // before/after values for the change list.
  return [...events].sort((a, b) => newerFirst(a.observed_at, b.observed_at)).map(event => ({
    row: event.current || data.records?.[event.key]?.current || event.after, event, record: data.records?.[event.key]
  }));
}

function normalize(text) {
  return text.toLocaleLowerCase('de').normalize('NFC').replace(/\s+/g, ' ').trim();
}

function filter() {
  if (!activeView) return;
  const query = normalize(search.value);
  let matches = 0;
  for (const {card, searchText, row} of visibleCards) {
    card.hidden = Boolean((rating.value && row.rating !== rating.value) || !searchText.includes(query)
      || (deadlineFilter.value && card.dataset.deadline !== deadlineFilter.value));
    if (!card.hidden) matches++;
  }
  const total = visibleCards.length;
  const unit = views[activeView].unit;
  const base = (matches === total ? total : matches + ' von ' + total) + ' ' + unit;
  count.textContent = matches ? base : 'Keine Treffer · ' + base;
}

async function show() {
  const view = scope.value;
  const selection = views[view];
  const request = ++requestNumber;
  activeView = null;
  openQueue = null;
  seenAll.hidden = true;
  deviceButton.hidden = view !== 'offen' || deviceReady;
  seenMessage('');
  visibleCards = [];
  results.replaceChildren();
  error.hidden = retry.hidden = true;
  byId('heading').textContent = scope.selectedOptions[0].textContent;
  byId('scope-note').textContent = selection.note || '';
  count.textContent = 'Daten werden geladen …';
  try {
    const data = await load(selection.file);
    if (request !== requestNumber) return;
    const rows = viewRows(view, data);
    if (view === 'neu') {
      byId('scope-note').textContent = data.day
        ? 'Erfassungstag ' + data.day.split('-').reverse().join('.') + ' · '
          + data.counts.identified_procedures_among_new + ' bekannte Verfahrenskennungen · '
          + data.counts.explicit_lot_ids_among_new + ' explizite Bekanntmachungs-/Loskombinationen. '
          + 'LOT-0000 kann das Gesamtverfahren bezeichnen.'
        : 'Es wurde noch kein Erfassungstag gespeichert.';
    }
    const fragment = document.createDocumentFragment();
    if (view === 'offen') {
      openQueue = data.pending_events;
      seenAll.hidden = !openQueue.length;
    }
    visibleCards = rows.map(({row, event, record, history}) => {
      const card = renderCard(row, event, record, history);
      if (view === 'offen') {
        const button = element('button', 'Als gesehen markieren');
        button.type = 'button';
        button.setAttribute('aria-label', 'Als gesehen markieren: ' + row.title);
        button.addEventListener('click', () => prepareSeen(event));
        card.append(button);
      }
      fragment.append(card);
      return {card, row, searchText: normalize(card.textContent)};
    });
    results.append(fragment);
    activeView = view;
    filter();
  } catch (problem) {
    if (request !== requestNumber) return;
    sourceCache.delete(selection.file);
    count.textContent = '';
    error.textContent = 'Diese Ansicht konnte nicht geladen werden (' + selection.file + ', '
      + (problem.name === 'TimeoutError' ? 'Zeitüberschreitung' : problem.message) + ').';
    error.hidden = retry.hidden = false;
  }
}

function syncView() {
  const hash = location.hash.slice(1);
  scope.value = Object.hasOwn(views, hash) ? hash : 'neu';
  show();
}
search.addEventListener('input', filter);
rating.addEventListener('change', filter);
deadlineFilter.addEventListener('change', filter);
scope.addEventListener('change', () => { location.hash = scope.value; });
byId('filters').addEventListener('submit', event => event.preventDefault());
retry.addEventListener('click', show);
seenAll.addEventListener('click', () => prepareSeen());
byId('seen-cancel').addEventListener('click', () => seenDialog.close());
byId('seen-confirm').addEventListener('click', async () => {
  if (checkingQueue || !bulkSelection) return;
  const prepared = bulkSelection;
  seenDialog.close();
  checkingQueue = seenAll.disabled = true;
  try {
    await saveSeen(prepared);
  } finally {
    checkingQueue = seenAll.disabled = false;
  }
});
seenDialog.addEventListener('close', () => { bulkSelection = null; });
deviceButton.addEventListener('click', showDevice);
byId('device-close').addEventListener('click', () => deviceDialog.close());
byId('device-check').addEventListener('click', () => checkDevice(true));
byId('device-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(deviceKey.value);
    deviceStatus.textContent = 'Geräteschlüssel kopiert.';
  } catch {
    deviceKey.select();
    deviceStatus.textContent = 'Geräteschlüssel markiert. Bitte manuell kopieren.';
  }
});
window.addEventListener('hashchange', syncView);
byId('filters').hidden = false;
syncView();
checkDevice();
</script>
</body>
</html>
''', autoescape=True, trim_blocks=True, lstrip_blocks=True)


def page_html(status):
    sources = []
    for name, prefix, watermark in (
        ('öffentlichevergabe.de', 'ov', 'through'),
        ('TED', 'ted', 'ted_through'),
        ('service.bund.de', 'service', None),
    ):
        complete = status.get(prefix + '_status') == 'complete'
        if watermark:
            through = status.get(watermark) or 'unbekannt'
            coverage = ('Vollständig bis ' if complete else 'Abruf unvollständig · letzter vollständiger Stand ') + through
        else:
            coverage = 'Abruf vollständig' if complete else 'Abruf unvollständig · letzter verfügbarer Bestand'
        if prefix == 'ted' and status.get('ted_preliminary_day') and status.get('ted_preliminary_notices') is not None:
            day = status['ted_preliminary_day']
            coverage += f' · vorläufig auch {day[8:10]}.{day[5:7]}.'
        if prefix == 'service' and status.get('service_status') == 'partial':
            coverage = (f'{status.get("service_queries_ok", "?")} von {status.get("service_queries", 25)} Suchen gelesen'
                        ' · fehlgeschlagene Suchen behalten den letzten bekannten Bestand')
        if prefix == 'service' and status.get('service_unknown_deadlines'):
            coverage += f' · {status["service_unknown_deadlines"]} Bekanntmachungen ohne Angebotsfrist im Export'
        sources.append(dict(name=name, complete=complete, coverage=coverage))
    if 'evergabe_status' in status:
        complete = status['evergabe_status'] == 'complete'
        last = status.get('evergabe_through')
        observed = dt.datetime.fromisoformat(last).astimezone(BERLIN).strftime('%d.%m.%Y %H:%M %Z') if last else 'unbekannt'
        coverage = ('Portalbestand geprüft am ' if complete else 'Abruf unvollständig · letzter vollständiger Abruf ') + observed
        if status['evergabe_status'] == 'partial':
            coverage += ' · einzelne Bekanntmachungen werden erneut geprüft'
        sources.append(dict(name=evergabe.SOURCE, complete=complete, coverage=coverage, error=status.get('evergabe_error')))
    return PAGE.render(updated_at=status['updated_at'], updated_at_display=status['updated_at_display'],
                       sources=sources).encode('utf-8')

def publish(state, rows, status, root, seen_state, history_rows=None, known_history_rows=None):
    """known_history_rows update only notices the history already knows.

    They carry corrected data for notices that left the active feed (for example
    with a proven past deadline) without opening records for long-expired notices.
    """
    warnings=[]
    if status.get('ov_status')=='stale':
        warnings.append('öffentlichevergabe.de ist nur bis '+str(status['through'])+' vollständig importiert')
    if status.get('ted_status')=='stale':
        warnings.append('TED ist nur bis '+str(status.get('ted_through') or 'unbekannt')+' vollständig importiert')
    if status.get('service_status')=='partial':
        warnings.append('service.bund.de: '+str(status.get('service_queries_ok','?'))+' von '
                        +str(status.get('service_queries',25))+' Suchen gelesen; für fehlgeschlagene Suchen gilt der letzte bekannte Bestand')
    if status.get('service_status')=='stale':
        warnings.append('service.bund.de konnte nicht aktuell abgerufen werden; letzter verfügbarer Bestand')
    if status.get('evergabe_status') in ('stale', 'partial'):
        warnings.append('evergabe-online.de: letzter erfolgreicher Abruf ' + (status.get('evergabe_through') or 'unbekannt'))
    source_warning=('ACHTUNG: '+'. '.join(warnings)+'.' if warnings else '')
    payloads={'docs/optirent-ausschreibungen.xml':rss_bytes(rows,dt.datetime.fromisoformat(status['updated_at']),source_warning),
              'docs/index.html':page_html(status),
              'docs/radar-status.json':json.dumps(status,ensure_ascii=False,indent=2).encode(),
              'data/radar-state.json':json.dumps(state,ensure_ascii=False,separators=(',',':')).encode(),
              'data/radar-seen.json':json.dumps(seen_state,ensure_ascii=False,indent=2).encode()}
    history_path=root/radar_history.HISTORY
    if not history_path.exists():
        raise ValueError('Persistent history missing; run radar_history.py migrate before publishing')
    history=json.loads(history_path.read_text(encoding='utf-8'))
    radar_history.validate(history)
    for receipt_path in sorted((root/'data/radar-receipts').glob('*.json')):
        radar_history.acknowledge(history,**json.loads(receipt_path.read_text(encoding='utf-8')))
    feed=payloads['docs/optirent-ausschreibungen.xml']
    observed=radar_history.parse_feed(feed,state)
    if history_rows:
        current={r['key'] for r in observed}
        observed.extend(r for r in history_rows if r['key'] not in current)
    if known_history_rows:
        current={r['key'] for r in observed}
        observed.extend(r for r in known_history_rows
                        if r['key'] not in current and r['key'] in history['records'])
    radar_history.capture(history,observed,status['updated_at'],
                          'feed:'+hashlib.sha256(feed).hexdigest(),
                          {'ov_status':status.get('ov_status'),'through':status.get('through'),
                           'service_status':status.get('service_status'),'service_feed_count':status.get('service_feed_count'),
                           'ted_status':status.get('ted_status'),'ted_through':status.get('ted_through'),
                           'evergabe_status':status.get('evergabe_status'),'evergabe_through':status.get('evergabe_through'),
                           'rss_entries':len(rows)})
    payloads.update(radar_history.payloads(history))
    # Render and validate everything before replacement. Workflow commits only on total success.
    with tempfile.TemporaryDirectory(dir=root) as staging:
        for i,(name,data) in enumerate(payloads.items()):
            Path(staging,str(i)).write_bytes(data)
        for i,name in enumerate(payloads):
            target=root/name;target.parent.mkdir(parents=True,exist_ok=True)
            os.replace(Path(staging,str(i)),target)

MANUAL_ARCHIVE='data/radar-manual-archive.json'


def drop_manually_archived(rows, state, now, root):
    """Remove notices the user archived manually while their deadline is still unknown.

    A later known deadline (or any other source change that gives one) brings the
    notice back into the active feed; history then reports it as reappeared.
    Returns the number of removed rows.
    """
    path=Path(root)/MANUAL_ARCHIVE
    if not path.exists():
        return 0
    keys={entry['key'] for entry in json.loads(path.read_text(encoding='utf-8'))['entries']}
    at=now if now.tzinfo else now.replace(tzinfo=BERLIN)
    kept=[]
    for row in rows:
        parsed=radar_history.parse_feed(rss_bytes([row],now),state)[0]
        if parsed['key'] in keys and radar_history.sales_state(parsed,at)=='unknown_deadline':
            continue
        kept.append(row)
    removed=len(rows)-len(kept)
    rows[:]=kept
    return removed


def run(root=Path('.'), bootstrap_cache=None):
    root=Path(root);now=dt.datetime.now(BERLIN);through=now.date()-dt.timedelta(days=1)
    cfg=configparser.ConfigParser();cfg.read(root/'config.ini',encoding='utf-8')
    urls=[u.strip() for u in cfg.get('source001','url').strip('"').split(',') if u.strip()]
    state_path=root/'data/radar-state.json'
    state=json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else initial_state()
    if state.get('schema')!=1:raise ValueError('Unsupported state schema')
    ov_candidate=copy.deepcopy(state)
    ov_error=None
    try:
        imports=refresh_ov(ov_candidate,through,'2026-09-01',bootstrap_cache)
    except (IncompleteExportError, URLError, TimeoutError, zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        # On the next run the unchanged watermark causes all missed days to replay.
        imports=[]
        ov_error=f'{type(exc).__name__}: {exc}'
        print(f'WARNUNG: öffentlichevergabe.de unvollständig: {ov_error}; '
              'verwende den letzten verifizierten Stand.',flush=True)
    else:
        state=ov_candidate
    # Keep the last complete service state if any one of the feeds fails.
    service_candidate=copy.deepcopy(state)
    service_error=None
    try:
        refresh_service(service_candidate,urls,now,root/'docs/optirent-ausschreibungen.xml')
    except (URLError, TimeoutError, ET.ParseError, ValueError) as exc:
        service_error=f'{type(exc).__name__}: {exc}'
        print(f'WARNUNG: service.bund.de unvollständig: {service_error}; letzter Stand bleibt erhalten.',flush=True)
        # Record the failed attempt without touching the last valid inventory.
        meta=dict(state.get('service_meta') or {})
        meta.update(attempted_at=now.isoformat(),errors=[service_error],complete=False,queries_ok=0)
        state['service_meta']=meta
    else:
        state=service_candidate
    official_rows=ov_rows(state,now)
    rows,merged=merge_rows(official_rows,state['service'].values(),now)
    service_all=list(state['service'].values())
    service_expired=[r for r in service_all if r['deadline'] and dt.datetime.fromisoformat(r['deadline'])<=now]
    service_counts=dict(unknown_deadlines=sum(not r['deadline'] for r in service_all),expired=len(service_expired),
                        active=len(service_all)-len(service_expired)-sum(not r['deadline'] for r in service_all))
    # Expired service notices leave the active feed. History learns their proven
    # deadline, so earlier open events can be archived without a seen receipt.
    service_history=[]
    for r in service_expired:
        item=dict(r,rating='Prüfen',reason='Treffer aus den service.bund.de-Suchfeeds; Angebotsfrist abgelaufen.',
                  sources=[r['source']],links=[r['url']],guid=canonical_key({'link':r['url']}))
        parsed=radar_history.parse_feed(rss_bytes([item],now),state)[0]
        parsed.update(status='not_in_feed',rss_present=False,source_status='Abgelaufen')
        service_history.append(parsed)
    ted_error=None; ted_count=0
    try:
        ted_count=ted.refresh(state,through,ted.terms_from_urls(urls),ingest,initial_state,
                              preliminary=now.date())
    except (ted.IncompleteTED, URLError, TimeoutError, ET.ParseError, KeyError, ValueError) as exc:
        ted_error=f'{type(exc).__name__}: {exc}'
        print(f'WARNUNG: TED unvollständig: {ted_error}; letzter Stand bleibt erhalten.',flush=True)
    ted_state=(state.get('ted') or {}).get('state',initial_state())
    ted_rows=ov_rows(ted_state,now)
    by_id={(r.get('notice_id','').casefold(),r.get('lot_id','').upper()):r for r in rows if r.get('notice_id')}
    for r in ted_rows:
        key=(r['notice_id'].casefold(),r['lot_id'].upper())
        link=r.get('ted_url')
        if not link: continue
        target=by_id.get(key)
        if target:
            if link not in target['links']:target['links'].append(link)
            if 'TED' not in target['sources']:target['sources'].append('TED')
        elif r['status'] in ACTIVE and r['rating']!='Nicht passend':
            item=dict(r,source='TED',url=link,sources=['TED'],links=[link],guid='ov:'+r['notice_id']+':'+r['lot_id'])
            rows.append(item);by_id[key]=item
    # Capture TED notices even when already expired or excluded from the active feed.
    extras=[]
    for r in ted_rows:
        if r['kind'] not in ('competition','planning','consultation') or not r.get('ted_url'): continue
        item=dict(r,source='TED',url=r['ted_url'],sources=['TED'],links=[r['ted_url']],guid='ov:'+r['notice_id']+':'+r['lot_id'])
        parsed=radar_history.parse_feed(rss_bytes([item],now),ted_state)[0]
        parsed['status']='ted_only'
        parsed['rss_present']=False
        parsed['source_status']=r['status']
        extras.append(parsed)
    ev_error = None
    try:
        state['evergabe'] = evergabe.refresh(ted.terms_from_urls(urls), previous=state.get('evergabe'))
    except (URLError, TimeoutError, ValueError) as exc:
        ev_error = f'{type(exc).__name__}: {exc}'
        print(f'WARNUNG: evergabe-online.de unvollständig: {ev_error}; letzter Stand bleibt erhalten.',flush=True)
    ev_state = state.get('evergabe', {})
    seen_path=root/'data/radar-seen.json'
    if seen_path.exists():
        seen_state=json.loads(seen_path.read_text(encoding='utf-8'))
    else:
        # Existing published notices must not be sent as new during migration.
        previous=feedparser.parse((root/'docs/optirent-ausschreibungen.xml').read_bytes()).entries if (root/'docs/optirent-ausschreibungen.xml').exists() else []
        seen_state={'schema':1,'day':'','seen_guids':[e.get('id','') for e in previous if e.get('id')],'new_guids':[]}
    aliases = state.setdefault('evergabe_aliases', {})
    ev_extras, ev_merged = add_evergabe(rows, official_rows + ted_rows, ev_state, now,
                                       set(seen_state.get('seen_guids', [])), aliases)
    for item in extras:
        if item['rss_guid'] in aliases:
            item['key'] = item['rss_guid'] = aliases[item['rss_guid']]
    present_extras = {r['key'] for r in extras}
    extras.extend(r for r in ev_extras if r['key'] not in present_extras)
    manually_archived=drop_manually_archived(rows,state,now,root)
    today_new=track_new(seen_state,rows,now)
    service_meta=state.get('service_meta') or {}
    service_status='stale' if service_error else ('complete' if service_meta.get('complete') else 'partial')
    ev_rows=list(ev_state.get('rows',{}).values())
    ev_expired=sum(bool(r['deadline']) and dt.datetime.fromisoformat(r['deadline'])<=now for r in ev_rows)
    ev_unknown=sum(not r['deadline'] for r in ev_rows)
    if not ev_error and not ev_state.get('pending_details'):
        state['evergabe_last_complete']=ev_state.get('through')
    if not ev_error:
        state['evergabe_last_success']=ev_state.get('attempted_at')
    status={'updated_at':now.isoformat(),'updated_at_display':now.strftime('%d.%m.%Y %H:%M %Z'),
            'through':state.get('last_day') or 'nicht verfügbar',
            'ov_target_through':through.isoformat(),'ov_status':'stale' if ov_error else 'complete',
            'ov_error':ov_error,
            'service_status':service_status,
            'service_error':service_error or ('; '.join(service_meta.get('errors') or []) or None),
            'service_feed_count':service_meta.get('queries_ok',0) if not service_error else 0,
            'service_source':'JSON-Export /export/tender.json (25 Suchbegriffe)',
            'service_last_attempt':service_meta.get('attempted_at'),
            'service_last_success':service_meta.get('last_success'),
            'service_last_complete':service_meta.get('last_complete'),
            'service_queries':service_meta.get('queries',25),
            'service_queries_ok':service_meta.get('queries_ok',0) if not service_error else 0,
            'service_notices_found':len(service_all),
            'service_detail_pages':'nicht abgerufen: robots.txt von service.bund.de schließt /ausschreibungen für automatische Abrufe aus; Felder stammen aus dem JSON-Export',
            'service_detail_pages_read':0,
            'service_detail_pages_failed':0,
            'service_unknown_deadlines':service_counts['unknown_deadlines'],
            'service_expired':service_counts['expired'],
            'service_active':service_counts['active'],
            'service_duplicates_merged':merged,
            'service_errors':[service_error] if service_error else (service_meta.get('errors') or []),
            'ted_status':'stale' if ted_error else 'complete',
            'ted_error':ted_error,'ted_through':(state.get('ted') or {}).get('last_day'),
            # The running day is read in addition and marked preliminary; it never
            # counts as complete coverage (öffentlichevergabe.de only exports past days).
            'ted_preliminary_day':((state.get('ted') or {}).get('preliminary') or {}).get('day'),
            'ted_preliminary_notices':((state.get('ted') or {}).get('preliminary') or {}).get('notices'),
            'ted_preliminary_error':((state.get('ted') or {}).get('preliminary') or {}).get('error'),
            'ov_preliminary':'nicht verfügbar: öffentlichevergabe.de exportiert nur abgeschlossene Tage',
            'report_data_current':(not ov_error and not ted_error and state.get('last_day')==through.isoformat()
                                   and (state.get('ted') or {}).get('last_day')==through.isoformat()),
            'report_expected_through':through.isoformat(),
            'ted_imported':ted_count,
            'evergabe_status':'stale' if ev_error else ('partial' if ev_state.get('pending_details') else 'complete'),
            'evergabe_error':ev_error or ('Einzelne Bekanntmachungen konnten nicht gelesen werden; erneute Prüfung ausstehend' if ev_state.get('pending_details') else None),
            'evergabe_through':ev_state.get('through'),'evergabe_notices':ev_state.get('notices'),
            'evergabe_attempted_at':ev_state.get('attempted_at'),
            'evergabe_pending_details':{key:value['error'] for key,value in ev_state.get('pending_details', {}).items()},
            'evergabe_query_counts':ev_state.get('query_counts'),'evergabe_duplicates_merged':ev_merged,
            'evergabe_last_attempt':now.isoformat() if ev_error else ev_state.get('attempted_at'),
            'evergabe_last_success':state.get('evergabe_last_success'),
            'evergabe_last_complete':state.get('evergabe_last_complete') or ev_state.get('through'),
            'evergabe_queries_ok':len(ev_state.get('query_counts') or {}) if not ev_error else 0,
            'evergabe_details_read':ev_state.get('details_read'),
            'evergabe_details_failed':len(ev_state.get('pending_details', {})),
            'evergabe_unknown_deadlines':ev_unknown,'evergabe_expired':ev_expired,
            'evergabe_active':len(ev_rows)-ev_expired-ev_unknown,
            'evergabe_errors':([ev_error] if ev_error else [])+[f'{key}: {value["error"]}' for key,value in ev_state.get('pending_details', {}).items()],
            'bootstrap_since':'2026-09-01','items':len(rows),
            'new_items':sum(r['guid'] in today_new for r in rows),
            'new_passend':sum(r['guid'] in today_new and r['rating']=='Passend' for r in rows),
            'new_pruefen':sum(r['guid'] in today_new and r['rating']=='Prüfen' for r in rows),
            'passend':sum(r['rating']=='Passend' for r in rows),
            'pruefen':sum(r['rating']=='Prüfen' for r in rows),
            'manually_archived_unknown_deadline':manually_archived,
            'cross_source_duplicates_merged':merged+ev_merged,'sources':['service.bund.de','öffentlichevergabe.de','TED',evergabe.SOURCE],
            'imports':imports,
            'limitations':['Not a complete pre-September-2026 active inventory',
                           'Uncertain cross-source duplicates remain separate',
                           'Not all withdrawal notices carry explicit lot outcomes',
                           'evergabe-online.de coverage is a public search snapshot, not an export by publication day']
                           +(['öffentlichevergabe.de import is stale; verified watermark was preserved'] if ov_error else [])
                           +(['service.bund.de import is stale; prior service state was preserved'] if service_error else [])
                           +(['service.bund.de: some searches failed; their previously known notices were kept'] if service_status=='partial' else [])
                           +(['service.bund.de JSON export has no bidDeadline for some notices; these are listed for manual review'] if service_counts['unknown_deadlines'] else [])
                           +(['TED import is stale; verified watermark was preserved'] if ted_error else [])}
    publish(state,rows,status,root,seen_state,extras,service_history)
    print(json.dumps(status,ensure_ascii=False,indent=2))

if __name__=='__main__':
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--bootstrap-cache')
    options.add_argument('--render-page', action='store_true', help='Build the site from the existing radar status')
    args = parser.parse_args()
    if args.render_page:
        status = json.loads(Path('docs/radar-status.json').read_text(encoding='utf-8'))
        Path('docs/index.html').write_bytes(page_html(status))
    else:
        run(bootstrap_cache=args.bootstrap_cache)
