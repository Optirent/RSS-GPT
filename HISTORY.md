# Persistente OPTIRENT-Historie

## Datenvertrag

`docs/optirent-ausschreibungen-historie.json` (Schema 1) bewahrt jede erfasste
Bekanntmachung/Los-Kombination, Quellen, RSS-Aliasse, erstmalige/letzte Sichtung,
Feldänderungen mit Vorher-/Nachherstand sowie ereignisgenaue Meldebestätigungen.
Explizite amtliche IDs haben Vorrang. service.bund.de subreport/subreport15 und
Tracking-Parameter werden normalisiert. Eine spätere amtliche Anreicherung einer
bekannten RSS-Kennung eröffnet keinen zweiten Datensatz. Unterschiedliche Lose
werden nicht zusammengeführt. Freitext-Lose werden nicht erfunden.

`docs/optirent-ausschreibungen-neu.json` enthält:

- `daily_events`: alle Ereignisse des letzten Erfassungstags (Europe/Berlin),
  auch bei mehreren Läufen an diesem Tag. Am nächsten Tag beginnt nur diese Liste neu.
- `pending_events`: sämtliche meldepflichtigen Ereignisse ohne Gesehen- oder
  Zustellbestätigung, unabhängig von Alter, Einstufung und aktuellem
  Feed-Vorkommen. Wenn entweder `seen_at` oder `reported_at` vorliegt,
  entfällt das Ereignis aus der offenen Liste. Seit 15.12.2026 entfallen auch
  Ereignisse zu Ausschreibungen mit **nachweislich abgelaufener** Frist; sie
  werden technisch archiviert (siehe „Fristen und technische Archivierung“).
  Jedes Ereignis enthält `sales_state` (`active` oder `unknown_deadline`) und
  `current` (letzter, ggf. korrigierter Datenstand des Datensatzes).
- Zähler für RSS-Neueinträge, normalisierte neue Datensätze, identifizierte
  Verfahrenskennungen und explizite Los-IDs. Unbekannte Verfahrenskennungen werden
  separat ausgewiesen; LOT-0000 belegt keine Anzahl fachlicher Lose.
- Erfassungsstand, Quellenstatus und Migration. Vollständige Beschreibung und
  Vorherstand stehen in der Historie; die Tagesdatei ist bewusst kompakter.

`new`, `changed`, `correction`, `reappeared` und `left_feed` sind verschiedene
Ereignisarten. Eine unverändert wieder auftauchende ID ist kein Neuzugang und löst
keine erneute Meldung aus. Änderungen derselben ID – auch A → B → A – erhalten
eigene Ereignisse. Ein Wechsel der Vergabenummer unter derselben ID bleibt damit
sichtbar und muss fachlich als mögliches neues Verfahren geprüft werden.
Explizite Berichtigungsverweise werden als `corrects` erhalten; neue korrigierende
Bekanntmachungs-IDs zählen nicht als neue Verfahren. Ein Verschwinden aus dem Feed
ist **keine bestätigte Aufhebung**. Ein noch ungemeldeter ursprünglicher Treffer
bleibt auch dann in der Warteschlange.

## Erfasst versus gemeldet

Feed-Erstellung bestätigt niemals einen Versand. Erst ein Beleg mit exakten
Ereignis-IDs, Berichtskennung, Zeitpunkt mit Zeitzone und Zustellnachweis setzt
`reported_at`. Keine Quittierung aller Einträge bis zu einem Datum, keine
Quittierung anhand von Alter, Frist oder bloßer Existenz in `radar-seen.json`.

Nach einem nachweislich zugestellten Bericht kann eine neue Datei unter
`data/radar-receipts/<eindeutige-berichtskennung>.json` committed werden:

```json
{
  "event_ids": ["exakte ID aus pending_events"],
  "report_id": "eindeutige-berichtskennung",
  "evidence": "Link/ID der tatsächlich zugestellten Nachricht",
  "reported_at": "2026-11-26T08:20:00+01:00"
}
```

