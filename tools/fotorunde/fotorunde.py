"""Fotorunde: einen Ordner mit Bildern bewerten und im Browser die besten anhaken.

Die Originale werden nur gelesen, nie verschoben, geändert oder gelöscht. Alles bleibt auf dem PC: Die Übersicht läuft
nur unter 127.0.0.1. Vorschauen, Bewertungen und die Auswahl liegen im Ausgabeordner.
    python fotorunde.py [Ordner] [--nur-zaehlen]
"""
import argparse
import ctypes
import hashlib
import io
import json
import os
import re
import secrets
import sys
import threading
import webbrowser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image, ImageOps

import bewertung as fa
import umwandeln as je

PORTFOLIO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fotos-quelle")
# Gespeicherte Auswahl, Vorschaubilder und Bewertungen: nur auf dem PC, steht in .gitignore
AUSGABE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "fotorunde-ausgabe")
KANTE = 1600
MODELL = "ViT-L-14"
VERSION = "1"            # erhöhen, wenn sich Vorschau oder Bewertung ändert: rechnet dann alles neu
MINUTEN = 10             # so nah beieinander aufgenommen gilt als mögliche Serie
AEHNLICH_SERIE = 0.93
AEHNLICH_IMMER = 0.975   # fast dasselbe Bild, auch ohne passende Uhrzeit
MENSCHEN = 0.35
MIN_RAM_GB = 5.0
GALERIEN = {"Landschaft": "landschaft", "Natur und Tiere": "natur-und-tiere", "Makro": "makro",
            "Nacht und Licht": "nacht-und-licht", "Menschen": "menschen-und-portraet"}


# ------------------------------------------------------------------------------------------------
# Bilder finden und lesen
# ------------------------------------------------------------------------------------------------
def finde_bilder(ordner, ausgabe):
    """Alle Bilder samt Unterordnern. Liegt neben einem RAW ein gleichnamiges fertiges Bild, zählt nur das fertige."""
    fertige, raws, verdeckt = [], [], 0
    aus = os.path.normcase(os.path.realpath(ausgabe))
    for wurzel, unter, dateien in os.walk(ordner):
        unter[:] = sorted(u for u in unter if not u.startswith((".", "$")) and not u.lower().endswith(".lrdata")
                          and os.path.normcase(os.path.realpath(os.path.join(wurzel, u))) != aus)
        for d in sorted(dateien):
            endung = os.path.splitext(d)[1].lower()
            if endung in je.BILD_ENDUNGEN and not d.startswith("."):
                (raws if endung in je.RAW_ENDUNGEN else fertige).append(os.path.join(wurzel, d))
    namen = {os.path.normcase(os.path.splitext(p)[0]) for p in fertige}
    for p in raws:
        if os.path.normcase(os.path.splitext(p)[0]) in namen:
            verdeckt += 1
        else:
            fertige.append(p)
    return sorted(fertige), verdeckt


def ist_raw(pfad):
    return os.path.splitext(pfad)[1].lower() in je.RAW_ENDUNGEN


def schluessel(pfad):
    """Ändert sich die Datei, ändert sich der Schlüssel, dann wird sie neu bewertet."""
    s = os.stat(pfad)
    text = f"{VERSION}|{os.path.normcase(os.path.abspath(pfad))}|{s.st_size}|{s.st_mtime_ns}"
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()


def pfad_id(pfad):
    """Für die Auswahl: bleibt gleich, auch wenn die Datei nachbearbeitet wird."""
    return hashlib.sha1(os.path.normcase(os.path.abspath(pfad)).encode("utf-8", "surrogatepass")).hexdigest()


