# Anleitung: Seite ändern und wieder online stellen

Kurzfassung: **ändern → lokal ansehen → hochladen.** Nach dem Hochladen ist die Änderung nach etwa einer Minute online. Alle Befehle gibst du in PowerShell **im Ordner `portfolio`** ein.

> **Wichtig:** Dieses Repo ist **öffentlich**. Alles, was du hochlädst, kann jeder lesen, auch später noch in der Versionshistorie. Lege nie Originalfotos, Bilder mit Standortdaten oder private Texte hinein. Die Fotos selbst liegen nicht im Verlauf, sondern als austauschbare Datei am Release `bilder` auf GitHub. Darum ist ein gelöschtes Bild dort wirklich weg.

## 1. Was ändere ich wo?

| Was du ändern willst | Datei oder Ordner |
| --- | --- |
| Über-mich-Texte, dein Name, E-Mail, Kontakt-Links | `inhalt/seiten.json` |
| Name der Seite, Untertitel, Menü, Fußzeile, Diashow-Tempo | `inhalt/seite.json` |
| Galerietitel, Beschreibung, Reihenfolge, Startseite | `inhalt/galerien.json` |
| Impressum, Datenschutzerklärung | direkt in `impressum.html` und `datenschutz.html` |
| Farben und Abstände | `css/stil.css`, ganz oben |
| **Neue Bilder hinzufügen** | `FOTORUNDE.bat` (Schritt 2) oder von Hand (Schritt 2b) |
| **Bild entfernen** | `FOTORUNDE.bat`, Menüpunkt 3 |
| **Bilder umsortieren** | `FOTORUNDE.bat`, Menüpunkt 4 |

Die Textdateien (`.json`) öffnest du mit einem Editor und änderst nur den Text zwischen den Anführungszeichen. Lass Doppelpunkte, Kommas und Klammern stehen, sonst bricht die Seite. Die Datei `inhalt/galerien-daten.json` wird vom Werkzeug erzeugt und nie von Hand geändert.

## 2. Neue Bilder mit der Fotorunde (der einfache Weg)

**`FOTORUNDE.bat`** doppelklicken. Beim ersten Mal richtet sie sich ein (5 bis 10 Minuten, braucht Internet).

1. **Bilder aussuchen:** Ordner wählen (JPEG, TIFF, PNG, HEIC, RAW, DNG, auch mit Unterordnern). Das Programm bewertet die Bilder und zeigt sie im Browser. Anhaken, Galerie prüfen, „Fertig“.
2. **Bearbeiten, wenn nötig:** In Lightroom bearbeiten und als JPEG **mit unverändertem Dateinamen** nach `fotos-bearbeitet/` exportieren. RAW und DNG brauchen diesen Schritt immer. Zum Finden in Lightroom: im Browser „Namen für Lightroom kopieren“, dann im Bibliotheksfilter unter „Text“ auf „Dateiname“ und „Enthält“ stellen (nicht „Enthält alles“) und einfügen.
3. **Vorbereiten:** Im Menü die 2. Das Programm nimmt die bearbeitete Fassung, auf Wunsch auch unbearbeitete Originale, vergibt die nächste freie Nummer, entfernt Standort und alle Metadaten, baut die Seite und zeigt sie dir.
4. **Online stellen:** erst wenn du `ja` eintippst. GitHub prüft die Seite noch einmal und veröffentlicht sie nur ohne Fehler. Mit Enter bleibt alles nur auf dem PC.

Die Originale werden nur gelesen. Übernommene Dateien in `fotos-bearbeitet/` kannst du danach löschen.

**Bilder löschen:** Im Menü die 3. Alle Bilder der Webseite erscheinen im Browser. Anhaken, „Fertig“, im schwarzen Fenster bestätigen, Vorschau ansehen, mit `ja` online stellen. Die Dateien aus `fotos-quelle/` landen im Windows-Papierkorb. Mit dem `ja` verschwinden die Bilder von der Webseite und auch von GitHub. Kopien, die Suchmaschinen oder andere Leute schon gemacht haben, lassen sich nicht zurückholen.