Der bestehende Workflow verarbeitet diese Dateien vor der Veröffentlichung.
Identische Quittungen sind wiederholbar, unbekannte IDs und widersprüchliche
Quittungen brechen ab. Neuere Änderungen derselben Bekanntmachung bleiben offen.
Alternativ: `python radar_history.py ack --receipt receipt.json`; Historie und
Tagesdatei müssen anschließend **gemeinsam** committed werden. Entwürfe und
fehlgeschlagene Zustellungen sind keine Belege. Der aufrufende Berichtsprozess
muss den Nachweis prüfen; das Python-Programm kann Chat-Zustellung nicht selbst
bestätigen. Bei fehlenden Schreibrechten bleiben Ereignisse offen. Der nächste
Bericht gleicht sie gegen tatsächlich vorhandene frühere Berichte ab.

## Gesehen-Bestätigung

Unter „Offene Meldungen“ kann man ein einzelnes Ereignis oder die gesamte offene
Liste bestätigen. Der Radar gleicht die Auswahl beim Klick mit der Tagesdatei an
einem festen Commit des Hauptzweigs ab. Hat sich die Sammelauswahl inzwischen
geändert, aktualisiert der Radar die Liste und bittet um erneute Auswahl.
Die Sammelbestätigung umfasst auch Einträge, die Suche oder Filter ausblenden.

Ein freigegebener Browser kann eine einzelne Meldung direkt speichern. Bei der
Sammelbestätigung zeigt der Dialog die Anzahl an und wartet auf die Bestätigung.
Der Schreibdienst prüft die signierte Anfrage und die exakten IDs gegen den
festen Hauptzweig-Stand. Bei sehr großen Sammelauswahlen bindet ein
SHA-256-Prüfwert dieselbe exakte ID-Liste. Erst nach bestätigtem GitHub-Commit
entfernt die Webansicht die bestätigten Meldungen aus der offenen Liste.

Der Schreibdienst speichert die Auswahl mit eindeutiger Anfragen-ID,
serverseitigem UTC-Zeitpunkt, Gerätekennung und Snapshot-Commit in
`seen_receipts`. `seen_at` und `seen_id` verweisen am Ereignis auf die erste
Gesehen-Bestätigung. Wiederholungen und überlappende Auswahlen erhalten die erste
Bestätigung. `reported_at` und `receipt_id` werden weiterhin ausschließlich über
separat belegte Chat-Zustellungen gesetzt.

Historie und Tagesdatei werden gemeinsam gespeichert. Ein später erfasstes Ereignis hat
eine eigene ID und bleibt offen. Aktiver RSS-Bestand und Archiv bleiben verfügbar.
Die tägliche Berichtsautomation verwendet `pending_events` aus demselben zentralen
Datenstand und braucht Gesehen-Bestätigungen daher nicht selbst zu quittieren.

Die einmalige Browserfreigabe verwendet einen lokal erzeugten privaten Schlüssel
und den zugehörigen öffentlichen Geräteschlüssel in `RADAR_DEVICES` des
Schreibdiensts. Für einen neuen Browser kann die Radar-Verwaltung den öffentlichen
Schlüssel unter „Diesen Browser freigeben“ übernehmen und den Dienst danach erneut
veröffentlichen. Durch Entfernen des Eintrags und eine neue Veröffentlichung
lässt sich eine Freigabe widerrufen. Die private GitHub-App ist auf
`Optirent/RSS-GPT` beschränkt. Ihr Schlüssel liegt als Secret im Schreibdienst.
Der bisherige manuelle GitHub-Workflow steht für die Administration weiterhin
zur Verfügung.

## Fristen und technische Archivierung (15.12.2026)

