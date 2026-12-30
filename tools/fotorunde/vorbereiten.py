"""Fotorunde, zweiter Teil: ausgewählte Bilder in die Galerien übernehmen, Webseite bauen, ansehen, nach einem Ja hochladen.

Bearbeitete Fassungen liegen als JPEG oder TIFF in fotos-bearbeitet/ und werden am Dateinamen erkannt. Die Originale
werden nur gelesen. In fotos-quelle/ kommt nur etwas dazu, nie wird dort etwas überschrieben oder gelöscht.
"""
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from collections import Counter
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import bewertung as fa
import fotorunde as fr
import umwandeln as je

WURZEL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WURZEL / "tools"))
import galerien_bauen  # noqa: E402

ZUSATZ = ("-bearbeitet", "-edit")   # so benennt Lightroom Bilder, die in Photoshop waren
DATEN = "inhalt/galerien-daten.json"
ANHANG = "bilder"   # Release auf GitHub, an dem die Bilder als eine ZIP-Datei hängen


class Halt(Exception):
    """Es geht nicht weiter; der Text sagt dem Nutzer, warum."""


class Zeitlimit(Halt):
    """Keine Antwort: Ob der Befehl noch gewirkt hat, ist unbekannt."""


class Abgelehnt(Halt):
    """GitHub ist fertig und hat sicher nichts veröffentlicht. lauf: Nummer des gescheiterten Laufs."""
    def __init__(self, text, lauf):
        super().__init__(text)
        self.lauf = lauf


# ------------------------------------------------------------------------------------------------
# Was ist zu tun?
# ------------------------------------------------------------------------------------------------
class Buch:
    """Merkt sich, welches ausgewählte Bild unter welcher Nummer in fotos-quelle/ liegt."""
    def __init__(self, wurzel):
        self.pfad, self.quelle, self.werte = str(wurzel / "fotos-quelle" / "_fotorunde.json"), wurzel / "fotos-quelle", {}
        if os.path.exists(self.pfad):
            try:
                with open(self.pfad, encoding="utf-8") as f:
                    self.werte = json.load(f)
                if not isinstance(self.werte, dict):
                    raise ValueError
            except (OSError, ValueError):
                raise Halt(f"Die Liste der übernommenen Bilder ist nicht lesbar: {self.pfad}") from None
        # Abbruch zwischen Eintragen und Speichern: Es zählt, ob das Bild wirklich angekommen ist.
        for k, w in list(self.werte.items()):
            if not w["fertig"]:
                if (self.quelle / w["galerie"] / w["name"]).exists():
                    w["fertig"] = True
                else:
                    del self.werte[k]

    def speichere(self):
        with fa.sicher_schreiben(self.pfad, encoding="utf-8") as f:
            json.dump(self.werte, f, ensure_ascii=False, indent=1)


def kennung(pfad):
    s = os.stat(pfad)
    return [os.path.basename(pfad), s.st_size, s.st_mtime_ns]


def stamm(pfad):
    return os.path.splitext(os.path.basename(pfad))[0].casefold()


def plane(auswahl, buch, bearbeitet):
    """Teilt die ausgewählten Bilder auf. bereit/original: [(Kennung, Eintrag, Datei)], sonst Listen von Dateinamen."""
    p = {n: [] for n in ("bereit", "original", "raw", "ohne_galerie", "fehlt", "unklar")}
    p["schon"] = 0
    benutzt = [w.get("export") for w in buch.werte.values()]
    exporte = {}
    for d in sorted(bearbeitet.iterdir()) if bearbeitet.is_dir() else []:
        if d.is_file() and d.suffix.lower() in je.BILD_ENDUNGEN - je.RAW_ENDUNGEN and kennung(d) not in benutzt:
            exporte.setdefault(stamm(d), []).append(str(d))
    def treffer_fuer(e):
        return [d for z in ("", *ZUSATZ) for d in exporte.get(stamm(e["pfad"]) + z, [])]
    # Auch Bilder ohne Galerie und schon übernommene zählen mit: Der Export könnte zu ihnen gehören.
    zeigen = Counter(d for e in auswahl.values() if e["gewaehlt"] for d in treffer_fuer(e))
    offen = []
    for k, e in auswahl.items():
        if not e["gewaehlt"]:
            continue
        if k in buch.werte:
            p["schon"] += 1
        elif not e["galerie"]:
            p["ohne_galerie"].append(os.path.basename(e["pfad"]))
        else:
            offen.append((k, e))
    for k, e in offen:
        name, treffer = os.path.basename(e["pfad"]), treffer_fuer(e)
        if len(treffer) > 1 or any(zeigen[d] > 1 for d in treffer):
            p["unklar"].append(name)
        elif treffer:
            p["bereit"].append((k, e, treffer[0]))
        elif os.path.splitext(name)[1].lower() in je.RAW_ENDUNGEN:
            p["raw"].append(name)
        elif not os.path.exists(e["pfad"]):
            p["fehlt"].append(name)
        else:
            p["original"].append((k, e, e["pfad"]))
    return p


