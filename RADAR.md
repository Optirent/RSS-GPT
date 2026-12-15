# OPTIRENT Ausschreibungsradar

## Neue service.bund.de-Suchfeeds

Die [25 Suchfeeds](SERVICE-FEEDS.md) werden aus den unveränderten Suchbegriffen
und dem RSS-Link des neuen Portals ohne zusätzliche Verfahrensartfilter erzeugt;
auch die Auswahl sämtlicher angebotener Verfahrensarten filterte im Test einzelne
Treffer heraus. Die bisherige OPTIRENT-RSS-Adresse
bleibt bestehen. Die neue `tenderUid` identifiziert einen Eintrag; der technische
`cHash` ist kein Bestandteil seiner Identität. Ohne erkennbare Angebotsfrist werden
Treffer als „Status prüfen“ beibehalten, nicht als sicher offen bewertet.
Der Feed stellt teilweise keine Beschreibung, Frist oder prüfbare Gesamtzahl bereit.
Deshalb bedeutet der erfolgreiche Abruf der 25 Feeds keine nachgewiesene vollständige
Quellenabdeckung; der Quellenstatus bleibt `partial`, die Gesundheitsprüfung meldet
das als GitHub-Warnung. Nur wenn alle 25 Feeds ohne Abruffehler gelesen wurden,
zählt diese inhaltliche Einschränkung nicht als technischer Workflow-Fehler.
Bei einem Fehler in einem Feed bleibt der vorherige
service.bund-Bestand unverändert. Unklare Dubletten mit älteren Links bleiben separat.

## e-Vergabe des Bundes

