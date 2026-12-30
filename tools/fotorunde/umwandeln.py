"""Wandelt Bilder (JPG, TIF, PNG, HEIC) in JPEGs für fotos-quelle/ um: sRGB, lange Kante 3000 px, ohne jede Metadaten."""
import io
import os

import numpy as np
from PIL import Image, ImageCms, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:   # nur für HEIC nötig
    pillow_heif = None

RAW_ENDUNGEN = {".cr2", ".cr3", ".dng", ".nef", ".arw", ".orf", ".rw2", ".raf"}
BILD_ENDUNGEN = {".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".heif", ".png"} | RAW_ENDUNGEN
LANGE_KANTE = 3000
QUALITAET = 85
_SRGB = ImageCms.createProfile("sRGB")


def auf_8bit(im):
    """16-Bit-TIFFs (Modus I;16 o. ä.) auf 8 Bit bringen, ohne dass das Bild kippt."""
    a = np.asarray(im).astype(np.float32)
    # I;16 ist immer 16 Bit, auch wenn das Bild sehr dunkel ist. Nur bei "I" ist die Tiefe unbekannt (Annahme nach Höchstwert).
    a = a / (65535.0 if im.mode.startswith("I;16") or a.max() > 255 else 255.0)
    return Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8))


def als_srgb(im):
    """Konvertiert nach sRGB, wenn ein eingebettetes Profil existiert; entfernt danach alle Profile und Metadaten."""
    icc = im.info.get("icc_profile")
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):
        im = auf_8bit(im)
    if icc:
        try:
            quelle = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            # Das Bild muss im Farbraum seines Profils vorliegen, heraus kommt immer RGB (sRGB kennt kein Grau)
            modus = {"GRAY": "L", "CMYK": "CMYK"}.get(quelle.profile.xcolor_space.strip(), "RGB")
            im = ImageCms.profileToProfile(im.convert(modus) if im.mode != modus else im, quelle, _SRGB, outputMode="RGB")
        except (ImageCms.PyCMSError, OSError) as e:
            print(f"  WARNUNG: Farbprofil nicht lesbar ({type(e).__name__}), Farben können abweichen", flush=True)
    if im.mode != "RGB":
        im = im.convert("RGB")
    sauber = Image.new("RGB", im.size)   # frisches Bild: nimmt keine Metadaten aus dem Original mit
    sauber.paste(im)
    return sauber


def wandle(quelle, ziel):
    if os.path.splitext(quelle)[1].lower() in RAW_ENDUNGEN:
        raise ValueError("RAW erst in Lightroom bearbeiten und als JPEG exportieren")
    with Image.open(quelle) as roh:
        roh.load()
        im = als_srgb(ImageOps.exif_transpose(roh))
    im.thumbnail((LANGE_KANTE, LANGE_KANTE), Image.LANCZOS)
    # Ohne exif=/icc_profile= schreibt Pillow keine Metadaten.
    im.save(ziel + ".partial", "JPEG", quality=QUALITAET, optimize=True, progressive=True)
    os.replace(ziel + ".partial", ziel)
    return im.size


def ueberschneiden(a, b):
    """True, wenn beide Ordner gleich sind oder einer im anderen liegt."""
    a, b = (os.path.normcase(os.path.realpath(p)) for p in (a, b))
    try:
        return os.path.commonpath([a, b]) in (a, b)
    except ValueError:   # verschiedene Laufwerke
        return False