| Zustand | Verhalten |
|---|---|
| Frist in der Zukunft | aktiver Feed, Ansicht „Alle aktiven Ausschreibungen“ |
| Frist nachweislich überschritten | verlässt den aktiven Feed (`left_feed`, ohne Meldepflicht); offene Ereignisse werden archiviert; Datensatz bleibt in der Historie |
| Frist unbekannt | bleibt aktiv, Ansicht „Frist unbekannt – prüfen“, Ereignisse bleiben offen (`sales_state: unknown_deadline`) |
| Frist verlängert, wieder in der Zukunft | neues meldepflichtiges Ereignis (`changed` bzw. `reappeared` mit `deadline` in `changed_fields`) |
| Nur nicht mehr im Feed | keine Aufhebung; `left_feed` ohne Meldepflicht |

Eine unbekannte Frist gilt nie als abgelaufen; das Alter einer Bekanntmachung ist
kein Archivierungsgrund. Eine Frist ohne Uhrzeit endet mit dem Berliner
Kalendertag; es wird keine Uhrzeit angezeigt oder erfunden.

**Technische Archivierung** (`radar_history.archive_expired`): Ein offenes
Ereignis, dessen Datensatz eine belegte, überschrittene Frist hat, erhält
`archived = {at, snapshot_id, reason: "deadline_expired", deadline}` und
`report_required: false`. `seen_at`, `seen_id`, `reported_at` und `receipt_id`
bleiben unverändert leer: Archivierung ist **keine** Gesehen- und keine
Zustellbestätigung. Ereignis-IDs bleiben erhalten. Der externe Gesehen-Dienst
zählt offene Ereignisse über `report_required`, `seen_at` und `reported_at`;
archivierte Ereignisse sind dadurch auch dort nicht mehr offen.

**Technische Korrekturen** erzeugen kein Meldeereignis: Wird ein fehlender oder
fehlerhafter Wert (leer, Platzhalter „Keine Frist angegeben – prüfen“ oder
versehentlich übernommene Feldbeschriftung wie „Erfüllungsort:“) durch einen
belegten Quellwert ersetzt, wird das unter `records[...].corrections` mit
Vorher-/Nachherwert protokolliert. Das gilt für Vergabestelle, Ort, Frist,
Verfahrenskennung, Veröffentlichung, Quellenstatus, Bekanntmachungs-ID und CPV.
Änderungen nur an der abgeleiteten Beschreibung oder an Verlinkung und RSS-Kennung
(`description`, `sources`, `original_source`, `rss_guid`, etwa bei Zusammenführung
eines service.bund.de-Treffers mit einer amtlichen Bekanntmachung) lösen ebenfalls
kein Ereignis aus; der Datensatz wird still aktualisiert.
Datensätze, die in keiner Quelle mehr vorkommen, behalten ihren letzten Stand;
enthält dieser nur eine übernommene Beschriftung (z. B. „Erfüllungsort:“), wird
der Wert auf „unbekannt“ gesetzt und ebenfalls unter `corrections` protokolliert.
Jede Änderung eines bereits belegten fachlichen Werts (Titel, Frist, Vergabestelle,
Los, Version, Berichtigungsverweis …) bleibt ein meldepflichtiges Ereignis.

### Manuelle Archivierung „Frist unbekannt“ (15.12.2026)

Auf ausdrückliche Anweisung wurden am 15.12.2026 alle offenen Ereignisse zu
Ausschreibungen ohne bekannte Frist als gesehen bestätigt (Gesehen-Quittung
`chat:2026-12-15-frist-unbekannt` mit den exakten Ereignis-IDs) und die
betroffenen aktiven Ausschreibungen in `data/radar-manual-archive.json`
eingetragen (`radar_manual.py`). Der Radar nimmt diese Einträge aus dem aktiven
Feed, solange keine Frist bekannt ist; sie stehen weiter im Archiv. Liefert eine
Quelle später eine Frist, erscheinen sie wieder unter „Alle aktiven
Ausschreibungen“. Neu erfasste Ausschreibungen ohne Frist erscheinen weiterhin
unter „Frist unbekannt – prüfen“.