def liste(namen, hoechstens=8):
    return ", ".join(namen[:hoechstens]) + (f" und {len(namen) - hoechstens} weitere" if len(namen) > hoechstens else "")


def personen(eintraege, lager):
    """Namen der Bilder, auf denen vielleicht Menschen zu sehen sind."""
    namen = []
    for _, e, _ in eintraege:
        try:
            note = lager.lies(fr.schluessel(e["pfad"]), "note") or {}
        except OSError:   # Original gerade nicht erreichbar
            note = {}
        if e["galerie"] == "menschen-und-portraet" or note.get("menschen", 0) >= fr.MENSCHEN:
            namen.append(os.path.basename(e["pfad"]))
    return namen


# ------------------------------------------------------------------------------------------------
# Übernehmen
# ------------------------------------------------------------------------------------------------
def naechste_nummer(wurzel, galerie, buch):
    """Nie eine Nummer, die es schon einmal gab: Sonst bekäme ein neues Bild die Beschreibung oder Adresse eines alten."""
    namen = [w["name"] for w in buch.werte.values() if w["galerie"] == galerie]
    for o in (wurzel / "fotos-quelle" / galerie, wurzel / "bilder" / galerie):
        namen += [d.name for d in o.iterdir()] if o.is_dir() else []
    namen += list(galerien_bauen.lese_textzuordnung(wurzel / "fotos-quelle" / galerie / "alt.txt"))
    n = 1 + max([int(m[1]) for m in (re.match(r"(\d{1,3})(?!\d)", x) for x in namen) if m], default=0)
    if n > 99:
        raise Halt(f"In der Galerie {galerie} sind alle Nummern bis 99 vergeben.")
    return f"{n:02d}.jpg"


def uebernimm(eintraege, buch, wurzel):
    """-> (Anzahl je Galerie, Fehler). Ein kaputtes Bild hält die anderen nicht auf."""
    neu, fehler = Counter(), []
    for k, e, datei in eintraege:
        ziel = wurzel / "fotos-quelle" / e["galerie"]
        ziel.mkdir(parents=True, exist_ok=True)
        name = naechste_nummer(wurzel, e["galerie"], buch)
        export = kennung(datei) if datei != e["pfad"] else None
        buch.werte[k] = {"galerie": e["galerie"], "name": name, "original": os.path.basename(e["pfad"]), "export": export,
                         "fertig": False}
        buch.speichere()
        try:
            je.wandle(datei, str(ziel / name))
        except BaseException as f:
            fa.loesche_rest(str(ziel / name) + ".partial")
            if not (ziel / name).exists():
                del buch.werte[k]
                buch.speichere()
            if not isinstance(f, Exception) or getattr(f, "errno", None) == 28:   # Strg+C oder Platte voll
                raise
            fehler.append(f"{os.path.basename(datei)} ({f or type(f).__name__})")
            continue
        buch.werte[k]["fertig"] = True
        buch.speichere()
        neu[e["galerie"]] += 1
        print(f"  {os.path.basename(datei)} -> {e['galerie']}/{name}", flush=True)
    return neu, fehler


# ------------------------------------------------------------------------------------------------
# Löschen
# ------------------------------------------------------------------------------------------------
def papierkorb_fehlt(ordner):
    """-> Grund, warum Windows hier endgültig löschen würde, sonst ''. Windows selbst sagt das beim Löschen nicht zuverlässig."""
    import winreg
    k32, laufwerk = ctypes.windll.kernel32, os.path.splitdrive(os.path.abspath(ordner))[0] + "\\"
    name = ctypes.create_unicode_buffer(60)
    if k32.GetDriveTypeW(laufwerk) != 3 or not k32.GetVolumeNameForVolumeMountPointW(laufwerk, name, 60):   # 3 = feste Platte
        return "Dieses Laufwerk hat keinen Papierkorb."
    stamm = r"Software\Microsoft\Windows\CurrentVersion"
    volume = stamm + r"\Explorer\BitBucket\Volume\{" + name.value.partition("{")[2].partition("}")[0] + "}"
    regeln = stamm + r"\Policies\Explorer"
    for wurzel, pfad, wert in ((winreg.HKEY_CURRENT_USER, volume, "NukeOnDelete"), (winreg.HKEY_CURRENT_USER, regeln, "NoRecycleFiles"),
                               (winreg.HKEY_LOCAL_MACHINE, regeln, "NoRecycleFiles")):
        try:
            with winreg.OpenKey(wurzel, pfad) as s:
                if winreg.QueryValueEx(s, wert)[0]:
                    return "Der Papierkorb ist in Windows ausgeschaltet."
        except FileNotFoundError:   # nicht eingestellt: Papierkorb ist an
            pass
    return ""


def in_papierkorb(pfad):
    """Verschiebt eine Datei in den Windows-Papierkorb. -> True, wenn sie weg ist."""
    class Auftrag(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p), ("pTo", ctypes.c_wchar_p),
                    ("fFlags", ctypes.c_ushort), ("abgebrochen", ctypes.c_int), ("hNameMappings", ctypes.c_void_p),
                    ("titel", ctypes.c_wchar_p)]
    # löschen; mit Papierkorb, ohne Rückfrage, Fortschritt und Fehlerfenster, aber mit Warnung, falls es endgültig wäre
    a = Auftrag(None, 3, os.path.abspath(pfad) + "\0", None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, 0, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(a)) == 0 and not a.abgebrochen and not os.path.exists(pfad)