Der tägliche Lauf liest die öffentliche [e-Vergabe-Ausschreibungssuche](https://www.evergabe-online.de/search.html)
mit den 25 konfigurierten Begriffen, dem Suchwort `Container` und separat mit dem
amtlichen [CPV-Filter 44211100-3](https://www.evergabe-online.de/search.html?cpv=44211100-3&publishDateRange=ALL).
Die Startseiten verwenden die vom Portal angebotenen teilbaren Suchlinks. Weitere
Trefferseiten laufen über die öffentliche Seitennavigation, Detailinformationen
über die verlinkte HTML-Bekanntmachung. Die Abfragen erfolgen seriell mit Pause
und unter Beachtung der [robots.txt](https://www.evergabe-online.de/robots.txt).
Bei einem HTTP-Fehler, fehlenden Seiten oder unerwarteten Feldern bleibt der
letzte vollständige Abruf gespeichert. Der Status weist Abrufzeit, Fehler,
Trefferzahl je Suche und zusammengeführte Dubletten aus.

Einzelne unlesbare Detailbekanntmachungen sowie konkret nicht vorhandene
Detailseiten (HTTP 404/410) werden unter ihrer Portal-ID einschließlich
Fehler und Suchtrefferdaten zur Wiederholung gespeichert. Ihre zuletzt
bekannten Lose bleiben erhalten; andere lesbare Treffer werden übernommen.
Der Status lautet `partial`, solange Einzelfehler offen sind; der Zeitpunkt
des letzten vollständig geprüften Bestands bleibt unverändert. Auch wenn ein
offener Eintrag nicht mehr in der Suche erscheint, wird sein Detail erneut
geprüft. Fehler der Suche, globale Zugriffsfehler, Zeitüberschreitungen und
mehrdeutige Identitäten stoppen weiterhin den gesamten Quellenimport.

`evergabe_through` ist der Zeitpunkt der letzten vollständigen Suche im Portal,
dessen sichtbarer Bestand vorwiegend laufende Verfahren und Vorinformationen
enthält. Zugriff auf Vergabeunterlagen, geschützte Bereiche und systematischer
Rückimport älterer Tage sind damit nicht abgedeckt. Das [offizielle RSS-Angebot](https://www.evergabe-online.info/e-Vergabe/DE/5%20Service/RSSFeed/rssfeed_node.html)
betrifft Nachrichten des Informationsservers. Die [Nutzungsbedingungen](https://www.evergabe-online.info/e-Vergabe/DE/MenueTop/Nutzungsbedingungen/node_Nutzungsbedingungen.html)
beschreiben XVergabe als Schnittstelle für die Kommunikation im Vergabeverfahren.

Für eForms werden Bekanntmachungskennung und Loskennung verwendet. Bei nationalen
Formularen dient der öffentliche Original-Link mit amtlicher Portal-ID als Schlüssel.
Der Radar berücksichtigt ausdrücklich bezeichnete Angebots- und Teilnahmefristen
sowie erkennbare Berichtigungsreferenzen. Ein Fortfall aus der Suche wird als
Fortfall aus dem Feed erfasst. Er ist kein Nachweis eines Zuschlags oder einer Aufhebung.

## TED als zusätzliche Quelle

Die TED Search API wird für jeden Veröffentlichungstag ab 06.11.2026 und
anschließend mit zwei Tagen Überlappung abgefragt. Die Suche kombiniert den
Ausführungsort Deutschland, CPV 442111 einschließlich Untercodes und die 25
bestehenden service.bund.de-Suchbegriffe. Trefferseiten werden vollständig
eingelesen und zu jeder Bekanntmachung das Original-XML geprüft. Der TED-Stand
wird nur fortgeschrieben, wenn alle Seiten und XML-Dokumente erfolgreich
verarbeitet wurden; bei Fehlern bleibt der letzte Stand erhalten und
`radar-status.json` weist `ted_status`, `ted_error` und `ted_through` aus.
Fehlende Tage werden nachgeholt. Bei temporärer Begrenzung (HTTP 429) und
Serverfehlern wiederholt der Abruf mit Wartezeit.

Identische amtliche Bekanntmachungs-/Los-IDs werden mit vorhandenen Treffern
zusammengeführt. Änderungen und explizite Berichtigungsreferenzen werden
weiterhin als Ereignisse erfasst. Auch abgelaufene oder aus dem aktiven Feed
ausgeschlossene TED-Treffer bleiben in der Historie als offene Meldungen
erhalten. Mehrere unbestätigte Ereignisse bleiben bis zur belegten Quittung
offen. Der aktive RSS-Feed bleibt unter derselben Adresse verfügbar.

Die TED-Abdeckung beginnt am 06.11.2026; ältere offene Veröffentlichungen sowie
Bekanntmachungen ohne Ausführungsort Deutschland oder ohne passenden Suchbegriff
oder CPV-Code sind nicht vollständig erfasst. Die Freitextsuche von TED kann
anders als die Wortsuche von service.bund.de indizieren; sie ist keine Garantie
für vollständige Marktabdeckung. Zuschläge und Änderungen werden nach derselben
Quellensuche gefunden, weshalb ausdrücklich eine Berichtigung ohne übereinstimmende
Suchmerkmale entgehen kann.

Seit 25.11.2026 ergänzen eine persistente Bekanntmachungs-/Los-Historie und eine
Tagesdatei mit dauerhaft offenen Meldungen den RSS-Feed. Datenvertrag, Migration,
Meldebestätigungen und Grenzen stehen in [HISTORY.md](HISTORY.md).

Der tägliche Workflow führt `radar.py` aus. Er kombiniert die bestehenden
service.bund.de-Suchfeeds aus `config.ini` mit der amtlichen Open-Data-Schnittstelle
von öffentlichevergabe.de. Die bisherige RSS-Adresse bleibt erhalten:

https://optirent.github.io/RSS-GPT/optirent-ausschreibungen.xml

Auf der [Radar-Startseite](https://optirent.github.io/RSS-GPT/) stehen fünf Ansichten
mit Suche und den Einstufungsfiltern „Passend“ und „Prüfen“ zur Verfügung.

| Ansicht | Datenbasis |
|---|---|
| Neue Ausschreibungen | Nur Neuaufnahmen (`kind: new`) des letzten erfassten Berliner Kalendertags aus `daily_events`. |
| Alle aktiven Ausschreibungen | Veröffentlichter RSS-Bestand, einschließlich Einträgen mit Status „Prüfen“. |
| Offene Meldungen | Vollständige Liste `pending_events`, einschließlich abgelaufener, verschwundener und TED-only-Einträge. |
| Änderungen und Berichtigungen | Historische Ereignisse `changed` und `correction` mit verfügbaren Vorher-/Nachherwerten. |
| Archiv (Historie) | Alle erfassten Bekanntmachungs-/Losdatensätze mit ihrem Verlauf, einschließlich später verschwundener Einträge. |

Ein Datensatz kann mehrere Ereignisse haben. Die Verfahrenskennung kann fehlen,
und LOT-0000 kann das Gesamtverfahren bezeichnen. Nach einmaliger Browserfreigabe
speichert „Als gesehen markieren“ direkt. Die Sammelaktion bittet um Bestätigung.
Die Schritte und die Speicherung sind in [HISTORY.md](HISTORY.md) dokumentiert.
Die Quellenstatuszeile weist unvollständige Abrufe aus. Die Daten werden je
Ansicht geladen. Bei einem Fehler zeigt die Ansicht die betroffene Datei
und bietet erneutes Laden an. Die Ansichten benötigen JavaScript. Die
vorhandenen JSON- und RSS-Dateien bleiben direkt abrufbar.
`docs/radar-status.json` enthält zusätzlich die Anzahl zusammengeführter Dubletten
und Details zu Abruffehlern.

## Aktualisierung

- Täglich 05:17 UTC (06:17 MEZ / 07:17 MESZ). GitHub kann geplante Läufe verzögert starten.
- öffentlichevergabe.de liefert abgeschlossene Veröffentlichungstage, daher bis
  zum Vortag. service.bund.de wird zusätzlich direkt abgefragt.
- Erstimport ab 01.09.2026. Ältere noch offene Verfahren können fehlen.
- Danach werden fehlende Tage seit dem letzten erfolgreichen Abruf nachgeholt;
  drei Tage werden überlappend erneut geprüft.
- `data/radar-state.json` hält Bekanntmachungen, Berichtigungsverweise,
  lotbezogene Ergebnisse, service.bund-Einträge und den letzten Abrufstand.
- Stimmen Tagesübersicht und XML-Details nicht überein, wird automatisch der
  vollständige Monat abgerufen und erneut auf Vollständigkeit geprüft. Schlägt auch
  diese Prüfung fehl, bleiben Feed und Abrufstand unverändert.
- Bei einem abgefangenen Quellfehler bleibt der letzte verifizierte Stand
  dieser Quelle erhalten. Erfolgreich aktualisierte Quellen können
  veröffentlicht werden. Der Quellenstatus kennzeichnet den Teilstand,
  und die Aktualitätsprüfung in GitHub Actions meldet den Ausfall.
- Nach dem Commit der Daten fordert der Workflow ausdrücklich einen GitHub-Pages-
  Build an und prüft dessen Erfolg. So wird auch ein vom Workflow erzeugter Commit
  veröffentlicht, ohne von einem weiteren Push-Auslöser abhängig zu sein.

## Fünf Suchfilter

Stichwörter werden ohne Beachtung der Großschreibung im Bekanntmachungstext gesucht:

1. Mietcontainer, Modulcontainer, Containergebäude, Raummodule, Interimsgebäude, Kindergartencontainer.
2. Containeranlage, Containeranlagen, Bürocontainer, Schulcontainer, Sanitärcontainer, Raumcontainer.
3. Interimscontainer, Containerdorf, Raumzellen, Interimsschule.
4. Interimsgebäude, Ersatzgebäude, Behelfsgebäude, Interimslösung.
5. CPV 442111 einschließlich untergeordneter Codes, unabhängig von Stichwörtern.

Die Gruppen sind mit ODER verbunden. Die lokale Teilwortsuche ist bewusst breit
und kann von der Wortzerlegung der Browser-Suchmaschine abweichen. Lose bleiben
getrennt. „Passend“ ist eine regelbasierte Vorauswahl, keine abschließende Prüfung.
„Prüfen“ umfasst unklare Leistungen sowie Vorinformationen/Markterkundungen und
Einträge ohne erkennbare Frist. Fristen stammen aus Angebots-/Teilnahmefeldern;
Öffnungstermine und Veröffentlichungsende werden nicht als Angebotsfrist verwendet.

## Berichtigungen und Dubletten

- Höhere Versionen derselben ID ersetzen ältere, auch wenn der Suchbegriff entfällt.
- Explizite Berichtigungsverweise ersetzen ältere Bekanntmachungs-IDs.
- Zuschlags-/Nichtvergabemeldungen schließen nur das explizit bezeichnete Los.
- Quellenübergreifend wird nur bei einem eindeutigen gemeinsamen Dokumentlink
  oder einer eindeutigen Kombination aus Titel, Vergabestelle und Frist vereinigt.
  Bei mehreren möglichen Losen bleibt der Eintrag separat.
- Bei Zusammenführung wird die RSS-Identität des bestehenden service.bund-Eintrags
  beibehalten. Beide Quellen bleiben in der Beschreibung verlinkt.
- Unklare Dubletten und Aufhebungen ohne belastbare strukturierte Referenz können
  weiterhin eine manuelle Prüfung erfordern.

## Lokal prüfen

```text
python -m pip install -r requirements.txt
python -m unittest discover -p 'test_*.py' -v
python radar.py
```

`python radar.py --render-page` erstellt die Startseite aus dem vorhandenen
Abrufstatus ohne Quellabruf. Zum lokalen Ansehen die Dateien beispielsweise
mit `python -m http.server 8000 --directory docs` bereitstellen.

Quelle: https://oeffentlichevergabe.de/documentation/swagger-ui/opendata/index.html

Der tägliche Radar benötigt für die Sammlung und Einstufung keinen OpenAI-API-Key.
Die ursprüngliche `main.py` bleibt als Legacy-Implementierung erhalten; der
produktive Workflow verwendet ausschließlich `radar.py`.

## Betriebsstatus am 25.11.2026

Der erste GitHub-Abruf scheiterte an leerem XML für Bekanntmachung 772071-2026. Der Import verwendet jetzt bei unlesbarem Einzeldokument das amtliche TED-Tagespaket und prüft Dateiname, Inhalt und Bekanntmachungs-ID. Der [produktive Lauf 45585824684](https://github.com/Optirent/RSS-GPT/actions/runs/45585824684) importierte 97 TED-Bekanntmachungen vollständig bis zum 24.11.2026 und veröffentlichte den Datenstand `259c90b72`. Alle 115 zuvor offenen Ereignisse und sämtliche Meldebestätigungen blieben erhalten. Nach dem Import sind 196 Ereignisse offen; Ereignisse sind keine Anzahl neuer Verfahren. 62 Tests bestanden. Die tägliche Berichtsaufgabe zeigt den TED-Quellenstatus ausdrücklich an.

Bei einem künftigen Quellfehler werden keine Teilmengen als vollständig markiert; `ted_status` und `ted_error` nennen den Zustand und der Import wird später wiederholt.

## Quellenprüfung und Meldeabgleich

Am 08.12.2026 meldete das neue Portal service.bund.de, dass RSS- und JSON-Feeds
vorübergehend noch nicht funktionieren. Die bisherigen 25 Such-URLs liefern
HTTP 404. Bei deren Ausfall wird der letzte vollständige service.bund-Bestand
beibehalten; TED und öffentlichevergabe.de werden separat weiter aktualisiert.
Website, RSS und Statusdatei kennzeichnen den Ausfall. Die Action bleibt nach
Veröffentlichung bewusst fehlgeschlagen, solange eine Quelle unvollständig ist.
Dies ist eine Übergangslösung; die 25 Feeds werden damit nicht ersetzt oder
als aktuell ausgegeben. Nach Bereitstellung der neuen Schnittstelle ist deren
Such-, Filter- und Identitätsverhalten zu prüfen und die Anbindung anzupassen.

Nach der Veröffentlichung prüft die Action zusätzlich, ob der Stand vom heutigen
Berliner Kalendertag stammt und TED und öffentlichevergabe.de mindestens bis zum
Vortag vollständig sind. Andernfalls schlägt die Action fehl, während der mit
Warnhinweis veröffentlichte Teilstand und alle offenen Ereignisse erhalten bleiben.
Der Chat-Bericht und die GitHub-Historie sind getrennte Systeme. Ein erfasster oder
in einem Berichtsentwurf aufgeführter Treffer gilt erst nach einer nachweislichen
Zustellung und einer ereignisbezogenen Quittung als gemeldet. Die tägliche
Berichtsautomation muss diese Quittungen nach Zustellung zurückschreiben; diese
Verbindung ist derzeit nicht implementiert. Alte offene Ereignisse dürfen nicht
allein wegen ihres Alters oder einer ähnlichen Meldung pauschal quittiert werden.