### Hinweise für die ChatGPT-Berichtsautomation

- Meldewarteschlange bleibt `pending_events` in `docs/optirent-ausschreibungen-neu.json`.
  Sie enthält keine nachweislich abgelaufenen Ausschreibungen mehr.
- Für Inhalte (Vergabestelle, Ort, Frist) `current` verwenden, nicht `after`:
  `after` ist der Stand bei Ereigniserfassung und kann fehlerhafte Altwerte enthalten.
- `sales_state: "active"` = laufende Frist; `sales_state: "unknown_deadline"` =
  separat als „Frist unbekannt – prüfen“ berichten, nicht als abgelaufen.
- Zähler `counts.pending_active`, `counts.pending_unknown_deadline` und
  `counts.archived_events` beschreiben den Stand des letzten Radarlaufs. Nach
  einer Gesehen-Bestätigung über die Webseite gilt die Länge von
  `pending_events`.
- Zustellquittungen weiterhin nur für exakte IDs aus `pending_events`.
- Vor dem Bericht `radar-status.json` prüfen: `report_data_current: true` heißt,
  öffentlichevergabe.de und TED sind vollständig bis `report_expected_through`
  (Vortag). Bei `false` im Bericht auf den älteren Datenstand hinweisen.

## Zeitsteuerung und laufender Tag (17.12.2026)

GitHub hat den täglichen Lauf (geplant 06:17 Uhr) im Dezember 2026 um bis zu
20 Stunden verspätet oder gar nicht gestartet. Der Workflow hat deshalb fünf
Startzeiten (UTC 01:23, 03:43, 04:53, 09:23, 14:23); Läufe sind wiederholbar.
öffentlichevergabe.de und TED gelten weiterhin als vollständig bis zum Vortag.
TED wird zusätzlich für den laufenden Tag gelesen (`ted_preliminary_day`,
`ted_preliminary_notices`); dieser Tag zählt nicht als vollständig und wird an
den Folgetagen erneut vollständig abgeglichen. öffentlichevergabe.de lässt den
laufenden Tag nicht zu („pubDay … must lie in the past“).

## service.bund.de: Ursache und Korrektur (15.12.2026)

Seit Umstellung auf das neue Portal (14.12.2026) enthält der RSS-Export
`/export/tender.rss` keine strukturierten Angaben mehr: Die Beschreibung ist
leer oder enthält nur Freitext. Der bisherige Import las Vergabestelle, Ort und
Frist aus diesem Text. Dabei übersprang der Feldparser bei leerem Wert den
Zeilenumbruch und übernahm die nächste Beschriftung („Erfüllungsort:“) als
Vergabestelle. Ohne lesbare Frist galten alle Treffer als „Status prüfen“ und
damit als aktiv, auch seit Wochen abgelaufene Bekanntmachungen (der Export
enthält auch abgelaufene Einträge).

Der Import liest jetzt den JSON-Export derselben 25 Suchen
(`/export/tender.json?q=…`). Er enthält `bidDeadline` (mit Uhrzeit),
`contractingAuthority`, `place`, `cpv`, `externalId` (ID der Vergabeplattform)
und den vollständigen Detaillink. Detailseiten werden nicht abgerufen:
`robots.txt` schließt `/ausschreibungen` für automatische Abrufe aus. Zwischen
den Abfragen werden die geforderten 30 s eingehalten. Detaillinks werden immer
vollständig mit `cHash` verwendet; ohne `cHash` liefert das Portal eine andere
Ausschreibung aus. Eine fehlgeschlagene Suche behält ihren letzten bekannten
Bestand und setzt den Status `partial`; nur ein vollständiger Abruf aktualisiert
`service_last_complete`. Schlägt jede Suche fehl, bleibt der letzte Bestand erhalten.