class Merkzettel:
    """Haken der Löschübersicht, nur für diesen einen Durchgang."""
    def __init__(self, werte):
        self.werte = werte

    def setze(self, eintrag, gewaehlt, galerie):
        self.werte[fr.pfad_id(eintrag["pfad"])]["gewaehlt"] = gewaehlt


class Webbilder:
    def __init__(self):
        self.pfade = {}

    def bild(self, k):
        return self.pfade[k]


def sammle(wurzel):
    """Alle Bilder der Webseite, deren Datei in fotos-quelle/ liegt. -> (Karten, Haken, Vorschaubilder, Galerien, Bilder ohne Datei)"""
    daten = json.loads((wurzel / DATEN).read_text(encoding="utf-8"))["galerien"]
    karten, werte, bilder, galerien, ohne = [], {}, Webbilder(), [], []
    for g, w in daten.items():
        ordner = wurzel / "fotos-quelle" / g
        dateien = {galerien_bauen.slug(d.stem): d for d in galerien_bauen.quellbilder(ordner)} if ordner.is_dir() else {}
        if g == galerien_bauen.TITELBILDER:
            continue
        galerien.append([g, w["titel"]])
        for b in w["bilder"]:
            if b["id"] not in dateien:
                ohne.append(f"{g}/{b['id']}")
                continue
            pfad = str(dateien[b["id"]])
            k = hashlib.sha1(pfad.encode()).hexdigest()
            passend = [v for v in b["jpeg"] if v["breite"] <= 1280] or b["jpeg"]
            bilder.pfade[k] = str(wurzel / passend[-1]["pfad"])
            karten.append({"k": k, "pfad": pfad, "datei": os.path.basename(pfad), "ordner_id": g, "raw": False, "gesamt": 0, "neu": False,
                           "unscharf": False, "auf_seite": False, "menschen": 0, "galerie": ""})
            werte[fr.pfad_id(pfad)] = {"gewaehlt": False, "galerie": g}
    return karten, Merkzettel(werte), bilder, galerien, ohne


def loesche(wurzel=WURZEL, frage=input, oeffne=webbrowser.open, weg_damit=in_papierkorb, fehlt=papierkorb_fehlt):
    pruefe_zweig(wurzel)
    if grund := fehlt(wurzel):
        raise Halt(f"{grund} Es wird nichts gelöscht, weil die Bilder sonst endgültig weg wären.")
    buch = Buch(wurzel)
    karten, zettel, bilder, galerien, ohne = sammle(wurzel)
    if ohne:
        print(f"{len(ohne)} Bilder fehlen in fotos-quelle und lassen sich hier nicht löschen: {liste(ohne)}")
    if not karten:
        raise Halt("Es gibt keine Bilder zum Löschen.")
    server, adresse = fr.starte_server([[k] for k in karten], zettel, [], bilder, galerien)
    print(f"Die Übersicht öffnet sich im Browser: {adresse}\nDieses Fenster offen lassen, bis du dort auf „Fertig“ klickst.")
    try:
        oeffne(adresse)
        server.serve_forever()   # Strg+C beendet alles, ohne zu löschen
    finally:
        server.server_close()
    weg = [k for k in karten if zettel.werte[fr.pfad_id(k["pfad"])]["gewaehlt"]]
    if not weg:
        print("Nichts angehakt, es bleibt alles, wie es ist.")
        return
    je_g = Counter(k["ordner_id"] for k in weg)
    pfade = {k["pfad"] for k in weg}
    leer = [g for g in je_g if all(str(d) in pfade for d in galerien_bauen.quellbilder(wurzel / "fotos-quelle" / g))]
    if leer:
        raise Halt(f"In {', '.join(leer)} bliebe kein Bild übrig, eine Galerie braucht mindestens eins. Es wurde nichts gelöscht. "
                   "Soll die ganze Galerie weg, frag bitte Claude.")
    print(f"\nZum Löschen angehakt: {je_galerie(je_g)}\n  {liste([k['ordner_id'] + '/' + k['datei'] for k in weg], 100)}")
    print("Die Dateien kommen aus fotos-quelle in den Windows-Papierkorb, deine Originale bleiben, wo sie sind.")
    if frage(f"{len(weg)} Bilder löschen? Dafür ja eintippen, mit Enter bleibt alles: ").strip().lower() != "ja":
        print("Nichts gelöscht.")
        return
    fort = Counter()
    for k in weg:   # erst merken, dann löschen: So wird die Nummer sicher nie neu vergeben
        buch.werte[f"geloescht:{k['ordner_id']}/{k['datei']}"] = {"galerie": k["ordner_id"], "name": k["datei"], "export": None,
                                                                "geloescht": True, "fertig": True}
    buch.speichere()
    try:
        for k in weg:
            if weg_damit(k["pfad"]):
                fort[k["ordner_id"]] += 1
            else:
                print(f"  NICHT GELÖSCHT: {k['ordner_id']}/{k['datei']} (Datei noch woanders geöffnet?)")
    except KeyboardInterrupt:
        teile = {True: [], False: []}
        for k in weg:
            teile[os.path.exists(k["pfad"])].append(k["ordner_id"] + "/" + k["datei"])
        raise Halt(f"Von dir abgebrochen. Im Papierkorb: {liste(teile[False], 100) or 'nichts'}. Noch da: {liste(teile[True], 100) or 'nichts'}.\n"
                   "Es ist nichts online gegangen. Mit der 2 im Menü geht es mit dem jetzigen Stand weiter.") from None
    if not fort:
        raise Halt("Es ließ sich keine Datei löschen, die Webseite bleibt unverändert.")
    print(f"{sum(fort.values())} Bilder liegen jetzt im Papierkorb. Von der Webseite und von GitHub verschwinden sie erst, wenn du gleich ja eintippst.\n"
          "Was andere oder Suchmaschinen schon gespeichert haben, lässt sich nicht zurückholen.")
    try:
        baue_und_zeige(wurzel, buch, fort, frage, oeffne)
    except (Halt, KeyboardInterrupt) as h:   # beim Hochladen selbst meldet lade_hoch den Stand als Halt
        raise Halt((str(h) if isinstance(h, Halt) else "Von dir abgebrochen. Es ist nichts online gegangen, mit der 2 im Menü geht es weiter.")
                   + f"\nDie {sum(fort.values())} gelöschten Bilder liegen im Papierkorb.") from None


