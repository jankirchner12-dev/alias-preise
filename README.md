# Alias Preise

Täglicher Lauf in GitHub Actions: Ein Android-Emulator startet die App **alias** (`org.alias`), meldet sich an, liest Preise und speichert die Ergebnisse verschlüsselt. Es wird nichts eingestellt, verkauft oder am Konto geändert. **Start Listing** und vergleichbare Schaltflächen werden nicht angetippt.

Das Repository ist öffentlich. Öffentlich sichtbar sind nur der Code, die Suchliste und eine Übersicht mit Datum, Status und Anzahl. Preise, Produktnamen, SKUs und Bilder liegen nur verschlüsselt auf dem Branch `results`.

Die lokale Mac-App liegt in `mac/`.

## Secrets

Lege diese drei Secrets an. In GitHub: Repository **alias-preise** → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.

| Secret | Inhalt |
| --- | --- |
| `ALIAS_EMAIL` | E-Mail des Alias-Kontos |
| `ALIAS_PASSWORD` | Passwort des Alias-Kontos |
| `RESULTS_KEY` | Passphrase für die Verschlüsselung der Ergebnisse |

`RESULTS_KEY` gut aufbewahren. Ohne diese Passphrase lassen sich die Dateien auf dem Mac nicht öffnen. Die Werte erscheinen nicht in den Logs.

Solange ein Secret fehlt, startet der Lauf trotzdem den Emulator, installiert die App und prüft den Login-Bildschirm. Danach bricht er mit einer klaren Meldung ab. Wenn Alias einen Bestätigungscode verlangt oder ein unerwarteter Bildschirm kommt, bricht der Lauf ebenfalls ab. Ein Screenshot landet dann nur verschlüsselt bei den Ergebnissen, nicht in den öffentlichen Logs.

## Suchen bearbeiten

Die Datei `suchen.txt` im Hauptverzeichnis bearbeiten, auch direkt in der GitHub-Weboberfläche.

Eine Suche pro Zeile:

```text
dunk; 3
jordan 1; alle
```

- Links der Suchbegriff, rechts die Anzahl.
- `alle` liest alle Treffer, höchstens 500.
- Zeilen mit `#` sind Kommentare.

## Lauf starten

Automatisch jeden Tag um **08:00 Europe/Berlin**.

Manuell: **Actions** → **Alias Preise** → **Run workflow**.

Ein Push auf `main` startet denselben Lauf.

## Uhrzeit und Sommerzeit

GitHub-Zeitpläne laufen in UTC. Der Workflow ist deshalb zweimal eingetragen: `06:00 UTC` und `07:00 UTC`. Er arbeitet nur, wenn es in Europe/Berlin gerade 08 Uhr ist.

- Winterzeit: 08:00 Berlin = 07:00 UTC
- Sommerzeit: 08:00 Berlin = 06:00 UTC

Der jeweils andere Termin beendet sich sofort wieder. Ohne diese Prüfung würde ein fester UTC-Termin im Sommer um eine Stunde verrutschen.

## Minuten

Das Repository ist öffentlich. GitHub Actions auf den normalen Linux-Runnern verbraucht dafür keine bezahlten Minuten. Der Lauf darf bis zu 300 Minuten dauern. Wenn die Zeit knapp wird, speichert er die bereits gelesenen Schuhe und markiert den Tag als unvollständig.

## Ergebnisse auf dem Mac

1. Inhalt von `mac/` nach `~/alias-scraper/` kopieren. Vorhandene lokale Dateien der bisherigen App können bleiben; `app.py`, `page.html` und `cloud_results.py` müssen die neuen sein.
2. App starten und im Browser `http://127.0.0.1:8765` öffnen.
3. Unter **Cloud-Ergebnisse** den `RESULTS_KEY` einmal eintragen. Er liegt danach in `~/alias-scraper/cloud_key.txt`.
4. Datum wählen und **Cloud laden**. Die Tabelle zeigt eine Zeile pro Schuh, sortiert nach Höchstgebot, mit Bild und CSV-Download.

Die Mac-App lädt die Dateien per HTTPS vom Branch `results`. Dafür ist kein GitHub-Token nötig. Entschlüsselt wird mit `/usr/bin/openssl` und denselben Parametern wie in Actions: AES-256-CBC, PBKDF2, 10000 Iterationen, SHA-256.

## Was der Lauf macht

1. KVM auf dem Ubuntu-Runner freigeben und einen Emulator mit API 30, Google APIs, x86_64 starten. Dieses Image kann die ARM-Bibliothek der App übersetzen.
2. Die App zur Laufzeit laden, nicht aus dem Repository. Quelle ist APKPure (`d.apkpure.com`, Fallback `d.apkpure.net`). Die XAPK wird zwischengespeichert. Schlägt der Download fehl und es gibt keinen Cache, bricht der Lauf mit einer klaren Meldung ab.
3. Anmelden, danach jede Suche aus `suchen.txt`. Pro Schuh: Treffer öffnen, INFO lesen, SELL-Tab bis zum Ende scrollen, Sell Now / Sell Fast / Lowest / Max Profit lesen.
4. Eine Zeile pro Schuh: höchstes Sell-Now-Gebot und die zugehörige Größe. Die Preise aller Größen stehen in einer zweiten Datei.
5. CSV, JSON und Bilder mit `RESULTS_KEY` verschlüsseln und nach `results/JJJJ-MM-TT/` auf den Branch `results` schreiben.

Die öffentlichen Logs nennen nur Anzahlen und den Fortschritt, keine Preise und keine Produktdaten.

## Lokale Mac-Suche

Die bisherige lokale Suche über den eigenen Emulator bleibt in `mac/app.py` erhalten. Cloud-Ergebnisse und lokale Suche nutzen dieselbe Tabelle.
