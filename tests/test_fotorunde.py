"""Fotorunde mit künstlichen Bildern und einem Ersatz für das Bewertungsmodell."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from unittest import mock

import numpy as np
from PIL import Image

HAUPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(HAUPT, "tools", "fotorunde"))
import bewertung as fa  # noqa: E402
import fotorunde as fr  # noqa: E402


def lies(pfad):
    with open(pfad, "rb") as f:
        return f.read()


def bewertung(m, felder):
    """Ersatzmodell: Einbettung aus den Farben, Note aus der Helligkeit, Galerie immer Landschaft."""
    f = felder.reshape(len(felder), -1, 3).mean(axis=1).astype(np.float32) + 1
    grp = np.zeros((len(f), len(fa.GALERIEN)), np.float32)
    grp[:, 0] = 1
    return f / np.linalg.norm(f, axis=1, keepdims=True), grp, f.sum(axis=1)


class Runde(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.q, self.aus, self.web = (os.path.join(tmp.name, n) for n in ("Urlaub Ä", "aus", "web"))
        os.makedirs(os.path.join(self.q, "Tag 2"))
        os.makedirs(self.web)
        for p in (mock.patch.object(fa, "lade_modell", self.lade), mock.patch.object(fa, "bewerte_felder", bewertung),
                  mock.patch.object(fr, "freier_speicher_gb", lambda: 20.0)):
            p.start()
            self.addCleanup(p.stop)
        self.geladen = 0

    def lade(self, name):
        self.geladen += 1

    def bild(self, name, farbe, zeit=None, ordner=None, groesse=(300, 200), **k):
        pfad = os.path.join(ordner or self.q, name)
        im = Image.new("RGB", groesse, farbe)
        if zeit:
            ex = Image.Exif()
            ex[306] = zeit
            k["exif"] = ex
        im.save(pfad, **k)
        return pfad

    def runde(self):
        self.text = io.StringIO()
        with contextlib.redirect_stdout(self.text):
            return fr.runde(self.q, self.aus, self.web)

    def test_originale_bleiben_unveraendert(self):
        self.bild("a.jpg", "red")
        self.bild("b.tif", "blue", ordner=os.path.join(self.q, "Tag 2"))

        def stand():
            return {os.path.join(w, d): (lies(os.path.join(w, d)), os.stat(os.path.join(w, d)).st_mtime_ns)
                    for w, _, ds in os.walk(self.q) for d in ds}
        vorher = stand()
        gruppen, fehler, _ = self.runde()
        self.assertEqual((len(gruppen), fehler), (2, []))
        self.assertEqual(stand(), vorher)

    def test_serie_wird_zusammengefasst_beste_oben(self):
        self.bild("s1.jpg", (100, 100, 100), "2026:07:01 10:00:00")
        self.bild("s2.jpg", (200, 200, 200), "2026:07:01 10:01:00")
        self.bild("anders.jpg", (0, 0, 250), "2026:07:01 10:01:00")
        gruppen, _, _ = self.runde()
        self.assertEqual(sorted([e["datei"] for e in g] for g in gruppen), [["anders.jpg"], ["s2.jpg", "s1.jpg"]])

    def test_aehnliches_zaehlt_nur_zeitnah_als_serie(self):
        e = [{"pfad": str(i), "note": i, "schaerfe_roh": 1, "zeit": z, "einbettung": v}
             for i, (z, v) in enumerate([(0, [1, 0]), (60, [.95, .3122]), (99999, [.95, -.3122])])]
        self.assertEqual(sorted(len(g) for g in fr.ordne(e, [])), [1, 2])

    def test_kaputtes_bild_stoppt_nichts_und_wird_genannt(self):
        self.bild("gut.jpg", "green")
        with open(os.path.join(self.q, "kaputt.jpg"), "wb") as f:
            f.write(b"kein Bild")
        gruppen, fehler, _ = self.runde()
        self.assertEqual((len(gruppen), [e["datei"] for e in fehler]), (1, ["kaputt.jpg"]))

    def test_raw_neben_fertigem_bild_zaehlt_nicht_doppelt(self):
        self.bild("IMG_1.jpg", "green")
        for n in ("IMG_1.CR3", "IMG_2.cr3"):
            open(os.path.join(self.q, n), "wb").close()
        pfade, verdeckt = fr.finde_bilder(self.q, self.aus)
        self.assertEqual(([os.path.basename(p) for p in pfade], verdeckt), (["IMG_1.jpg", "IMG_2.cr3"], 1))

    def test_zweiter_lauf_rechnet_nur_neues(self):
        self.bild("a.jpg", "red")
        self.runde()
        self.runde()
        self.assertEqual(self.geladen, 1)
        self.bild("b.jpg", "blue")
        gruppen, _, _ = self.runde()
        self.assertEqual({e["datei"]: e["neu"] for g in gruppen for e in g}, {"a.jpg": False, "b.jpg": True})

    def test_abbruch_beim_bewerten_behaelt_fertige(self):
        for i in range(20):
            self.bild(f"{i:02}.jpg", (i * 12, 0, 100))
        n = []

        def dann_abbruch(m, felder):
            n.append(len(felder))
            if len(n) == 2:
                raise KeyboardInterrupt
            return bewertung(m, felder)
        with mock.patch.object(fa, "bewerte_felder", dann_abbruch), self.assertRaises(KeyboardInterrupt):
            self.runde()
        n.clear()
        with mock.patch.object(fa, "bewerte_felder", lambda m, f: n.append(len(f)) or bewertung(m, f)):
            self.runde()
        self.assertEqual(n, [4])

    def test_bild_der_webseite_wird_erkannt(self):
        self.bild("a.jpg", (200, 10, 10))
        self.bild("b.jpg", (10, 10, 200))
        self.bild("01.jpg", (200, 10, 10), ordner=self.web)
        gruppen, _, _ = self.runde()
        self.assertEqual({e["datei"]: e["auf_seite"] for g in gruppen for e in g}, {"a.jpg": True, "b.jpg": False})

    def test_vorschau_ist_gedreht_klein_und_ohne_metadaten(self):
        ex = Image.Exif()
        ex[274], ex[271] = 6, "GeheimeKamera"
        Image.new("RGB", (3000, 2000), "red").save(os.path.join(self.q, "a.jpg"), exif=ex)
        gruppen, _, lager = self.runde()
        with open(lager.bild(gruppen[0][0]["k"]), "rb") as f:
            roh = f.read()
        self.assertNotIn(b"GeheimeKamera", roh)
        with Image.open(io.BytesIO(roh)) as im:
            self.assertEqual((im.size, dict(im.getexif())), ((1067, 1600), {}))

    @unittest.skipUnless(fr.je.pillow_heif, "pillow_heif fehlt")
    def test_heic_wird_gelesen_und_nicht_doppelt_gedreht(self):
        im = Image.new("RGB", (2000, 3000), (200, 40, 40))
        im.paste((40, 40, 200), (0, 0, 2000, 1500))    # oben blau
        exif = Image.Exif()
        exif[0x0112] = 6                               # steht bei Handys zusätzlich drin, gedreht ist schon
        exif.get_ifd(0x8769)[0x9003] = "2026:08:23 09:48:45"
        pfad = os.path.join(self.q, "IMG_1.HEIC")
        im.save(pfad, format="HEIF", exif=exif)
        klein, zeit = fr.lade_klein(pfad)
        self.assertEqual(klein.size, (round(fr.KANTE * 2 / 3), fr.KANTE))
        self.assertGreater(klein.getpixel((klein.width // 2, 20))[2], 150)
        self.assertGreater(klein.getpixel((klein.width // 2, klein.height - 20))[0], 150)
        self.assertEqual(datetime.fromtimestamp(zeit), datetime(2026, 8, 23, 9, 48, 45))
        self.assertEqual(len(klein.getexif()), 0)
        self.assertIn(pfad, fr.finde_bilder(self.q, self.aus)[0])

    def test_startdatei_richtet_alles_ein(self):
        bat = lies(os.path.join(HAUPT, "FOTORUNDE.bat")).decode("utf-8")
        for paket in ("pillow ", "pillow_heif", "numpy", "rawpy", "torch", "open_clip_torch"):
            self.assertIn(paket, bat)

    def test_16_bit_und_transparenz(self):
        Image.fromarray(np.full((50, 80), 30000, np.uint16)).save(os.path.join(self.q, "grau.tif"))
        Image.new("RGBA", (80, 50), (255, 0, 0, 128)).save(os.path.join(self.q, "durch.png"))
        self.assertEqual(self.runde()[1], [])

    def test_zu_wenig_speicher_bricht_vor_dem_modell_ab(self):
        self.bild("a.jpg", "red")
        with mock.patch.object(fr, "freier_speicher_gb", lambda: 3.0), self.assertRaisesRegex(SystemExit, "Arbeitsspeicher"):
            self.runde()
        self.assertEqual(self.geladen, 0)

    def test_liegt_das_modell_lokal_fragt_es_nicht_im_netz(self):
        with mock.patch.dict(os.environ, {"HF_HOME": self.aus}):
            ordner = os.path.join(self.aus, "hub", "models--timm--vit_large_patch14_clip_224.openai", "snapshots", "abc")
            os.makedirs(ordner)
            self.assertFalse(fa.modell_liegt_lokal())    # Download abgebrochen
            open(os.path.join(ordner, "open_clip_model.safetensors"), "wb").close()
            self.assertTrue(fa.modell_liegt_lokal())

    def test_modell_nicht_ladbar_gibt_klare_meldung(self):
        self.bild("a.jpg", "red")
        with mock.patch.object(fa, "lade_modell", side_effect=OSError("offline")), self.assertRaisesRegex(SystemExit, "Internet"):
            self.runde()

    def test_volle_platte_arbeitet_wartende_bilder_nicht_mehr_ab(self):
        n = []

        def voll(pfad, lager):
            n.append(pfad)
            time.sleep(0.02)
            raise SystemExit("voll")
        with mock.patch.object(fr, "bereite_vor", voll), self.assertRaises(SystemExit):
            fr.lies_ein([str(i) for i in range(200)], None)
        self.assertLess(len(n), 30)

    def raw(self, thumb, flip=0, zeiten=()):
        """Künstliches RAW: Kopf mit Zeitangaben, dazu ein Ersatz für rawpy mit der gewünschten Vorschau."""
        pfad = os.path.join(self.q, "IMG_1.CR3")
        with open(pfad, "wb") as f:
            f.write(b"kopf\0" + b"".join(z.encode() + b"\0" for z in zeiten))
        r = mock.MagicMock()
        r.__enter__.return_value = r
        r.sizes.flip = flip
        r.extract_thumb.return_value = mock.Mock(format="jpeg", data=thumb)
        r.postprocess.return_value = np.full((700, 1100, 3), 90, np.uint8)
        modul = mock.Mock(LibRawError=RuntimeError, imread=lambda p: r)
        modul.ThumbFormat.JPEG = "jpeg"
        with mock.patch.dict(sys.modules, rawpy=modul):
            return fr.lade_klein(pfad)

    def test_raw_mit_defekter_vorschau_wird_entwickelt(self):
        b = io.BytesIO()
        Image.effect_noise((1500, 1000), 90).convert("RGB").save(b, "JPEG")
        self.assertEqual(self.raw(b.getvalue())[0].size, (1500, 1000))
        self.assertEqual(self.raw(b.getvalue()[:20000])[0].size, (1100, 700))

    def test_raw_hochformat_behaelt_farbprofil_und_aufnahmezeit(self):
        b = io.BytesIO()
        Image.new("RGB", (1500, 1000), "red").save(b, "JPEG", icc_profile=b"profil")
        gesehen = []
        echt = fr.je.als_srgb
        with mock.patch.object(fr.je, "als_srgb", lambda im: gesehen.append(im.info.pop("icc_profile", None)) or echt(im)):
            im, zeit = self.raw(b.getvalue(), 6, ("2026:12:24 09:00:00", "2026:07:01 10:00:00", "2026:07:01 10:00:00", "0000:00:00 00:00:00"))
        self.assertEqual((im.size, gesehen), ((1000, 1500), [b"profil"]))
        self.assertEqual(datetime.fromtimestamp(zeit), datetime(2026, 7, 1, 10))

    def test_eigener_vorschauordner_wird_abgelehnt(self):
        self.bild("a.jpg", "red")
        self.runde()
        for o in (self.aus, os.path.join(self.aus, "vorschau")):
            with self.assertRaisesRegex(SystemExit, "Vorschaubildern"):
                fr.runde(o, self.aus, self.web)

    def test_zweites_fenster_wird_abgewiesen(self):
        sperre = fr.nur_einmal(self.aus)
        with self.assertRaisesRegex(SystemExit, "läuft schon"):
            fr.nur_einmal(self.aus)
        sperre.close()
        fr.nur_einmal(self.aus).close()

    def test_leerer_ordner(self):
        with self.assertRaisesRegex(SystemExit, "keine Bilder"):
            self.runde()

    def test_uebersicht_speichert_und_lehnt_fremdes_ab(self):
        self.bild("a.jpg", "red")
        gruppen, fehler, lager = self.runde()
        pfad = os.path.join(self.aus, "auswahl.json")
        server, adresse = fr.starte_server(gruppen, fr.Auswahl(pfad), fehler, lager)
        faden = threading.Thread(target=server.serve_forever)
        faden.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ruf(teil, daten=None, basis=adresse):
            try:
                with urllib.request.urlopen(basis + teil, None if daten is None else json.dumps(daten).encode(), timeout=5) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, e.read()
        self.assertIn(b"Fotorunde", ruf("")[1])
        k = json.loads(ruf("daten")[1])["gruppen"][0][0]["k"]
        self.assertEqual(ruf("bild/" + k)[0], 200)
        self.assertEqual(ruf("bild/" + "0" * 40)[0], 404)
        self.assertEqual(ruf("daten", basis=adresse.rsplit("/", 2)[0] + "/")[0], 404)
        self.assertEqual(ruf("wahl", {"k": k, "gewaehlt": True, "galerie": "../weg"})[0], 404)
        self.assertEqual(ruf("wahl", {"k": k})[0], 400)
        with mock.patch.object(fa.os, "replace", side_effect=PermissionError(13, "gesperrt")):
            self.assertEqual(ruf("wahl", {"k": k, "gewaehlt": True, "galerie": "makro"})[0], 500)
        self.assertEqual(ruf("wahl", {"k": k, "gewaehlt": True, "galerie": "makro"})[0], 200)
        karte = fr.seitendaten(gruppen, fr.Auswahl(pfad), [])["gruppen"][0][0]
        self.assertEqual((karte["gewaehlt"], karte["galerie"]), (True, "makro"))
        self.assertEqual(ruf("ende", {})[0], 200)
        faden.join(5)
        self.assertFalse(faden.is_alive())

    @unittest.skipUnless(shutil.which("node"), "node fehlt")
    def test_suchworte_fuer_lightroom_sind_eindeutig(self):
        html = (pathlib.Path(fr.__file__).parent / "fotorunde.html").read_text(encoding="utf-8")
        js = html[html.index("function suchworte"):html.index("$('#namen').onclick")]
        namen = ["26-08-23 17-03-06 5814.jpg", "26-08-23 15-19-23 5790.jpg", "IMG_20260823_160919.HEIC", "IMG_20260823_160915.HEIC", "_62_1356.CR3", "Garten.jpg"]
        js += f"console.log(suchworte({json.dumps([namen[0], namen[2], namen[4], namen[5]])},{json.dumps(namen)}))"
        aus = subprocess.run(["node", "-"], input=js.encode(), capture_output=True, check=True).stdout.decode().strip()
        self.assertEqual(aus, "5814 160919 1356 Garten")

    def test_beschaedigte_auswahl_wird_nicht_ueberschrieben(self):
        os.makedirs(self.aus)
        pfad = os.path.join(self.aus, "auswahl.json")
        with open(pfad, "w") as f:
            f.write("{kaputt")
        with self.assertRaisesRegex(SystemExit, "nicht überschrieben"):
            fr.Auswahl(pfad)


if __name__ == "__main__":
    unittest.main()