# ------------------------------------------------------------------------------------------------
# Reihenfolge
# ------------------------------------------------------------------------------------------------
def ordne(wurzel=WURZEL, frage=input, oeffne=webbrowser.open):
    """Bilder im Browser verschieben. Gemerkt werden nur Dateinamen, umbenannt wird nichts."""
    pruefe_zweig(wurzel)
    buch = Buch(wurzel)
    karten, zettel, bilder, galerien, _ = sammle(wurzel)
    if not karten:
        raise Halt("Es gibt keine Bilder zum Sortieren.")
    nach_k = {k["k"]: k for k in karten}
    alt = {g: [k["k"] for k in karten if k["ordner_id"] == g] for g, _ in galerien}
    neu = {}

    def nimm(d):
        if {g: sorted(f) for g, f in d.items()} != {g: sorted(f) for g, f in alt.items()}:
            raise ValueError
        neu.update(d)
    server, adresse = fr.starte_server([[k] for k in karten], zettel, [], bilder, galerien, nimm)
    print(f"Die Bilder öffnen sich im Browser: {adresse}\nDieses Fenster offen lassen, bis du dort auf „Fertig“ klickst.")
    try:
        oeffne(adresse)
        server.serve_forever()   # Strg+C beendet alles, ohne etwas zu ändern
    finally:
        server.server_close()
    anders = Counter(g for g in neu if neu[g] != alt[g])
    if not anders:
        print("Nichts verschoben, es bleibt alles, wie es ist.")
        return
    datei = wurzel / "fotos-quelle" / galerien_bauen.REIHENFOLGE
    try:
        folgen = galerien_bauen.lese_reihenfolge(wurzel / "fotos-quelle")
    except galerien_bauen.BauFehler as f:
        raise Halt(str(f)) from None
    folgen.update({g: [nach_k[k]["datei"] for k in neu[g]] for g in anders})
    with fa.sicher_schreiben(str(datei), encoding="utf-8") as f:
        json.dump(folgen, f, ensure_ascii=False, indent=1)
    print(f"Neue Reihenfolge gemerkt: {', '.join(sorted(anders))}")
    baue_und_zeige(wurzel, buch, anders, frage, oeffne)