Rückwirkende Bereinigung: `python radar_repair.py --out <Verzeichnis>` simuliert
den nächsten Lauf auf einer Kopie der Historie (Dry-Run, ohne Schreiben) und
listet je Datensatz Grund, Vorher-/Nachherwerte und archivierte Ereignisse. Der
Workflow „OPTIRENT Bereinigung Dry-Run“ führt das auf Entwicklungszweigen gegen
den aktuellen Datenstand von `main` aus und legt Bericht und Rohdaten unter
`data/repair-reports/` ab. Die produktive Bereinigung ist der nächste reguläre
Radarlauf mit demselben Code.

## evergabe-online.de: Fehlerbehandlung

Am 13.12.2026 brach ein einzelner unlesbarer Bekanntmachungstext (ID 912851,
`Unrecognized HTML notice`) den gesamten Quellenimport ab, weil damals jeder
Detailfehler den Abruf beendete. Seit Commit `b132a235` (14.12.2026) werden
unlesbare Einzelbekanntmachungen in `pending_details` mit Fehlerursache
vorgemerkt, beim nächsten Lauf erneut versucht, ihre bekannten Daten beibehalten
und der Status auf `partial` gesetzt. Seit 15.12.2026 gilt das auch für
HTTP-Fehler einzelner Detailseiten (bisher nur 404/410). Systemische Fehler
(Suchschnittstelle, Zeitbudget, robots.txt, keine einzige lesbare Detailseite)
bewahren weiterhin den letzten gültigen Bestand. `radar-status.json` weist
`evergabe_last_attempt`, `evergabe_last_success`, `evergabe_last_complete`,
`evergabe_details_read`, `evergabe_details_failed` und `evergabe_errors` aus.

## Migration am 25.11.2026

Basis: `45117bd9f935ae935ad7532fd75fedc1086b3aee`.
Ende: `bae77e1bce5bf075306f3b1c66e842c8eaf30afb`.
Alle 20 auf dem Hauptzweig gespeicherten Feed-Stände einschließlich der Basis
wurden chronologisch gelesen, mit Commit, XML-Blob und SHA-256 protokolliert.
Mehrere Stände vom 12.11. sind enthalten; Tage ohne Feed-Commit werden nicht als
erfolgreiche Abrufe erfunden. Die Vollständigkeit gilt für die Git-Historie,
nicht für sämtliche jemals extern veröffentlichten Ausschreibungen.

Ergebnis: 182 normalisierte Datensätze, 256 Ereignisse (182 neu, 16 geändert,
58 aus dem Feed verschwunden). 14 Quellenanreicherungen bleiben beim bekannten
Datensatz. Die bestehende Automation legt genau die 82 Basiseinträge ausdrücklich
als bereits gemeldet fest; Anzahl und XML-Blob wurden vor Übernahme geprüft.
Zwei weitere Neumeldungen sind anhand der tatsächlich vorliegenden Berichte vom
24.11. (Kleincotta, 7104082) und 25.11. (Kirchentag, 26074342/LOT-0000) bestätigt.
Weitere historische Meldungen sind nicht vollständig belegbar: 114 Ereignisse
bleiben zur Nachprüfung offen. Sie sind nicht automatisch 114 neue Verfahren.

## Verifikation und Betrieb

- 51 Tests einschließlich Tageswechsel, Ausfall, Wiederauftauchen, wechselnder
  Vergabenummer, zwei Losen, Berichtigung, A/B/A-Versionen, Quittungsfehlern,
  idempotentem Wiederholen und Abbruch vor Dateiersetzung.
- Zweimalige vollständige Migration liefert identische Ergebnisse.
- Der aktuelle RSS-Feed lässt sich aus dem gespeicherten Quellzustand bytegenau
  reproduzieren; isolierter Veröffentlichungslauf erzeugt keine Scheinänderungen.
- `config.ini`, die 25 Suchbegriffe, RSS-Adresse und RSS-Erzeugung bleiben erhalten.
- Historie, Tagesdatei, Feed und Abrufstatus werden zusammen committed. Bei einem
  zwischenzeitlich veränderten Remote-Stand wird der Push abgewiesen: kein Rebase
  alter generierter Zustände über neue Meldebestätigungen. Workflow erneut starten.
