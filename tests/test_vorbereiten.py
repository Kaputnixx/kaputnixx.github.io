"""Fotorunde, zweiter Teil: übernehmen, bauen, ansehen, hochladen. Echtes Git mit lokalem Gegenüber, gh ist nachgestellt."""
import contextlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image

HAUPT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAUPT / "tools" / "fotorunde"))
import fotorunde as fr  # noqa: E402
import start  # noqa: E402
import vorbereiten as vb  # noqa: E402


class Vorbereiten(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        self.w, self.aus, self.fotos, self.fern = t / "web", t / "aus", t / "Urlaub", t / "fern.git"
        for o in (self.w / "fotos-quelle" / "landschaft", self.w / "inhalt", self.w / "tools", self.w / "fotos-bearbeitet", self.aus, self.fotos):
            o.mkdir(parents=True)
        (self.w / ".gitignore").write_text("fotos-quelle/\nfotos-bearbeitet/\n/bilder/\n/inhalt/galerien-daten.json\n")
        (self.w / "tools" / "pruefen.py").write_text("print('0 Fehler')\n")
        (self.w / "index.html").write_text("Seite")
        self.jpg(self.w / "fotos-quelle" / "landschaft" / "01.jpg", "green")
        with contextlib.redirect_stdout(io.StringIO()):
            vb.galerien_bauen.bauen(self.w, ausgabe=lambda *a: None)
        self.git("init", "-q", "--bare", "-b", "main", str(self.fern), ort=t)
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        self.git("remote", "add", "origin", str(self.fern))
        self.git("add", ".")
        self.git("commit", "-qm", "Anfang")
        self.git("push", "-qu", "origin", "main")
        self.wahl, self.gh, self.pruefung, self.freigabe = {}, [], "success", True
        self.anhang, self.laeufe, self.kopien = {}, [], [{"id": 5, "expired": False, "workflow_run": {"id": 50}}]
        self.stoerung = {}   # "upload"/"list"/"run"/"view"/"delete-asset"/"api" -> Ausnahme oder (Exit-Code, Ausgabe, Fehlertext)
        echt = vb.starte

        def starte(b, wurzel, zeit):
            return self.github(*b[1:]) if b[0] == "gh" else echt(b, wurzel, zeit)
        for p in (mock.patch.object(vb, "starte", starte), mock.patch.object(vb.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def github(self, *b):
        """GitHub im Kleinen: Release mit Anhängen, Abläufe, einen Tag alte Kopien der Seite."""
        self.gh.append(b)
        s = self.stoerung.get(b[0] if b[0] == "api" else b[1])
        if isinstance(s, tuple):
            return s
        if s:
            raise s
        aus = ""
        if b[:2] == ("release", "view"):
            aus = json.dumps({"assets": [{"name": n, "apiUrl": f"https://api/assets/{list(self.anhang).index(n)}"} for n in self.anhang]})
        elif b[:2] == ("release", "upload"):
            with zipfile.ZipFile(b[3]) as z:
                self.anhang[os.path.basename(b[3])] = z.namelist()
        elif b[:2] == ("release", "delete-asset"):
            del self.anhang[b[3]]
        elif b[:2] == ("workflow", "run"):
            name = b[-1].removeprefix("bilder=")
            self.assertIn(name, self.anhang)
            self.laeufe.insert(0, {"databaseId": 100 + len(self.laeufe), "displayTitle": "Seite veröffentlichen " + name,
                                   "status": "queued", "conclusion": ""})
            self.kopien.append({"id": 6 + len(self.laeufe), "expired": False, "workflow_run": {"id": self.laeufe[0]["databaseId"]}})
        elif b[:2] == ("run", "list"):
            aus = json.dumps(self.laeufe)
            if self.laeufe and self.laeufe[0]["status"] == "queued":   # beim nächsten Nachsehen fertig
                self.laeufe[0].update(status="completed", conclusion=self.pruefung)
                n = self.laeufe[0]["displayTitle"].split()[-1]
                if self.pruefung == "success" and self.freigabe and n.startswith("neu-"):   # der letzte Schritt in seite.yml
                    self.anhang["bilder-" + n[4:]] = self.anhang.pop(n)
        elif b[0] == "api" and "PATCH" in b:
            self.anhang[b[-1].removeprefix("name=")] = self.anhang.pop(list(self.anhang)[int(b[3].rsplit("/", 1)[1])])
        elif b[0] == "api" and "DELETE" in b:
            self.kopien = [k for k in self.kopien if k["id"] != int(b[-1].rsplit("/", 1)[1])]
        elif b[0] == "api":
            self.assertIn("--paginate", b)
            aus = json.dumps([{"artifacts": self.kopien[:1]}, {"artifacts": self.kopien[1:]}])   # zwei Seiten
        else:
            raise AssertionError(b)
        return 0, aus, ""

    def oben(self):
        """Inhalt der einzigen Bilder-Datei auf GitHub."""
        self.assertEqual(len(self.anhang), 1, self.anhang)
        return next(iter(self.anhang.values()))

    def git(self, *a, ort=None):
        return subprocess.run(["git", *a], cwd=ort or self.w, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

    def jpg(self, pfad, farbe, **k):
        pfad.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (900, 600), farbe).save(pfad, **k)
        return pfad

    def waehle(self, pfad, galerie="landschaft", gewaehlt=True):
        self.wahl[fr.pfad_id(str(pfad))] = {"pfad": str(pfad), "gewaehlt": gewaehlt, "galerie": galerie, "zeit": 0}
        (self.aus / "auswahl.json").write_text(json.dumps(self.wahl), encoding="utf-8")

    def lauf(self, *antworten):
        a, self.seiten, text = list(antworten), [], io.StringIO()
        with contextlib.redirect_stdout(text):
            try:
                vb.ablauf(str(self.aus), self.w, lambda t: a.pop(0), self.seiten.append)
            finally:
                self.text = text.getvalue()
        self.assertEqual(a, [], self.text)

    def quelle(self, g="landschaft"):
        return sorted(p.name for p in (self.w / "fotos-quelle" / g).glob("*.jpg"))

    def test_ganzer_weg_bis_online(self):
        a = self.jpg(self.fotos / "A.jpg", "red")
        ex = Image.Exif()
        ex[271] = "GeheimeKamera"
        self.jpg(self.w / "fotos-bearbeitet" / "A.JPG", "blue", exif=ex)
        self.waehle(a)
        self.waehle(self.jpg(self.fotos / "nein.jpg", "red"), gewaehlt=False)
        vorher = a.read_bytes()
        self.lauf("1", "ja")
        self.assertEqual(self.quelle(), ["01.jpg", "02.jpg"])
        self.assertGreater(Image.open(self.w / "fotos-quelle" / "landschaft" / "02.jpg").getpixel((5, 5))[2], 200)   # die bearbeitete
        self.assertNotIn(b"GeheimeKamera", (self.w / "fotos-quelle" / "landschaft" / "02.jpg").read_bytes())
        self.assertEqual(a.read_bytes(), vorher)
        self.assertIn("bilder/landschaft/02-640.webp", self.oben())
        self.assertIn("inhalt/galerien-daten.json", self.oben())
        self.assertEqual([o for o in self.oben() if not o.startswith(("bilder/", "inhalt/galerien-daten"))], [])
        self.assertIn("Neue Fotos: landschaft 2", self.text)   # auch 01, vorher war noch nie etwas online
        self.assertEqual((self.git("branch", "--show-current"), self.git("status", "--porcelain")), ("main", ""))
        self.assertEqual(self.git("rev-list", "--count", "--all"), "1")   # im Verlauf kommt nie ein Bild an
        self.assertEqual([k["workflow_run"]["id"] for k in self.kopien], [100])
        self.gh.clear()
        self.lauf()   # noch einmal: nichts doppelt
        self.assertIn("1 ausgewählte Bilder sind schon übernommen", self.text)
        self.assertEqual((self.quelle(), self.gh), (["01.jpg", "02.jpg"], []))

    def test_ohne_ja_geht_nichts_hoch_und_es_wird_wieder_gefragt(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "")
        self.lauf("j")
        self.assertEqual(self.gh, [])
        self.lauf("ja")
        self.assertEqual(len(self.anhang), 1)

    def test_rote_pruefung_geht_nicht_online(self):
        self.drei_bilder_online()
        alt = list(self.anhang)
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.pruefung = "failure"
        with self.assertRaisesRegex(vb.Halt, "(?s)nicht veröffentlicht.*alte Stand"):
            self.lauf("2", "ja")
        self.assertEqual(list(self.anhang), alt)   # sonst nähme die nächste Veröffentlichung die abgelehnte Datei
        self.assertEqual([k["workflow_run"]["id"] for k in self.kopien], [100])   # auch die Kopie des gescheiterten Laufs ist weg
        self.pruefung = "success"
        self.lauf("ja")   # nie "alles ist schon online" behaupten
        self.assertIn("bilder/landschaft/04-640.jpg", self.oben())

    def hochladen_mit(self, **stoerung):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.stoerung = stoerung
        with self.assertRaises(vb.Halt) as h:
            self.lauf("2", "ja")
        self.stoerung = {}
        return str(h.exception)

    def test_upload_scheitert(self):
        self.assertRegex(self.hochladen_mit(upload=(1, "", "kein Netz")), "(?s)kein Netz.*Webseite ist nichts Neues")
        self.lauf("ja")
        self.assertEqual(len(self.anhang), 1)

    def test_abbruch_nach_dem_start_geht_ohne_neuen_upload_weiter(self):
        echt = vb.warte_auf_lauf
        with mock.patch.object(vb, "warte_auf_lauf", side_effect=KeyboardInterrupt):
            self.assertRegex(self.hochladen_mit(), "(?s)Von dir abgebrochen.*UNKLAR.*Mit der 2")
        self.assertIs(vb.warte_auf_lauf, echt)
        self.lauf("ja")
        self.assertEqual([sum(b[:2] == x for b in self.gh) for x in (("release", "upload"), ("workflow", "run"))], [1, 1])
        self.assertIn("Fertig", self.text)

    def test_abbruch_und_dann_andere_bilder(self):
        with mock.patch.object(vb, "warte_auf_lauf", side_effect=KeyboardInterrupt):
            self.hochladen_mit()
        self.waehle(self.jpg(self.fotos / "B.jpg", "blue"))
        with mock.patch.object(vb, "datetime") as d:   # die Namen sind sekundengenau
            d.now.return_value = datetime(2099, 1, 1)
            self.lauf("2", "ja")
        self.assertIn("bilder/landschaft/03-640.jpg", self.oben())

    def test_kurzer_aussetzer_beim_warten(self):
        echt, n = self.github, []

        def wackelt(*b):
            n.append(b)
            return (1, "", "HTTP 502") if b[:2] == ("run", "list") and sum(x[:2] == b[:2] for x in n) in (2, 3) else echt(*b)
        self.github = wackelt
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "ja")
        self.assertIn("Fertig", self.text)

    def test_lauf_wird_nie_fertig(self):
        with mock.patch.object(vb.time, "monotonic", side_effect=[0, 1, 9999]), self.assertRaisesRegex(vb.Zeitlimit, "nicht fertig"):
            vb.warte_auf_lauf("neu-x", set(), self.w)

    def test_unbekannter_stand_auf_github_wird_nie_ueberschrieben(self):
        self.anhang["bilder-20990101-000000-abcdefabcdef.zip"] = []
        self.assertIn("nicht kennt", self.hochladen_mit())
        self.assertEqual(len(self.anhang), 1)

    def test_verdraengter_lauf_loescht_nichts(self):
        self.pruefung = "cancelled"
        self.assertRegex(self.hochladen_mit(), "(?s)abgebrochen.*UNKLAR")
        self.assertTrue(list(self.anhang)[0].startswith("neu-"))   # andere Veröffentlichungen nehmen sie nicht
        self.pruefung = "success"
        self.lauf("ja")
        self.assertEqual(sum(b[:2] == ("release", "upload") for b in self.gh), 1)
        self.assertTrue(list(self.anhang)[0].startswith("bilder-"))

    def test_freigabe_wird_nachgeholt(self):
        self.freigabe = False
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "ja")
        self.assertIn("bilder/landschaft/02-640.jpg", self.oben())
        self.assertTrue(list(self.anhang)[0].startswith("bilder-"))
        self.assertNotIn("ACHTUNG", self.text)

    def test_strg_c_beim_aufraeumen_sagt_dass_es_online_ist(self):
        self.drei_bilder_online()
        self.stoerung = {"delete-asset": KeyboardInterrupt()}
        with self.assertRaises(vb.Halt) as h:
            self.loesche(["landschaft/02.jpg"], "ja", "ja")
        self.assertIn("ONLINE", str(h.exception))
        self.assertNotIn("nichts online", str(h.exception))
        self.stoerung = {}
        self.lauf()
        self.assertNotIn("landschaft/02-", " ".join(self.oben()))

    def test_aufraeumen_laesst_fremden_neueren_stand_stehen(self):
        self.drei_bilder_online()
        o = vb.Online(self.w)
        o.merke(aufraeumen=True)
        self.anhang["bilder-20990101-000000-abcdefabcdef.zip"] = []
        self.anhang["notiz.txt"] = []
        self.lauf()
        self.assertIn("nicht kennt", self.text)
        self.assertEqual(len(self.anhang), 3)

    def test_leere_galerie_laesst_keine_webbilder_zurueck(self):
        self.jpg(self.w / "fotos-quelle" / "makro" / "01.jpg", "red")
        self.lauf("")
        self.git("commit", "-qam", "Galerie Makro")   # neue Galerie steht jetzt in galerien.json
        self.git("push", "-q")
        self.lauf("ja")
        self.assertIn("bilder/makro/01-640.jpg", self.oben())
        (self.w / "fotos-quelle" / "makro" / "01.jpg").unlink()
        self.lauf("ja")
        self.assertNotIn("bilder/makro/", " ".join(self.oben()))

    def test_aufraeumen_wird_nachgeholt(self):
        self.drei_bilder_online()
        self.stoerung = {"delete-asset": (1, "", "HTTP 500")}
        self.loesche(["landschaft/02.jpg"], "ja", "ja")
        self.assertIn("ACHTUNG", self.text)
        self.assertEqual(len(self.anhang), 2)
        self.stoerung = {}
        self.lauf()
        self.assertNotIn("landschaft/02-", " ".join(self.oben()))
        self.assertIn("schon online", self.text)

    def test_vorgemerkte_fremde_dateien_kommen_nie_mit(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        for n in ("bilder-backup/privat.jpg", "inhalt/galerien.json.bak", "Übung.txt"):
            (self.w / n).parent.mkdir(exist_ok=True)
            (self.w / n).write_text("x")
            self.git("add", n)
            with self.assertRaisesRegex(vb.Halt, n):
                self.lauf(*(["2"] if len(self.quelle()) == 1 else []), "ja")
            self.git("rm", "-qf", n)
        self.git("mv", "index.html", "umbenannt.html")
        with self.assertRaisesRegex(vb.Halt, "umbenannt.html"):
            self.lauf("ja")
        self.assertEqual(self.gh, [])

    def test_zeitlimit_wartet_nicht_auf_unterprozesse(self):
        kind = "import subprocess,sys; subprocess.run([sys.executable,'-c','import time; time.sleep(20)'])"
        t = time.monotonic()
        with self.assertRaises(vb.Zeitlimit):
            vb.rufe(sys.executable, "-c", kind, wurzel=self.w, zeit=2)
        self.assertLess(time.monotonic() - t, 10)

    def test_ein_export_fuer_zwei_auswahlen_bleibt_liegen(self):
        b = self.w / "fotos-bearbeitet"
        self.waehle(self.fotos / "IMG_1.CR3")
        self.waehle(self.jpg(self.fotos / "IMG_1-bearbeitet.tif", "red"))
        self.waehle(self.fotos / "a" / "IMG_2.CR3", galerie="")
        self.waehle(self.fotos / "b" / "IMG_2.CR3")
        self.jpg(b / "IMG_1-bearbeitet.jpg", "blue")
        self.jpg(b / "IMG_2.jpg", "blue")
        p = vb.plane(self.wahl, vb.Buch(self.w), b)
        self.assertEqual((p["bereit"], sorted(p["unklar"])), ([], ["IMG_1-bearbeitet.tif", "IMG_1.CR3", "IMG_2.CR3"]))

    def test_graues_farbprofil_wird_umgerechnet(self):
        def marke(sig, inhalt):
            return sig, inhalt + b"\0" * (-len(inhalt) % 4)
        xyz = struct.pack(">4s4x3i", b"XYZ ", 63190, 65536, 54061)
        marken = [marke(b"desc", struct.pack(">4s4xI", b"desc", 5) + b"Grau\0" + b"\0" * 78), marke(b"wtpt", xyz),
                  marke(b"cprt", b"text\0\0\0\0frei\0"), marke(b"kTRC", struct.pack(">4s4xIH", b"curv", 1, 256))]   # Gamma 1,0
        kopf, daten, ab = struct.pack(">I", len(marken)), b"", 132 + 12 * len(marken)
        for sig, inhalt in marken:
            kopf += struct.pack(">4sII", sig, ab + len(daten), len(inhalt))
            daten += inhalt
        rest = kopf + daten
        profil = (struct.pack(">I4sI4s4s4s12x4s", 128 + len(rest), b"\0\0\0\0", 0x02100000, b"mntr", b"GRAY", b"XYZ ", b"acsp")
                  + b"\0" * 28 + struct.pack(">3i", 63190, 65536, 54061) + b"\0" * 48 + rest)
        q, z = self.fotos / "grau.tif", self.fotos / "grau.jpg"
        Image.new("L", (60, 60), 55).save(q, icc_profile=profil)
        with contextlib.redirect_stdout(io.StringIO()) as t:
            vb.je.wandle(str(q), str(z))
        self.assertEqual(t.getvalue(), "")
        self.assertAlmostEqual(Image.open(z).getpixel((9, 9))[0], 127, delta=4)   # lineares 55 ist in sRGB etwa 127

    def test_fremde_aenderung_oder_alter_stand_stoppt(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        (self.w / "index.html").write_text("angefangen")
        with self.assertRaisesRegex(vb.Halt, "index.html"):
            self.lauf("2", "ja")
        self.git("checkout", "-q", "index.html")
        self.git("push", "-q", "origin", self.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "neuer") + ":main")
        with self.assertRaisesRegex(vb.Halt, "verschieden"):
            self.lauf("ja")
        self.assertEqual(self.gh, [])

    def test_seitenpruefung_mit_fehler_fragt_gar_nicht_erst(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        (self.w / "tools" / "pruefen.py").write_text("print('FEHLER   kaputt'); raise SystemExit(1)")
        with self.assertRaisesRegex(vb.Halt, "kaputt"):
            self.lauf("2")

    def test_aufteilung(self):
        self.waehle(self.fotos / "R.CR3")
        self.waehle(self.fotos / "weg.jpg")
        self.waehle(self.jpg(self.fotos / "ohne.jpg", "red"), galerie="")
        self.waehle(self.jpg(self.fotos / "x" / "doppelt.jpg", "red"))
        self.waehle(self.jpg(self.fotos / "y" / "doppelt.jpg", "red"))
        self.waehle(self.jpg(self.fotos / "x" / "zwei.jpg", "red"))
        self.waehle(self.jpg(self.fotos / "y" / "zwei.jpg", "blue"))
        self.waehle(self.jpg(self.fotos / "ps.jpg", "red"))
        b = self.w / "fotos-bearbeitet"
        for n in ("doppelt.jpg", "ps-Bearbeitet.jpg", "ps10.jpg"):
            self.jpg(b / n, "blue")
        p = vb.plane(self.wahl, vb.Buch(self.w), b)
        namen = {k: [os.path.basename(x[2]) if isinstance(x, tuple) else x for x in v] for k, v in p.items() if k != "schon"}
        self.assertEqual(namen, {"bereit": ["ps-Bearbeitet.jpg"], "original": ["zwei.jpg", "zwei.jpg"], "raw": ["R.CR3"],
                                 "ohne_galerie": ["ohne.jpg"], "fehlt": ["weg.jpg"], "unklar": ["doppelt.jpg", "doppelt.jpg"]})

    def test_benutzter_export_gilt_nicht_fuer_gleichnamiges_neues_bild(self):
        self.waehle(self.fotos / "alt" / "IMG_1.CR3")
        self.jpg(self.w / "fotos-bearbeitet" / "IMG_1.jpg", "blue")
        self.lauf("1", "")
        self.waehle(self.fotos / "neu" / "IMG_1.CR3")
        p = vb.plane(self.wahl, vb.Buch(self.w), self.w / "fotos-bearbeitet")
        self.assertEqual((p["bereit"], p["raw"], p["schon"]), ([], ["IMG_1.CR3"], 1))

    def test_nummer_wird_nie_wieder_vergeben(self):
        (self.w / "fotos-quelle" / "landschaft" / "alt.txt").write_text("07.jpg: Ein See\n", encoding="utf-8")
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "")
        self.assertEqual(self.quelle(), ["01.jpg", "08.jpg"])
        (self.w / "fotos-quelle" / "landschaft" / "08.jpg").unlink()   # gefällt doch nicht
        self.waehle(self.jpg(self.fotos / "B.jpg", "red"))
        self.lauf("2", "")
        self.assertEqual(self.quelle(), ["01.jpg", "09.jpg"])
        self.assertIn("schon übernommen", self.text)

    def test_kaputtes_bild_haelt_die_anderen_nicht_auf(self):
        (self.fotos / "k.jpg").write_bytes(b"kein Bild")
        self.waehle(self.fotos / "k.jpg")
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "")
        self.assertIn("NICHT ÜBERNOMMEN: k.jpg", self.text)
        self.assertEqual(self.quelle(), ["01.jpg", "02.jpg"])
        self.assertEqual(len(vb.Buch(self.w).werte), 1)

    def test_abbruch_mitten_im_uebernehmen(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        for nachher in (False, True):   # vor bzw. nach dem Speichern des Bildes
            echt = vb.je.wandle

            def bruch(q, z):
                if nachher:
                    echt(q, z)
                raise KeyboardInterrupt
            with mock.patch.object(vb.je, "wandle", bruch), self.assertRaises(KeyboardInterrupt):
                self.lauf("2")
            self.assertEqual(len(vb.Buch(self.w).werte), int(nachher))
        self.lauf("")
        self.assertEqual(self.quelle(), ["01.jpg", "02.jpg"])

    def test_personen_werden_genannt(self):
        a = self.jpg(self.fotos / "A.jpg", "red")
        fr.Lager(str(self.aus)).schreibe(fr.schluessel(str(a)), "note", {"menschen": 0.9})
        self.waehle(a)
        self.lauf("falsch", "", "")
        self.assertRegex(self.text, "Personen zu sehen: A.jpg")
        self.assertEqual(self.quelle(), ["01.jpg"])

    def test_vorschau_liefert_die_seite(self):
        server, adresse = vb.zeige(self.w)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.w / "a.js").write_text("1")
        with urllib.request.urlopen(adresse + "a.js", timeout=5) as r:
            self.assertEqual((r.headers["Content-Type"], r.headers["Cache-Control"]), ("text/javascript", "no-store"))

    def loesche(self, haken, *antworten, papierkorb=True, stoere=None, grund=""):
        """Hakt im "Browser" die genannten Bilder an und klickt auf Fertig."""
        a, self.weg, text = list(antworten), [], io.StringIO()

        def post(url, **d):
            urllib.request.urlopen(url, json.dumps(d).encode(), timeout=5).close()

        def browser(url):
            if "galerie.html" in url:
                return

            def klick():
                with urllib.request.urlopen(url + "daten", timeout=5) as r:
                    self.seite = json.load(r)
                for (b,) in self.seite["gruppen"]:
                    urllib.request.urlopen(url + "bild/" + b["k"], timeout=5).close()
                    if f"{b['galerie']}/{b['datei']}" in haken:
                        post(url + "wahl", k=b["k"], gewaehlt=True, galerie=b["galerie"])
                post(url + "ende")
            threading.Thread(target=klick, daemon=True).start()

        def weg(p):
            if stoere:
                stoere(p)
            self.weg.append(os.path.basename(p))
            if papierkorb:
                os.remove(p)
            return papierkorb
        with contextlib.redirect_stdout(text):
            try:
                vb.loesche(self.w, lambda t: a.pop(0), browser, weg, lambda o: grund)
            finally:
                self.text = text.getvalue()
        self.assertEqual(a, [], self.text)

    def drei_bilder_online(self):
        for n in ("02.jpg", "03.jpg"):
            self.jpg(self.w / "fotos-quelle" / "landschaft" / n, "red")
        (self.w / "fotos-quelle" / "landschaft" / "alt.txt").write_text("02.jpg: Ein See\n", encoding="utf-8")
        self.lauf("ja")
        self.gh.clear()
        self.kopien = [k for k in self.kopien if k["workflow_run"]["id"] >= 100]

    def test_loeschen_bis_online_und_nummer_bleibt_vergeben(self):
        self.drei_bilder_online()
        self.loesche(["landschaft/02.jpg", "landschaft/03.jpg"], "ja", "ja")
        self.assertTrue(self.seite["loeschen"])
        self.assertEqual((self.weg, self.quelle()), (["02.jpg", "03.jpg"], ["01.jpg"]))
        self.assertIn("landschaft/01-", " ".join(self.oben()))
        self.assertNotIn("landschaft/02-", " ".join(self.oben()))
        self.assertIn("Entfernt: landschaft 2", self.text)
        self.assertEqual(len(self.kopien), 1)   # die ältere Kopie der Seite enthielt die Bilder noch
        self.assertNotIn("keine solche Datei", self.text)
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "")
        self.assertEqual(self.quelle(), ["01.jpg", "04.jpg"])

    def test_loeschen_ohne_ja_laesst_alles_stehen(self):
        self.drei_bilder_online()
        stand = dict(self.anhang)
        self.loesche(["landschaft/02.jpg"], "")
        self.loesche([])
        self.assertEqual((self.weg, self.quelle()), ([], ["01.jpg", "02.jpg", "03.jpg"]))
        self.loesche(["landschaft/02.jpg"], "ja", "")   # gelöscht, aber noch nicht online
        self.assertEqual((self.gh, self.anhang), ([], stand))

    def test_letztes_bild_einer_galerie_und_gesperrte_datei(self):
        with self.assertRaisesRegex(vb.Halt, "nichts gelöscht"):
            self.loesche(["landschaft/01.jpg"])
        self.assertEqual(self.weg, [])
        self.drei_bilder_online()
        with self.assertRaisesRegex(vb.Halt, "unverändert"):
            self.loesche(["landschaft/02.jpg"], "ja", papierkorb=False)
        self.assertEqual(self.quelle(), ["01.jpg", "02.jpg", "03.jpg"])

    def test_ohne_papierkorb_wird_nichts_geloescht(self):
        self.drei_bilder_online()
        with self.assertRaisesRegex(vb.Halt, "(?s)kein Papierkorb.*nichts gelöscht"):
            self.loesche(["landschaft/02.jpg"], grund="kein Papierkorb.")
        self.assertEqual((self.weg, len(self.quelle())), ([], 3))

    @unittest.skipUnless(os.name == "nt", "nur Windows hat diesen Papierkorb")
    def test_papierkorb_wird_erkannt(self):
        import winreg
        self.assertEqual(vb.papierkorb_fehlt("Z:\\gibt\\es\\nicht"), "Dieses Laufwerk hat keinen Papierkorb.")
        for wert, erwartet in ((0, ""), (1, "Der Papierkorb ist in Windows ausgeschaltet.")):
            with mock.patch.object(winreg, "OpenKey"), mock.patch.object(winreg, "QueryValueEx", return_value=(wert, 4)):
                self.assertEqual(vb.papierkorb_fehlt("C:\\"), erwartet)

    def test_strg_c_beim_loeschen_nennt_den_stand(self):
        self.drei_bilder_online()

        def stoere(p):
            if p.endswith("03.jpg"):
                raise KeyboardInterrupt
        with self.assertRaisesRegex(vb.Halt, "(?s)Im Papierkorb: landschaft/02.jpg. Noch da: landschaft/03.jpg.*nichts online"):
            self.loesche(["landschaft/02.jpg", "landschaft/03.jpg"], "ja", stoere=stoere)

    def test_baufehler_nach_dem_loeschen_nennt_den_stand(self):
        self.drei_bilder_online()
        with mock.patch.object(vb.galerien_bauen, "bauen", side_effect=vb.galerien_bauen.BauFehler("kaputt")), \
                self.assertRaisesRegex(vb.Halt, "(?s)kaputt.*nichts online.*1 gelöschten Bilder liegen im Papierkorb"):
            self.loesche(["landschaft/02.jpg"], "ja")

    def test_warnung_bleibt_wenn_die_datei_nicht_geloescht_wurde(self):
        self.drei_bilder_online()
        with self.assertRaises(vb.Halt):
            self.loesche(["landschaft/02.jpg"], "ja", papierkorb=False)
        z = vb.galerien_bauen.Zusammenfassung()
        z.warnungen.append("landschaft: '02.jpg' ist auffällig")
        with mock.patch.object(vb.galerien_bauen, "bauen", return_value=z):
            self.lauf()
        self.assertIn("auffällig", self.text)

    def test_nebenbei_geloeschtes_bild_leert_die_galerie_nicht(self):
        self.drei_bilder_online()
        echt = vb.sammle

        def sammle(w):
            e = echt(w)
            (w / "fotos-quelle" / "landschaft" / "03.jpg").unlink()   # im Explorer gelöscht, während die Übersicht offen ist
            return e
        with mock.patch.object(vb, "sammle", sammle), self.assertRaisesRegex(vb.Halt, "kein Bild übrig"):
            self.loesche(["landschaft/01.jpg", "landschaft/02.jpg", "landschaft/03.jpg"])
        self.assertEqual(self.weg, [])

    def ordne(self, folge, *antworten, murks=None):
        a, text = list(antworten), io.StringIO()

        def post(url, d):
            urllib.request.urlopen(url, json.dumps(d).encode(), timeout=5).close()

        def browser(url):
            if "galerie.html" in url:
                return

            def klick():
                try:
                    with urllib.request.urlopen(url, timeout=5) as r:
                        self.assertIn("Reihenfolge", r.read().decode())
                    with urllib.request.urlopen(url + "daten", timeout=5) as r:
                        k = {b["datei"]: b["k"] for g in json.load(r)["gruppen"] for b in g}
                    if murks is not None:
                        with self.assertRaises(urllib.error.HTTPError):
                            post(url + "ordnung", murks)
                    post(url + "ordnung", {"landschaft": [k[n] for n in folge]})
                finally:
                    post(url + "ende", {})
            threading.Thread(target=klick, daemon=True).start()
        with contextlib.redirect_stdout(text):
            try:
                vb.ordne(self.w, lambda t: a.pop(0), browser)
            finally:
                self.text = text.getvalue()
        self.assertEqual(a, [], self.text)

    def ids(self):
        return vb.folge(self.w)["landschaft"]

    def test_reihenfolge_aendern_bis_online(self):
        self.drei_bilder_online()
        self.ordne(["01.jpg", "02.jpg", "03.jpg"])
        self.assertIn("Nichts verschoben", self.text)
        self.ordne(["03.jpg", "01.jpg", "02.jpg"], "ja", murks={"landschaft": ["x"]})
        self.assertIn("Neue Reihenfolge: landschaft", self.text)
        self.assertEqual((self.ids(), self.quelle()), (["03", "01", "02"], ["01.jpg", "02.jpg", "03.jpg"]))
        self.assertEqual(len(self.anhang), 1)
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        self.lauf("2", "")   # neue Bilder kommen ans Ende
        self.assertEqual(self.ids(), ["03", "01", "02", "04"])
        self.loesche(["landschaft/01.jpg"], "ja", "ja")
        self.assertEqual(self.ids(), ["03", "02", "04"])

    def test_kaputte_reihenfolge_wird_genannt(self):
        (self.w / "fotos-quelle" / "_reihenfolge.json").write_text('{"landschaft": "01.jpg"}')
        with self.assertRaisesRegex(vb.Halt, "_reihenfolge.json"):
            self.lauf()

    def test_abgestuerzte_seitenpruefung_zeigt_den_grund(self):
        self.waehle(self.jpg(self.fotos / "A.jpg", "red"))
        (self.w / "tools" / "pruefen.py").write_text("raise RuntimeError('Absturz')")
        with self.assertRaisesRegex(vb.Halt, "Absturz"):
            self.lauf("2")

    def test_menue_faengt_abbrueche_ab(self):
        antworten = ["x", "1", "2", ""]
        with mock.patch.object(start.fotorunde, "main", side_effect=SystemExit("Kein Ordner")), \
                mock.patch.object(start.fotorunde, "AUSGABE", str(self.aus)), \
                mock.patch.object(start.vorbereiten, "ablauf", side_effect=vb.Halt("steht")), \
                contextlib.redirect_stdout(io.StringIO()) as t:
            start.main(lambda s: antworten.pop(0))
        self.assertIn("Kein Ordner", t.getvalue())
        self.assertIn("ABBRUCH: steht", t.getvalue())


if __name__ == "__main__":
    unittest.main()