# ------------------------------------------------------------------------------------------------
# Ansehen
# ------------------------------------------------------------------------------------------------
class Vorschau(SimpleHTTPRequestHandler):
    # Windows meldet für .js manchmal einen falschen Typ, dann bliebe die Seite leer
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript", ".css": "text/css",
                      ".json": "application/json", ".svg": "image/svg+xml", ".webp": "image/webp"}

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def zeige(wurzel):
    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], ConnectionError):
                super().handle_error(request, client_address)
    server = Server(("127.0.0.1", 0), partial(Vorschau, directory=str(wurzel)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/"


# ------------------------------------------------------------------------------------------------
# Hochladen
# ------------------------------------------------------------------------------------------------
def starte(befehl, wurzel, zeit):
    """-> (Exit-Code, Ausgabe, Fehlertext). Ausgabe über Dateien: Bei Pipes würde Windows nach dem Zeitlimit weiter auf Unterprozesse warten."""
    umgebung = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "SSH_ASKPASS_REQUIRE": "never",
                "GH_PROMPT_DISABLED": "1"}   # nie auf ein verstecktes Anmeldefenster warten
    with tempfile.TemporaryFile() as aus, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(befehl, cwd=wurzel, stdin=subprocess.DEVNULL, stdout=aus, stderr=err, env=umgebung)
        try:
            code = p.wait(timeout=zeit)
        except BaseException:
            if os.name == "nt" and p.poll() is None:   # samt Unterprozessen von git
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.kill()
            p.wait()
            raise
        texte = []
        for f in (aus, err):
            f.seek(0)
            texte.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
    return code, *texte


def rufe(*befehl, wurzel, zeit=120):
    try:
        code, aus, err = starte(befehl, wurzel, zeit)
    except FileNotFoundError:
        raise Halt(f"Das Programm {befehl[0]} fehlt.") from None
    except subprocess.TimeoutExpired:
        raise Zeitlimit(f"Keine Antwort nach {zeit} Sekunden: {' '.join(befehl[:3])}") from None
    if code:
        raise Halt(f"{' '.join(befehl[:3])} ist fehlgeschlagen: {(err or aus).strip()[-600:]}")
    return aus.rstrip()   # links bleibt alles stehen: git status beginnt Zeilen mit Leerzeichen


def pruefe_zweig(wurzel):
    zweig = rufe("git", "branch", "--show-current", wurzel=wurzel)
    if zweig != "main":
        raise Halt(f"Ein früheres Hochladen wurde nicht fertig oder es wird gerade am Portfolio gearbeitet (Zweig {zweig}). "
                   "Bitte erst Claude fragen.")


class Online:
    """Merkt sich, welcher Stand zuletzt online ging. Die Bilder liegen als eine ZIP-Datei am Release auf GitHub, nicht im Verlauf."""
    def __init__(self, wurzel):
        self.pfad = str(wurzel / "fotos-quelle" / "_online.json")
        self.w = {"name": "", "angefangen": [], "aufraeumen": False, "folge": {}, "lauf": 0, "kopien_weg": []}
        if os.path.exists(self.pfad):
            try:
                with open(self.pfad, encoding="utf-8") as f:
                    self.w.update(json.load(f))
            except (OSError, TypeError, ValueError):
                raise Halt(f"Der gemerkte Stand der Webseite ist nicht lesbar: {self.pfad}") from None

    def merke(self, **neu):
        self.w.update(neu)
        with fa.sicher_schreiben(self.pfad, encoding="utf-8") as f:
            json.dump(self.w, f, ensure_ascii=False, indent=1)


def webdateien(wurzel):
    return [wurzel / DATEN, *sorted(p for p in (wurzel / "bilder").rglob("*") if p.is_file())]


def fingerabdruck(wurzel):
    h = hashlib.sha256()
    for p in webdateien(wurzel):
        h.update(f"{p.relative_to(wurzel).as_posix()}\0{galerien_bauen.pruefsumme(p)}\n".encode())
    return h.hexdigest()[:12]


def folge(wurzel):
    daten = json.loads((wurzel / DATEN).read_text(encoding="utf-8"))["galerien"]
    return {g: [b["id"] for b in w["bilder"]] for g, w in daten.items()}


def unterschied(wurzel, online):
    """-> (neue, entfernte Bilder je Galerie, umsortierte Galerien, sonst etwas anders?) gegenüber dem Stand auf der Webseite."""
    alt, jetzt = online.w["folge"], folge(wurzel)
    dazu, weg, sortiert = Counter(), Counter(), []
    for g in {*alt, *jetzt}:
        a, j = alt.get(g, []), jetzt.get(g, [])
        dazu[g], weg[g] = len(set(j) - set(a)), len(set(a) - set(j))
        if [x for x in a if x in j] != [x for x in j if x in a]:
            sortiert.append(g)
    return +dazu, +weg, sorted(sortiert), bool(online.w["angefangen"]) or not online.w["name"].endswith(f"-{fingerabdruck(wurzel)}.zip")


def pruefe_stand(wurzel):
    """Vor dem Hochladen: GitHub baut die Seite aus main, also muss die Vorschau vom selben Stand kommen."""
    pruefe_zweig(wurzel)
    offen = [z[3:] for z in rufe("git", "status", "--porcelain", "-z", "--no-renames", wurzel=wurzel).split("\0") if z]
    if offen:
        raise Halt(f"Im Portfolio sind noch andere Änderungen offen: {liste(offen)}. Bitte erst Claude fragen.")
    rufe("git", "fetch", "-q", "origin", "main", wurzel=wurzel)
    if rufe("git", "rev-parse", "HEAD", wurzel=wurzel) != rufe("git", "rev-parse", "origin/main", wurzel=wurzel):
        raise Halt("Der Stand auf dem PC und auf GitHub ist verschieden. Bitte erst Claude fragen.")


def lies_json(*befehl, wurzel):
    text = rufe(*befehl, wurzel=wurzel)
    try:
        return json.loads(text)
    except ValueError:
        raise Halt(f"Unerwartete Antwort von GitHub: {text[:200]}") from None


# Neue Bilder heißen auf GitHub erst neu-<Zeit>-<Marke>.zip. Nach der Veröffentlichung benennt seite.yml sie in bilder-... um.
# Andere Veröffentlichungen nehmen nur bilder-..., also nie etwas, das noch nicht geprüft und freigegeben ist.
def kern(name):
    return name.split("-", 1)[1]


def anhaenge(wurzel):
    """-> {Name: Nummer} aller Bilder-Dateien auf GitHub, neueste zuletzt. Fremde Dateien am Release zählen nicht."""
    alle = lies_json("gh", "release", "view", ANHANG, "--json", "assets", wurzel=wurzel)["assets"]
    return {a["name"]: a["apiUrl"].rsplit("/", 1)[1] for a in sorted(alle, key=lambda a: a["name"].partition("-")[2])
            if re.fullmatch(r"(bilder|neu)-\d{8}-\d{6}-[0-9a-f]{12}\.zip", a["name"])}


def pruefe_bekannt(da, online):
    """Nie etwas überschreiben oder löschen, wenn auf GitHub ein neuerer Stand liegt, der nicht von diesem PC kommt."""
    letzte = list(da)[-1] if da else ""
    if letzte and kern(letzte) not in [kern(n) for n in (online.w["name"], *online.w["angefangen"]) if n]:
        raise Halt(f"Auf GitHub liegt ein Stand, den dieser PC nicht kennt ({letzte}). Bitte erst Claude fragen.")


def laeufe(wurzel):
    return lies_json("gh", "run", "list", "--workflow", "seite.yml", "--event", "workflow_dispatch", "--limit", "20",
                     "--json", "databaseId,displayTitle,status,conclusion", wurzel=wurzel)


def warte_auf_lauf(name, vorher, wurzel, grenze=900, pause=10):
    """-> Nummer des Laufs, der diese Datei veröffentlicht hat."""
    ende, pannen = time.monotonic() + grenze, 0
    while time.monotonic() < ende:
        try:
            meine = [x for x in laeufe(wurzel) if kern(name) in x["displayTitle"] and x["databaseId"] not in vorher]
            pannen = 0
        except Halt:   # ein kurzer Aussetzer im Netz soll nicht gleich abbrechen
            meine, pannen = [], pannen + 1
            if pannen >= 3:
                raise
        if meine and meine[0]["status"] == "completed":
            if meine[0]["conclusion"] == "failure":
                raise Abgelehnt("GitHub hat die Seite nicht veröffentlicht (Prüfung oder Veröffentlichung fehlgeschlagen).", meine[0]["databaseId"])
            if meine[0]["conclusion"] != "success":   # zum Beispiel von einer anderen Veröffentlichung verdrängt
                raise Halt(f"GitHub hat den Lauf abgebrochen ({meine[0]['conclusion']}).")
            return meine[0]["databaseId"]
        time.sleep(pause)
    raise Zeitlimit("Die Veröffentlichung auf GitHub ist nicht fertig geworden.")


def loesche_kopien(wurzel, online):
    """Jeder Lauf hinterlässt einen Tag lang eine Kopie der ganzen Seite. Weg müssen die von früheren und von gescheiterten Läufen."""
    seiten = lies_json("gh", "api", "--paginate", "--slurp", "repos/{owner}/{repo}/actions/artifacts?per_page=100", wurzel=wurzel)
    for k in (k for s in seiten for k in s["artifacts"]):
        lauf = k["workflow_run"]["id"]
        if not k["expired"] and (lauf < online.w["lauf"] or lauf in online.w["kopien_weg"]):
            rufe("gh", "api", "-X", "DELETE", f"repos/{{owner}}/{{repo}}/actions/artifacts/{k['id']}", wurzel=wurzel)
    online.merke(kopien_weg=[])


def raeume_auf(wurzel, online):
    """Löscht auf GitHub alles außer dem jetzigen Stand, damit gelöschte Bilder dort wirklich weg sind."""
    try:
        name, da = online.w["name"], anhaenge(wurzel)
        pruefe_bekannt(da, online)
        vorlaeufig = "neu-" + kern(name)
        if name not in da and vorlaeufig in da:   # die Freigabe in seite.yml hat nicht geklappt
            rufe("gh", "api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/releases/assets/{da[vorlaeufig]}", "-f", f"name={name}", wurzel=wurzel)
            da = anhaenge(wurzel)
        if name not in da:
            raise Halt("Der jetzige Stand fehlt dort.")
        for n in da:
            if n != name:
                rufe("gh", "release", "delete-asset", ANHANG, n, "--yes", wurzel=wurzel)
        if list(anhaenge(wurzel)) != [name]:
            raise Halt("Es liegen noch andere Bilder-Dateien dort.")
        loesche_kopien(wurzel, online)
    except Halt as h:
        print(f"  ACHTUNG: Auf der Webseite stimmt alles, aber alte Bilder liegen vielleicht noch auf GitHub: {h}\n"
              "  Bitte später im Menü noch einmal die 2 wählen, dann wird das nachgeholt.")
        return
    online.merke(aufraeumen=False)


def packe(wurzel, ziel):
    with zipfile.ZipFile(ziel, "w", zipfile.ZIP_STORED) as z:   # JPEG und WebP sind schon gepackt
        for p in webdateien(wurzel):
            z.write(p, p.relative_to(wurzel).as_posix())


def lade_hoch(wurzel, online):
    pruefe_stand(wurzel)
    da, marke = anhaenge(wurzel), fingerabdruck(wurzel)
    pruefe_bekannt(da, online)
    letzte = list(da)[-1] if da else ""
    stand = "Es ist nichts online gegangen."
    try:
        if letzte.endswith(f"-{marke}.zip") and kern(letzte) in [kern(n) for n in online.w["angefangen"]]:
            name = letzte   # beim letzten Mal abgebrochen, aber schon hochgeladen
        else:
            name = f"neu-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{marke}.zip"   # UTC: die Zeitumstellung darf nichts vertauschen
            online.merke(angefangen=[*online.w["angefangen"], name])
            print("  lädt hoch, das kann ein paar Minuten dauern ...", flush=True)
            stand = "Auf der Webseite ist nichts Neues, die Bilder können aber schon auf GitHub liegen."
            with tempfile.TemporaryDirectory() as t:
                packe(wurzel, os.path.join(t, name))
                rufe("gh", "release", "upload", ANHANG, os.path.join(t, name), wurzel=wurzel, zeit=1800)
        bisher = laeufe(wurzel)
        # Nach einem Abbruch kann der alte Lauf noch arbeiten oder schon fertig sein: dann auf ihn warten statt noch einen zu starten
        gilt = {x["databaseId"] for x in bisher if kern(name) in x["displayTitle"] and (x["status"] != "completed" or x["conclusion"] == "success")}
        vorher = {x["databaseId"] for x in bisher} - gilt
        stand = "UNKLAR, ob die Änderung schon online ist. Bitte auf der Webseite nachsehen."
        if not gilt:
            rufe("gh", "workflow", "run", "seite.yml", "--ref", "main", "-f", f"bilder={name}", wurzel=wurzel)
        print("  GitHub prüft und veröffentlicht, das dauert etwa eine Minute ...", flush=True)
        lauf = warte_auf_lauf(name, vorher, wurzel)
        stand = "Die Änderung ist ONLINE, nur das Aufräumen auf GitHub fehlt vielleicht noch."
        online.merke(name="bilder-" + kern(name), angefangen=[], folge=folge(wurzel), lauf=lauf, aufraeumen=True)
        raeume_auf(wurzel, online)
    except Abgelehnt as h:
        rest = "Auf der Webseite bleibt der alte Stand."
        try:
            online.merke(kopien_weg=[*online.w["kopien_weg"], h.lauf])
            rufe("gh", "release", "delete-asset", ANHANG, name, "--yes", wurzel=wurzel)
            loesche_kopien(wurzel, online)
        except (Halt, KeyboardInterrupt) as f:
            rest += f" Die abgelehnten Bilder liegen aber noch auf GitHub ({f or 'abgebrochen'}), das nächste Hochladen räumt sie weg."
        raise Halt(f"{h}\n{rest}\nAuf dem PC ist alles sicher. Bitte Claude fragen.") from None
    except (Halt, OSError, KeyboardInterrupt) as h:
        raise Halt(f"{'Von dir abgebrochen.' if isinstance(h, KeyboardInterrupt) else h}\n{stand}\n"
                   "Auf dem PC ist alles sicher. Mit der 2 im Menü geht es weiter.") from None


# ------------------------------------------------------------------------------------------------
# Ablauf
# ------------------------------------------------------------------------------------------------
def je_galerie(zaehler):
    return ", ".join(f"{g} {n}" for g, n in sorted(zaehler.items()))


def waehle(p, bearbeitet, lager, frage):
    """Zeigt, was ansteht, und fragt, was übernommen werden soll."""
    if p["schon"]:
        print(f"{p['schon']} ausgewählte Bilder sind schon übernommen.")
    if p["bereit"]:
        print(f"{len(p['bereit'])} bearbeitete Bilder sind bereit: {liste([os.path.basename(d) for _, _, d in p['bereit']])}")
    if p["original"]:
        print(f"{len(p['original'])} Bilder ohne bearbeitete Fassung: {liste([os.path.basename(d) for _, _, d in p['original']])}")
    if p["raw"]:
        print(f"{len(p['raw'])} RAW-Bilder warten auf deine Bearbeitung: {liste(p['raw'])}")
    if p["raw"] or p["original"]:
        print(f"  Bearbeiten: aus Lightroom als JPEG mit unverändertem Dateinamen exportieren nach\n  {bearbeitet}")
    for art, text in (("ohne_galerie", "haben keine Galerie und bleiben liegen"),
                      ("fehlt", "sind gerade nicht erreichbar (Laufwerk angeschlossen?)"),
                      ("unklar", "bleiben liegen, weil ihre bearbeitete Fassung zu mehreren ausgewählten Bildern passt oder doppelt da ist")):
        if p[art]:
            print(f"{len(p[art])} Bilder {text}: {liste(p[art])}")
    menschen = personen(p["bereit"] + p["original"], lager)
    if menschen:
        print(f"ACHTUNG, vielleicht Personen zu sehen: {liste(menschen)}\n  Nur veröffentlichen, wenn alle zugestimmt haben.")
    if not p["bereit"] and not p["original"]:
        return []
    moeglich = {"": []}
    if p["bereit"]:
        moeglich["1"] = p["bereit"]
        print("\n  1 = die bearbeiteten übernehmen")
    if p["original"]:
        moeglich["2"] = p["bereit"] + p["original"]
        print("  2 = " + ("alle übernehmen, ohne Bearbeitung das Original" if p["bereit"] else "die Originale unbearbeitet übernehmen"))
    print("  Enter = jetzt nichts übernehmen")
    while (a := frage("Deine Wahl: ").strip()) not in moeglich:
        print("Bitte eine der Zahlen eingeben oder nur Enter drücken.")
    return moeglich[a]


def baue_und_zeige(wurzel, buch, neu, frage, oeffne):
    """Webseite bauen, prüfen, ansehen lassen und nach einem Ja hochladen. neu: Galerien, die sich gerade geändert haben."""
    print("\nDie Webseite wird gebaut ...", flush=True)
    try:
        z = galerien_bauen.bauen(wurzel)
    except galerien_bauen.BauFehler as f:
        raise Halt(f"{f}\nEs ist nichts online gegangen.") from None
    geloescht = [(x["galerie"], n) for x in buch.werte.values() if x.get("geloescht") and not (wurzel / "fotos-quelle" / x["galerie"] / x["name"]).exists()
                 for n in (x["name"].lower(), Path(x["name"]).stem.lower())]
    for w in z.warnungen:   # Beschreibungen gelöschter Bilder, große Dateien und die Titelbilder ohne Quellordner sind bekannt und stören nicht
        if (" KB groß " not in w and f"'{galerien_bauen.TITELBILDER}'" not in w
                and not any(w.startswith(f"{g}: ") and f"'{n}'" in w for g, n in geloescht)):
            print(f"  Hinweis: {w}")
    online = Online(wurzel)
    dazu, weg, sortiert, anders = unterschied(wurzel, online)
    if not anders:
        if online.w["aufraeumen"]:
            print("  räumt alte Bilder auf GitHub weg ...", flush=True)
            raeume_auf(wurzel, online)
        print("Alles ist schon online, es gibt nichts hochzuladen.")
        return
    text = "; ".join(t for t in (dazu and "Neue Fotos: " + je_galerie(dazu), weg and "Entfernt: " + je_galerie(weg),
                                sortiert and "Neue Reihenfolge: " + ", ".join(sortiert)) if t) or "Bilder geändert"
    print(f"\nNoch nicht online: {text}")
    try:
        code, aus, err = starte([sys.executable, "-X", "utf8", str(wurzel / "tools" / "pruefen.py")], wurzel, 180)
    except subprocess.TimeoutExpired:
        code, aus, err = 1, "", "Die Prüfung antwortet nicht."
    if code:
        raise Halt("Die Prüfung der Seite hat Fehler gefunden, es wird nichts hochgeladen:\n"
                   + ("\n".join(x for x in aus.splitlines() if x.startswith("FEHLER"))[:1500] or (err or aus).strip()[-1500:]))
    server, adresse = zeige(wurzel)
    try:
        ziele = sorted(neu or dazu) or [""]
        for g in ziele:
            oeffne(adresse + (f"galerie.html?name={g}" if g else ""))
        print("Die Vorschau öffnet sich im Browser, sie läuft nur auf deinem PC.\n"
              "Gefällt dir ein Bild nicht: hier Enter drücken, dann im Menü die 3.")
        antwort = frage("\nOnline stellen? Dafür ja eintippen, mit Enter bleibt alles nur auf dem PC: ")
    finally:
        server.shutdown()
        server.server_close()
    if antwort.strip().lower() != "ja":
        print("Nichts hochgeladen. Beim nächsten Mal wirst du wieder gefragt.")
        return
    lade_hoch(wurzel, online)
    print("Fertig, die Änderung ist online. Bis der Browser sie zeigt, kann es zehn Minuten dauern.")


def ablauf(ausgabe=fr.AUSGABE, wurzel=WURZEL, frage=input, oeffne=webbrowser.open):
    pruefe_zweig(wurzel)
    bearbeitet = wurzel / "fotos-bearbeitet"
    bearbeitet.mkdir(exist_ok=True)
    if not (wurzel / "fotos-quelle").is_dir():
        raise Halt("Der Ordner fotos-quelle fehlt.")
    buch = Buch(wurzel)
    auswahl = fr.Auswahl(os.path.join(ausgabe, "auswahl.json"))
    neu, fehler = uebernimm(waehle(plane(auswahl.werte, buch, bearbeitet), bearbeitet, fr.Lager(ausgabe), frage), buch, wurzel)
    for f in fehler:
        print(f"  NICHT ÜBERNOMMEN: {f}")
    baue_und_zeige(wurzel, buch, neu, frage, oeffne)