def raw_zeit(pfad):
    """Aufnahmezeit aus dem Kopf der RAW-Datei. Sie steht dort mehrfach als Text (Aufnahme, Digitalisierung), eine
    Bearbeitungszeit nur einmal: Die häufigste zählt, bei Gleichstand die früheste. None, wenn nichts zu finden ist."""
    with open(pfad, "rb") as f:
        kopf = f.read(512 * 1024)
    zeiten = Counter()
    for t in re.findall(rb"(?<!\d)(\d{4}:\d\d:\d\d \d\d:\d\d:\d\d)\0", kopf):
        try:
            zeiten[datetime.strptime(t.decode(), "%Y:%m:%d %H:%M:%S").timestamp()] += 1
        except (ValueError, OSError, OverflowError):
            pass
    return min(zeiten, key=lambda z: (-zeiten[z], z)) if zeiten else None


def lade_raw_vorschau(pfad):
    """Die eingebettete Vorschau genügt zum Aussuchen und ist viel schneller als das Entwickeln."""
    try:
        import rawpy
    except ImportError:
        raise RuntimeError("für RAW und DNG fehlt das Paket rawpy") from None
    with rawpy.imread(pfad) as r:
        try:
            t = r.extract_thumb()
            if t.format == rawpy.ThumbFormat.JPEG:
                im = Image.open(io.BytesIO(t.data))
                im.load()   # jetzt entpacken, damit eine defekte Vorschau hier auffällt und unten entwickelt wird
                gedreht = im.getexif().get(274)
            else:
                im, gedreht = Image.fromarray(t.data), None
            if max(im.size) >= 1000:
                if gedreht:
                    return im
                w = {3: 180, 5: 90, 6: -90}.get(r.sizes.flip)
                if not w:
                    return im
                icc, im = im.info.get("icc_profile"), im.rotate(w, expand=True)
                if icc:
                    im.info["icc_profile"] = icc   # rotate nimmt das Farbprofil nicht mit
                return im
        except (rawpy.LibRawError, OSError, ValueError):
            pass   # keine brauchbare Vorschau in der Datei, dann selbst entwickeln
        return Image.fromarray(r.postprocess(use_camera_wb=True, output_bps=8, half_size=True))