- Fehlende/beschädigte Historie führt zum Abbruch statt zu einem leeren Neustart.

Rekonstruktion in einer vollständigen frischen Kopie ohne vorhandene Historie:
`python radar_history.py migrate --base 45117bd9f935ae935ad7532fd75fedc1086b3aee`.
Das Werkzeug überschreibt keine bestehende Historie. Für einen isolierten Audit
kann `migrate(Path('.'), head='<Commit>')` ohne Schreiben aufgerufen werden.
Die zwei zusätzlich belegten Tagesberichte sind in den gelieferten Quittungen
der Historie dokumentiert; ein nackter Neuaufbau bestätigt nur die feste Basis.

## Grenzen und offene Punkte

- Ältere Tagesberichte nach der Basis liegen nicht lückenlos vor. Kein pauschales
  „bereits gemeldet“; historische offene Ereignisse separat nachprüfen.
- Verfahrensnummern und Fristen fehlen teils in den strukturierten Quellen.
  Unbekannte Angaben bleiben leer; fachliche Lose im Beschreibungstext benötigen
  Quellenprüfung. Quellstatus und Feed-Präsenz sind unterschiedliche Aussagen.
- Die Historie erfasst den bestehenden aggregierten RSS-Bestand. Bereits vorher
  durch den Sammler ausgeschlossene Quellenmeldungen lassen sich nicht aus dem
  Feed rekonstruieren; dessen bestehende Filter wurden nicht verändert.
- Ohne expliziten Berichtigungsverweis ist eine neue ID nicht sicher einem alten
  Verfahren zuzuordnen. Keine spekulative Zusammenführung nach Titel allein.
- Die vollständige Historie wächst; reguläre Berichte lesen die kompakte
  Tagesdatei. Bei langfristigem Größenwachstum kann die Historie später mit
  unveränderten Ereignis-IDs archiviert/aufgeteilt werden.

## Abgeschlossene Inbetriebnahme

Implementierung: `d966d035062cb1a528641452b13b286c982c3856` auf `main`.
Der vollständige GitHub-Lauf [45569499401](https://github.com/Optirent/RSS-GPT/actions/runs/45569499401)
hat am 25.11.2026 alle 51 Tests, Quellenabruf, Datenspeicherung und die explizite
GitHub-Pages-Verifikation erfolgreich abgeschlossen. Datencommit:
`322a8514a05f9c0dfd3d7eec417c8188030a73ca`; Quellen vollständig bis 24.11.,
124 RSS-Einträge. Alle 114 offenen Migrationsereignisse sind unverändert erhalten.
Ein neu erfasster expliziter Berichtigungsverweis für Mainz ergänzt den Bestand
auf 115 offene Ereignisse. Das ist kein zusätzlicher neuer RSS-Treffer.

Die bestehende ChatGPT-Automation `6ae8879c8a748191acf204ba2ef41b12` wurde erst
nach diesem erfolgreichen Lauf umgestellt. Der gespeicherte Prompt wurde erneut
geöffnet und inhaltlich vollständig verglichen; täglich 08:00 Uhr und aktiver
Status bleiben erhalten. Sie liest die kompakte Tagesdatei an einem fixierten
Commit und verarbeitet offene Ereignisse sowie belegte frühere Zustellungen.
Der erste reguläre Bericht nach der Umstellung und dessen spätere Quittierung
sind zukünftige Betriebsschritte, keine bereits getestete Chat-Zustellung.

Beobachtete Abrufgrenze: GitHub `fetch_file` lieferte für die vollständige rund
1,5-MB-Historie eine leere Inhaltsantwort. Die kompakte Tagesdatei wurde vollständig
über denselben Connector gelesen; die Historie wurde zusätzlich per Git geprüft.
Der Automationsprompt berücksichtigt leere/abgeschnittene Antworten ausdrücklich.