**Reihenfolge ändern:** Im Menü die 4. Bilder im Browser mit der Maus verschieben, „Fertig“, Vorschau ansehen, mit `ja` online stellen. Das erste Bild einer Galerie ist auch ihr Titelbild. Die Dateinamen bleiben gleich, neue Bilder kommen ans Ende.

Bildbeschreibungen kommen wie unten in `alt.txt`.

## 2b. Neue Bilder von Hand vorbereiten

Die Bilder müssen **JPEG** sein: Farbraum sRGB, lange Kante 3000 Pixel, Qualität etwa 85, **ohne Standortdaten**. Aus Lightroom Classic exportierst du so: *Datei → Exportieren*, Format JPEG, sRGB, Qualität 85, „In Rahmen einpassen“ mit 3000 Pixel lange Kante, „Nicht vergrößern“, Metadaten „Nur Urheberrechtsvermerk“, **Standortinformationen entfernen**.

Lege die Dateien in den Ordner der passenden Galerie in `fotos-quelle/` (`landschaft`, `makro`, `menschen-und-portraet`, `nacht-und-licht`, `natur-und-tiere`). Nimm fortlaufende Nummern, zum Beispiel `01.jpg`, `02.jpg`; umsortieren geht später mit der Fotorunde. Keine Namen von Personen oder Orten verwenden, die nicht öffentlich sein sollen. Wenn du neue Bilder in eine Galerie legst, die schon Bilder hat, nimm Nummern, die noch nicht vergeben sind.

Danach in der Fotorunde die 2 wählen: Sie baut die Seite, zeigt sie dir und stellt sie nach einem `ja` online. Nur bauen, ohne etwas online zu stellen, geht so:

```
python tools/galerien_bauen.py
```

Es rechnet nur neue oder geänderte Bilder. Warnungen zur Dateigröße (über 600 KB) sind Hinweise und stoppen nichts.

Beschreibungen für Screenreader sind optional: In `fotos-quelle/<Galerie>/alt.txt` steht pro Zeile `Dateiname: Beschreibung`. Ohne Eintrag steht dort ein neutraler Text wie „Foto 3 aus der Galerie Landschaft“.

## 3. Lokal ansehen

```
python -m http.server 8000
```

Dann im Browser <http://localhost:8000> öffnen und die geänderte Stelle prüfen. Beenden mit `Strg + C`. Ein Doppelklick auf `index.html` reicht nicht, die Seite lädt ihre Texte aus Dateien.

## 4. Texte und Aussehen online stellen

Das gilt nur für Texte, Farben und Seiten. Bilder stellt immer die Fotorunde online.

```
python tools/pruefen.py
git switch -c neue-texte
git add inhalt tools css js *.html
git commit -m "Kurz beschreiben, was du geändert hast"
git push -u origin neue-texte
gh pr create --fill
gh pr checks --watch
gh pr merge --squash --delete-branch
```

`python tools/pruefen.py` sollte am Ende `0 Fehler` melden (Warnungen sind erlaubt). Den letzten Befehl erst eingeben, wenn die Prüfung grün ist: Ein direkter `git push` auf `main` würde ohne Prüfung veröffentlichen. Nach dem Zusammenführen baut GitHub die Seite von selbst. Unter dem Reiter **Actions** im GitHub-Repo siehst du den Lauf. Ein grüner Haken heißt: online. Bei einem roten Kreuz bleibt die Seite wie sie war, und die Fehlermeldung steht im Lauf.

## 5. Eine Änderung zurücknehmen

Hast du etwas hochgeladen, das nicht bleiben soll:

```
git revert HEAD
git push
```

Das macht die letzte Änderung an Texten oder Aussehen rückgängig; der alte Text bleibt im Verlauf lesbar. Ein Bild nimmst du mit dem Menüpunkt 3 der Fotorunde wieder weg.

## 6. Mehr Details

Alle Einstellungen, Galerien hinzufügen oder umbenennen, die Prüfungen und die Checkliste vor dem Veröffentlichen stehen in der `README.md`.