def zeit_aus(exif):
    try:
        text = str(exif.get_ifd(0x8769).get(36867) or exif.get(306) or "")
        return datetime.strptime(text[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except (ValueError, OSError, OverflowError):
        return None


def lade_klein(pfad):
    """-> (kleines sRGB-Bild ohne Metadaten, Aufnahmezeit in Sekunden)."""
    if ist_raw(pfad):
        im = lade_raw_vorschau(pfad)
    else:
        im = Image.open(pfad)
        im.draft("RGB", (KANTE, KANTE))   # JPEG gleich verkleinert dekodieren
    zeit = (raw_zeit(pfad) if ist_raw(pfad) else None) or zeit_aus(im.getexif()) or os.path.getmtime(pfad)
    icc = im.info.get("icc_profile")
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = je.als_srgb(im)
        icc = None
    im.thumbnail((KANTE, KANTE), Image.LANCZOS)
    if icc:
        im.info["icc_profile"] = icc
    return je.als_srgb(im), zeit


# ------------------------------------------------------------------------------------------------
# Bewerten (mit Zwischenstand je Bild, damit ein Abbruch nichts kostet)
# ------------------------------------------------------------------------------------------------
class Lager:
    def __init__(self, ausgabe):
        self.vorschau = os.path.join(ausgabe, "vorschau")
        self.daten = os.path.join(ausgabe, "daten")
        for o in (self.vorschau, self.daten):
            os.makedirs(o, exist_ok=True)

    def bild(self, k):
        return os.path.join(self.vorschau, k + ".jpg")

    def lies(self, k, art):
        try:
            with open(os.path.join(self.daten, f"{k}.{art}.json"), encoding="utf-8") as f:
                werte = json.load(f)
            return werte if isinstance(werte, dict) else None
        except (OSError, ValueError):   # fehlt oder ist beschädigt: neu rechnen
            return None

    def schreibe(self, k, art, werte):
        with fa.sicher_schreiben(os.path.join(self.daten, f"{k}.{art}.json"), encoding="utf-8") as f:
            json.dump(werte, f)


def bereite_vor(pfad, lager):
    """Vorschau und Messwerte eines Bildes. -> Eintrag; bei einem Lesefehler steht der Grund unter 'fehler'."""
    e = {"pfad": pfad, "datei": os.path.basename(pfad), "raw": ist_raw(pfad)}
    try:
        k = e["k"] = schluessel(pfad)
        mess = lager.lies(k, "mess")
        e["neu"] = lager.lies(k, "note") is None
        if mess is None or not os.path.exists(lager.bild(k)):
            im, zeit = lade_klein(pfad)
            mess = dict(fa.messe_bild(im), zeit=zeit)
            with fa.sicher_schreiben(lager.bild(k), "wb") as f:
                im.save(f, "JPEG", quality=85)
            lager.schreibe(k, "mess", mess)
        e.update(mess)
    except OSError as f:
        if f.errno == 28:
            raise SystemExit("ABBRUCH: Kein Platz mehr auf der Festplatte für die Vorschaubilder.") from None
        e["fehler"] = str(f) or type(f).__name__
    except Exception as f:   # ein kaputtes Bild darf die Runde nicht stoppen
        e["fehler"] = str(f) or type(f).__name__
    return e


def freier_speicher_gb():
    if os.name != "nt":
        return None

    class Stand(ctypes.Structure):
        _fields_ = [("laenge", ctypes.c_ulong), ("last", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("ges", "frei", "gesA", "freiA", "gesV", "freiV", "x")]
    s = Stand()
    s.laenge = ctypes.sizeof(Stand)
    return s.frei / 1024 ** 3 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)) else None


def rest_text(start, fertig, alle):
    s = (datetime.now() - start).total_seconds() / max(1, fertig) * (alle - fertig)
    return "unter 1 min" if s < 60 else f"etwa {round(s / 60)} min"


def lies_ein(pfade, lager, was="Bilder"):
    eintraege, start = [], datetime.now()
    # Threads genügen, Pillow rechnet außerhalb der Python-Sperre; wenige, weil große TIFFs viel Speicher brauchen
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        try:
            for n, e in enumerate(pool.map(lambda p: bereite_vor(p, lager), pfade), 1):
                eintraege.append(e)
                if n % 25 == 0 or n == len(pfade):
                    print(f"  {n} von {len(pfade)} {was} gelesen, noch {rest_text(start, n, len(pfade))}", flush=True)
        except BaseException:   # Strg+C oder Platte voll: nicht erst noch alle wartenden Bilder abarbeiten
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return eintraege


def bewerte(eintraege, lager, stapel=16):
    offen = []
    for e in eintraege:
        note = lager.lies(e["k"], "note")
        if note:
            e.update(note)
        else:
            offen.append(e)
    if not offen:
        return
    frei = freier_speicher_gb()
    if frei is not None and frei < MIN_RAM_GB:
        sys.exit(f"ABBRUCH: Nur {frei:.1f} GB Arbeitsspeicher frei, für die Bewertung sollten es {MIN_RAM_GB:.0f} GB sein. "
                 "Bitte große Programme schließen und neu starten, das bisher Gelesene bleibt erhalten.")
    try:
        m = fa.lade_modell(MODELL)
    except ImportError:
        sys.exit("ABBRUCH: Die Bewertung ist noch nicht eingerichtet. Bitte über FOTORUNDE.bat starten.")
    except Exception as f:
        sys.exit(f"ABBRUCH: Das Bewertungsmodell ließ sich nicht laden ({type(f).__name__}: {f}). Beim ersten Mal ist "
                 "Internet nötig. Das bisher Gelesene bleibt erhalten.")
    namen, start = list(fa.GALERIEN), datetime.now()
    for i in range(0, len(offen), stapel):
        teil, felder = [], []
        for e in offen[i:i + stapel]:
            try:
                with Image.open(lager.bild(e["k"])) as im:
                    felder.append(fa.clip_eingabe(im.convert("RGB")))
                teil.append(e)
            except OSError:
                fa.loesche_rest(lager.bild(e["k"]))   # beschädigte eigene Vorschau, entsteht beim nächsten Start neu
                e["fehler"] = "Vorschau beschädigt, bitte noch einmal starten"
        if teil:
            for e, emb, grp, note in zip(teil, *bewerte_teil(m, felder)):
                werte = {"einbettung": [round(float(x), 5) for x in emb], "note": round(float(note), 3),
                         "galerie": namen[int(np.argmax(grp))], "menschen": round(float(grp[namen.index("Menschen")]), 2)}
                lager.schreibe(e["k"], "note", werte)
                e.update(werte)
        fertig = min(i + stapel, len(offen))
        print(f"  {fertig} von {len(offen)} bewertet, noch {rest_text(start, fertig, len(offen))}", flush=True)


def bewerte_teil(m, felder):
    return fa.bewerte_felder(m, np.stack(felder))


# ------------------------------------------------------------------------------------------------
# Ordnen: beste zuerst, Serien zusammenfassen, Bekanntes markieren
# ------------------------------------------------------------------------------------------------
def ordne(eintraege, portfolio):
    if not eintraege:
        return []
    noten = fa.rang([e["note"] for e in eintraege])
    scharf = fa.rang([e["schaerfe_roh"] for e in eintraege])
    for e, n, s in zip(eintraege, noten, scharf):
        e["gesamt"] = round(0.75 * n + 0.25 * s, 1)
        e["unscharf"] = len(eintraege) >= 20 and s < 5
        e["vec"] = np.array(e["einbettung"], np.float32)
    bekannt = np.array([p["einbettung"] for p in portfolio], np.float32) if portfolio else None
    gruppen = []
    for e in sorted(eintraege, key=lambda e: (-e["gesamt"], e["pfad"])):
        e["auf_seite"] = bool(bekannt is not None and (bekannt @ e["vec"]).max() >= AEHNLICH_IMMER)
        for g in gruppen:
            gleich = float(g[0]["vec"] @ e["vec"])
            if gleich >= AEHNLICH_IMMER or (gleich >= AEHNLICH_SERIE and abs(g[0]["zeit"] - e["zeit"]) <= MINUTEN * 60):
                g.append(e)
                break
        else:
            gruppen.append([e])
    return gruppen


# ------------------------------------------------------------------------------------------------
# Auswahl merken und Übersicht zeigen
# ------------------------------------------------------------------------------------------------
class Auswahl:
    """Jeder Haken wird sofort gespeichert, für alle Ordner in einer Datei."""
    def __init__(self, pfad):
        self.pfad, self.sperre, self.werte = pfad, threading.Lock(), {}
        if os.path.exists(pfad):
            try:
                with open(pfad, encoding="utf-8") as f:
                    self.werte = json.load(f)
                if not isinstance(self.werte, dict):
                    raise ValueError
            except (OSError, ValueError):
                sys.exit(f"ABBRUCH: Die gespeicherte Auswahl ist nicht lesbar und wird nicht überschrieben: {pfad}")

    def setze(self, eintrag, gewaehlt, galerie):
        with self.sperre:
            neu = dict(self.werte)
            neu[pfad_id(eintrag["pfad"])] = {"pfad": eintrag["pfad"], "gewaehlt": gewaehlt, "galerie": galerie,
                                             "zeit": eintrag["zeit"]}
            with fa.sicher_schreiben(self.pfad, encoding="utf-8") as f:
                json.dump(neu, f, ensure_ascii=False, indent=1)
            self.werte = neu


def seitendaten(gruppen, auswahl, fehler, loeschen=None):
    """loeschen: Liste [Kennung, Titel] der Galerien, wenn die Übersicht zum Löschen dient statt zum Aussuchen."""
    def karte(e):
        a = auswahl.werte.get(pfad_id(e["pfad"]), {})
        return {"k": e["k"], "datei": e["datei"], "ordner": os.path.basename(os.path.dirname(e["pfad"])), "raw": e["raw"],
                "note": round(e["gesamt"]), "neu": e["neu"], "unscharf": e["unscharf"], "auf_seite": e["auf_seite"],
                "menschen": e["menschen"] >= MENSCHEN, "gewaehlt": bool(a.get("gewaehlt")),
                "galerie": a.get("galerie", GALERIEN.get(e["galerie"], ""))}
    return {"gruppen": [[karte(e) for e in g] for g in gruppen],
            "loeschen": bool(loeschen),
            "galerien": loeschen or [["landschaft", "Landschaft"], ["natur-und-tiere", "Natur und Tiere"], ["makro", "Makro"],
                         ["nacht-und-licht", "Nacht und Licht"], ["menschen-und-portraet", "Menschen und Porträt"],
                         ["", "Ohne Galerie"]],
            "fehler": [f"{e['datei']}: {e['fehler']}" for e in fehler]}


def starte_server(gruppen, auswahl, fehler, lager, loeschen=None, ordne_neu=None):
    """ordne_neu: nimmt {Galerie: [Kennungen]} an; dann zeigt der Server die Seite zum Sortieren."""
    nach_k = {e["k"]: e for g in gruppen for e in g}
    erlaubt = {g for g, _ in loeschen} if loeschen else {*GALERIEN.values(), ""}
    basis = "/" + secrets.token_urlsafe(16)   # andere Webseiten im Browser können die Adresse nicht erraten
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "reihenfolge.html" if ordne_neu else "fotorunde.html"), "rb") as f:
        seite = f.read()

    class Griff(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def antwort(self, code, inhalt=b"", typ="text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", typ)
            self.send_header("Content-Length", str(len(inhalt)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(inhalt)

        def do_GET(self):
            if self.path == basis + "/":
                return self.antwort(200, seite, "text/html; charset=utf-8")
            if self.path == basis + "/daten":
                daten = json.dumps(seitendaten(gruppen, auswahl, fehler, loeschen)).encode()
                return self.antwort(200, daten, "application/json")
            m = re.fullmatch(re.escape(basis) + r"/bild/([0-9a-f]{40})", self.path)
            if m and m[1] in nach_k:
                try:
                    with open(lager.bild(m[1]), "rb") as f:
                        return self.antwort(200, f.read(), "image/jpeg")
                except OSError:
                    pass
            self.antwort(404)

        def do_POST(self):
            try:
                laenge = int(self.headers.get("Content-Length") or 0)
                d = json.loads(self.rfile.read(laenge)) if 0 < laenge < 200000 else {}
                if self.path == basis + "/ende":
                    self.antwort(200)
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                elif self.path == basis + "/ordnung" and ordne_neu:
                    ordne_neu(d)
                    self.antwort(200)
                elif self.path == basis + "/wahl" and not ordne_neu and d["k"] in nach_k and d["galerie"] in erlaubt:
                    auswahl.setze(nach_k[d["k"]], bool(d["gewaehlt"]), d["galerie"])
                    self.antwort(200)
                else:
                    self.antwort(404)
            except (KeyError, TypeError, ValueError):
                self.antwort(400)
            except OSError as e:
                self.antwort(500, f"Nicht gespeichert: {e.strerror}".encode())

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], ConnectionError):   # schnelles Scrollen bricht Bilder ab, das ist normal
                super().handle_error(request, client_address)

    server = Server(("127.0.0.1", 0), Griff)
    return server, f"http://127.0.0.1:{server.server_port}{basis}/"


def frage_ordner():
    try:
        import tkinter
        from tkinter import filedialog
        fenster = tkinter.Tk()
    except Exception:
        sys.exit("ABBRUCH: Das Auswahlfenster ließ sich nicht öffnen. Der Ordner lässt sich auch angeben: "
                 "python fotorunde.py <Ordner>")
    fenster.withdraw()
    fenster.attributes("-topmost", True)
    ordner = filedialog.askdirectory(title="Ordner mit den Bildern wählen", mustexist=True)
    fenster.destroy()
    return ordner


def nur_einmal(ausgabe):
    """Zwei Fenster würden sich gegenseitig die Auswahl überschreiben. Die Sperre endet mit dem Programm, auch bei Absturz."""
    os.makedirs(ausgabe, exist_ok=True)
    f = open(os.path.join(ausgabe, "laeuft.sperre"), "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        sys.exit("ABBRUCH: Die Fotorunde läuft schon in einem anderen Fenster. Bitte dort erst auf „Fertig“ klicken.")
    return f


def liegt_in(ordner, oben):
    ordner, oben = (os.path.normcase(os.path.realpath(p)) for p in (ordner, oben))
    try:
        return os.path.commonpath([ordner, oben]) == oben
    except ValueError:   # verschiedene Laufwerke
        return False


def runde(ordner, ausgabe, portfolio):
    """-> (Gruppen, nicht lesbare Bilder, Lager)"""
    if liegt_in(ordner, ausgabe):
        sys.exit("ABBRUCH: Das ist der Ordner mit den eigenen Vorschaubildern der Fotorunde. Bitte deinen Bilderordner wählen.")
    pfade, verdeckt = finde_bilder(ordner, ausgabe)
    print(f"{len(pfade)} Bilder gefunden." + (f" Bei {verdeckt} RAWs zählt das fertige Bild daneben." if verdeckt else ""))
    if not pfade:
        sys.exit("ABBRUCH: In diesem Ordner liegen keine Bilder.")
    lager = Lager(ausgabe)
    alle = lies_ein(pfade, lager)
    seite = []
    if os.path.isdir(portfolio) and not je.ueberschneiden(ordner, portfolio):
        seite = lies_ein(finde_bilder(portfolio, ausgabe)[0], lager, "Bilder deiner Webseite")
    bewerte([e for e in alle + seite if "fehler" not in e], lager)
    gut = [e for e in alle if "fehler" not in e]
    if not gut:
        sys.exit("ABBRUCH: Kein einziges Bild war lesbar. Erster Grund: " + alle[0]["fehler"])
    return ordne(gut, [e for e in seite if "fehler" not in e]), [e for e in alle if "fehler" in e], lager


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ordner", nargs="?", help="Ordner mit Bildern; ohne Angabe öffnet sich ein Auswahlfenster")
    p.add_argument("--ausgabe", default=AUSGABE)
    p.add_argument("--portfolio", default=PORTFOLIO, help="Bilder, die schon auf der Webseite sind")
    p.add_argument("--nur-zaehlen", action="store_true", help="nur zählen, nichts lesen oder bewerten")
    a = p.parse_args(argv)
    Image.MAX_IMAGE_PIXELS = 10 ** 9   # eigene große Panoramen sind kein Angriff
    ordner = a.ordner or frage_ordner()
    if not ordner:
        sys.exit("Kein Ordner gewählt, es wurde nichts gemacht.")
    if not os.path.isdir(ordner):
        sys.exit(f"ABBRUCH: Diesen Ordner gibt es nicht: {ordner}")
    if a.nur_zaehlen:
        print(f"{len(finde_bilder(ordner, a.ausgabe)[0])} Bilder in {ordner}")
        return
    sperre = nur_einmal(a.ausgabe)
    auswahl = Auswahl(os.path.join(a.ausgabe, "auswahl.json"))   # gleich lesen: ein Fehler soll nicht erst am Ende auffallen
    try:
        gruppen, fehler, lager = runde(ordner, a.ausgabe, a.portfolio)
    except KeyboardInterrupt:
        sys.exit("ABGEBROCHEN: Beim nächsten Start mit demselben Ordner geht es hier weiter.")
    for e in fehler:
        print(f"  NICHT LESBAR: {e['datei']} ({e['fehler']})")
    server, adresse = starte_server(gruppen, auswahl, fehler, lager)
    print(f"Die Übersicht öffnet sich im Browser: {adresse}\nDieses Fenster offen lassen, bis du dort auf „Fertig“ klickst.")
    webbrowser.open(adresse)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    sperre.close()
    hier = {pfad_id(e["pfad"]) for g in gruppen for e in g}
    print(f"Gespeichert: {sum(1 for k, w in auswahl.werte.items() if k in hier and w['gewaehlt'])} Bilder ausgewählt.")


if __name__ == "__main__":
    main()
