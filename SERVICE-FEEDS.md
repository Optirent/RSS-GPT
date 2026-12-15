# service.bund.de: Suchfeeds für OPTIRENT

Die Adressen entsprechen den 25 konfigurierten Suchbegriffen und verwenden keine zusätzlichen Verfahrensartfilter.

Seit 15.12.2026 liest der Radar dieselben Suchen als JSON (`https://service.bund.de/export/tender.json?q=<Begriff>`), weil der RSS-Export keine Vergabestelle, keinen Ort und keine Frist mehr enthält. Der JSON-Export liefert `bidDeadline`, `contractingAuthority`, `place`, `cpv`, `externalId` und den Detaillink. Fehlt `bidDeadline`, erscheint der Eintrag unter „Frist unbekannt – prüfen“. Detailseiten werden gemäß `robots.txt` nicht automatisch abgerufen; zwischen den Abfragen liegen 30 s (Crawl-delay). Die RSS-Adressen unten bleiben zum manuellen Abonnieren gültig.

- [Containeranlage](https://service.bund.de/export/tender.rss?q=Containeranlage)
- [Containeranlagen](https://service.bund.de/export/tender.rss?q=Containeranlagen)
- [Bürocontainer](https://service.bund.de/export/tender.rss?q=B%C3%BCrocontainer)
- [Schulcontainer](https://service.bund.de/export/tender.rss?q=Schulcontainer)
- [Sanitärcontainer](https://service.bund.de/export/tender.rss?q=Sanit%C3%A4rcontainer)
- [Raumcontainer](https://service.bund.de/export/tender.rss?q=Raumcontainer)
- [Mietcontainer](https://service.bund.de/export/tender.rss?q=Mietcontainer)
- [Modulcontainer](https://service.bund.de/export/tender.rss?q=Modulcontainer)
- [Containergebäude](https://service.bund.de/export/tender.rss?q=Containergeb%C3%A4ude)
- [Raummodule](https://service.bund.de/export/tender.rss?q=Raummodule)
- [Interimsgebäude](https://service.bund.de/export/tender.rss?q=Interimsgeb%C3%A4ude)
- [Kindergartencontainer](https://service.bund.de/export/tender.rss?q=Kindergartencontainer)
- [Interimscontainer](https://service.bund.de/export/tender.rss?q=Interimscontainer)
- [Containerdorf](https://service.bund.de/export/tender.rss?q=Containerdorf)
- [Raumzellen](https://service.bund.de/export/tender.rss?q=Raumzellen)
- [Interimsschule](https://service.bund.de/export/tender.rss?q=Interimsschule)
- [Mobilraumsystem](https://service.bund.de/export/tender.rss?q=Mobilraumsystem)
- [Raumsystem](https://service.bund.de/export/tender.rss?q=Raumsystem)
- [Ersatzgebäude](https://service.bund.de/export/tender.rss?q=Ersatzgeb%C3%A4ude)
- [Behelfsgebäude](https://service.bund.de/export/tender.rss?q=Behelfsgeb%C3%A4ude)
- [Interimslösung](https://service.bund.de/export/tender.rss?q=Interimsl%C3%B6sung)
- [Modulbau](https://service.bund.de/export/tender.rss?q=Modulbau)
- [Modulbauten](https://service.bund.de/export/tender.rss?q=Modulbauten)
- [Modulgebäude](https://service.bund.de/export/tender.rss?q=Modulgeb%C3%A4ude)
- [mobile Raumeinheiten](https://service.bund.de/export/tender.rss?q=mobile+Raumeinheiten)
