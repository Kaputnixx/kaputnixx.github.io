"""Bewertung der Fotorunde: Schärfe, Schönheitsnote und Galerievorschlag. Läuft ganz auf dem PC.

Netz nur beim ersten Mal, um das Bewertungsmodell zu laden. Hochgeladen wird nie etwas.
"""
import glob
import os
import warnings
from contextlib import contextmanager

import numpy as np
from PIL import Image

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # Windows: unwichtige Meldung des Modell-Downloads
warnings.filterwarnings("ignore", message=".*symlinks.*")

STANDARD_AUSGABE = os.path.join(os.path.expanduser("~"), "Projekte", "foto-auswahl-ausgabe")


def loesche_rest(pfad):
    """Entfernt eine angefangene Datei; ein Fehler dabei darf die eigentliche Ursache nicht verdecken."""
    try:
        os.chmod(pfad, 0o600)   # copy2 übernimmt den Schreibschutz des Originals, Windows löscht sonst nicht
        os.remove(pfad)
    except OSError:
        pass


@contextmanager
def sicher_schreiben(pfad, modus="w", **optionen):
    """Erst vollständig daneben schreiben, dann ersetzen: Bei Abbruch oder voller Platte bleibt die alte Datei erhalten."""
    try:
        with open(pfad + ".partial", modus, **optionen) as f:
            yield f
        os.replace(pfad + ".partial", pfad)
    except BaseException:
        loesche_rest(pfad + ".partial")
        raise


def graustufen(im, kante=800):
    g = im.convert("L")
    g.thumbnail((kante, kante), Image.BILINEAR)
    return g


def messe_bild(im):
    g = graustufen(im)
    a = np.asarray(g, dtype=np.float32)
    # Schärfe: Varianz des Laplace-Filters (je höher, desto mehr feine Kanten)
    lap = -4 * a[1:-1, 1:-1] + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
    schaerfe = float(lap.var())
    dunkel = float((a < 8).mean())
    hell = float((a > 247).mean())
    # Wahrnehmungs-Hash (dHash, 64 Bit)
    k = g.resize((9, 8), Image.BILINEAR)
    s = np.asarray(k, dtype=np.int16)
    bits = (s[:, 1:] > s[:, :-1]).flatten()
    dhash = 0
    for bit in bits:
        dhash = (dhash << 1) | int(bit)
    rgb = np.asarray(im.convert("HSV").resize((100, 100)), dtype=np.float32)
    return {
        "schaerfe_roh": round(schaerfe, 2), "mittlere_helligkeit": round(float(a.mean()), 1),
        "kontrast": round(float(a.std()), 1), "anteil_schwarz": round(dunkel, 4), "anteil_weiss": round(hell, 4),
        "saettigung": round(float(rgb[:, :, 1].mean()), 1), "dhash": f"{dhash:016x}",
    }


def rang(werte):
    """Prozentrang (0-100) je Wert; vergleichbar zwischen Bildern."""
    ordnung = sorted(range(len(werte)), key=lambda i: werte[i])
    r = [0.0] * len(werte)
    for pos, i in enumerate(ordnung):
        r[i] = round(100.0 * pos / max(1, len(werte) - 1), 1)
    return r


# Galerien und die Beschreibungen, mit denen CLIP die Bilder vergleicht (englisch, so wurde CLIP trainiert)
GALERIEN = {
    "Landschaft": ["a landscape photograph of mountains, hills, lakes or countryside",
                   "a scenic view of nature with sky and clouds", "a sunset or sunrise over a landscape"],
    "Natur und Tiere": ["a photo of a wild animal or a bird", "a photo of a flower or a plant in nature",
                        "a photo of a cat or a dog", "a photo of a butterfly or an insect"],
    "Makro": ["a macro close-up photograph of a tiny object", "an extreme close-up of a flower, drop or insect"],
    "Nacht und Licht": ["a night photograph with city lights", "a long exposure photo with light trails at night",
                        "a photo of the starry night sky", "a photo with dramatic artificial lights in the dark"],
    "Menschen": ["a photo of people", "a portrait of a person", "a close-up of a human face",
                 "a group of people at an event", "a photo of a child", "a selfie"],
    "Sport/Tischtennis": ["a photo of a table tennis match", "people playing a sport"],
    "Sonstiges": ["a photo of a building or architecture", "a photo of a car or a vehicle",
                  "a photo of food on a table", "a photo of an indoor room", "a photo of a street in a city",
                  "a screenshot or a document or a poster"],
}
AESTHETIK_URLS = {
    "ViT-L-14": "https://github.com/christophschuhmann/improved-aesthetic-predictor/raw/main/sac%2Blogos%2Bava1-l14-linearMSE.pth",
    "ViT-B-32": "https://github.com/LAION-AI/aesthetic-predictor/raw/main/sa_0_4_vit_b_32_linear.pth",
}


def lade_aesthetik_kopf(modell_name, torch):
    """Lädt die kleine Bewertungsschicht (LAION). Gibt None zurück, wenn der Download scheitert."""
    import urllib.request
    url = AESTHETIK_URLS.get(modell_name)
    if not url:
        return None
    cache = os.path.join(os.path.expanduser("~"), ".cache", "foto-auswahl")
    os.makedirs(cache, exist_ok=True)
    pfad = os.path.join(cache, f"aesthetik-{modell_name}.pth")
    if not os.path.exists(pfad):
        try:
            print("  Lade die Bewertungsschicht (wenige KB) einmalig herunter ...")
            urllib.request.urlretrieve(url, pfad + ".partial")
            os.replace(pfad + ".partial", pfad)
        except Exception as e:
            loesche_rest(pfad + ".partial")
            print(f"  WARNUNG: Download nicht möglich ({type(e).__name__}); nutze die ungenauere Textbewertung.")
            return None
    try:
        sd = torch.load(pfad, map_location="cpu", weights_only=True)  # nur Gewichte, kein ausführbarer Code
    except Exception as e:
        loesche_rest(pfad)   # sonst bliebe es bei jedem weiteren Lauf bei der ungenaueren Bewertung
        print(f"  WARNUNG: Bewertungsschicht nicht lesbar ({type(e).__name__}); nutze die ungenauere Textbewertung. "
              "Beim nächsten Lauf wird sie neu geladen.")
        return None
    nn = torch.nn
    if "weight" in sd:  # einfache lineare Schicht (LAION V1)
        lin = nn.Linear(sd["weight"].shape[1], sd["weight"].shape[0])
        lin.load_state_dict({"weight": sd["weight"], "bias": sd["bias"]})
        return nn.Sequential(lin).eval()
    nummern = sorted({int(k.split(".")[1]) for k in sd if k.startswith("layers.") and k.endswith(".weight")})
    schichten = []
    for n in nummern:  # mehrschichtiges Netz (LAION V2); Dropout spielt in der Anwendung keine Rolle
        w, b = sd[f"layers.{n}.weight"], sd[f"layers.{n}.bias"]
        lin = nn.Linear(w.shape[1], w.shape[0])
        lin.load_state_dict({"weight": w, "bias": b})
        schichten.append(lin)
    return nn.Sequential(*schichten).eval()


CLIP_MITTEL = (0.48145466, 0.4578275, 0.40821073)
CLIP_STD = (0.26862954, 0.26130258, 0.27577711)


def clip_eingabe(im):
    """PIL-Bild (RGB) -> uint8-Feld 224x224x3: kürzere Seite auf 224, Mitte ausschneiden (wie bei CLIP)."""
    w, h = im.size
    s = 224 / min(w, h)
    im = im.resize((max(224, round(w * s)), max(224, round(h * s))), Image.BICUBIC)
    w, h = im.size
    links, oben = (w - 224) // 2, (h - 224) // 2
    return np.asarray(im.crop((links, oben, links + 224, oben + 224)), dtype=np.uint8)


def modell_liegt_lokal():
    """Die Gewichte erscheinen im Ordner erst, wenn der Download vollständig ist."""
    basis = os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
    return any(glob.glob(os.path.join(basis, "hub", "models--timm--vit_large_patch14_clip_224.openai", "snapshots", "*", "*" + e))
               for e in (".safetensors", ".bin"))


def lade_modell(name):
    if modell_liegt_lokal():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")   # dann gar nicht erst im Netz nachfragen (muss vor dem Import stehen)
    import torch
    import open_clip
    torch.set_num_threads(max(1, os.cpu_count() or 4))
    print(f"Lade Modell {name} (beim ersten Mal ein Download; danach liegt es lokal) ...")
    clip_name = name + "-quickgelu"  # die OpenAI-Gewichte brauchen QuickGELU, sonst werden die Werte verfälscht
    model, _, _ = open_clip.create_model_and_transforms(clip_name, pretrained="openai")
    model.eval()
    tok = open_clip.get_tokenizer(clip_name)
    kopf = lade_aesthetik_kopf(name, torch)
    namen = list(GALERIEN)
    beschr, gruppe = [], []
    for g in namen:
        beschr += GALERIEN[g]
        gruppe += [g] * len(GALERIEN[g])
    zuordnung = np.zeros((len(beschr), len(namen)), dtype=np.float32)
    for i, g in enumerate(gruppe):
        zuordnung[i, namen.index(g)] = 1.0
    with torch.inference_mode():
        t = model.encode_text(tok(beschr))
        t = t / t.norm(dim=-1, keepdim=True)
        ae = None
        if kopf is None:  # Rückfall ohne Bewertungsschicht: Textvergleich "schön" gegen "banal"
            ae = model.encode_text(tok(["a stunning, award-winning professional photograph",
                                        "a boring, ugly, low quality snapshot"]))
            ae = ae / ae.norm(dim=-1, keepdim=True)
    return {"torch": torch, "model": model, "t": t, "G": zuordnung, "kopf": kopf, "ae": ae}


def bewerte_felder(m, felder):
    """uint8-Felder (n,224,224,3) -> (Einbettungen, Wahrscheinlichkeit je Galerie, Schönheitsnote)."""
    torch = m["torch"]
    x = (felder.astype(np.float32) / 255.0 - np.array(CLIP_MITTEL, np.float32)) / np.array(CLIP_STD, np.float32)
    x = torch.from_numpy(np.ascontiguousarray(x.transpose(0, 3, 1, 2)))
    with torch.inference_mode():
        f = m["model"].encode_image(x)
        f = f / f.norm(dim=-1, keepdim=True)
        p = (100.0 * f @ m["t"].T).softmax(dim=-1).numpy()
        if m["kopf"] is not None:
            a = m["kopf"](f).reshape(-1).numpy()
        else:
            a = (100.0 * f @ m["ae"].T).softmax(dim=-1)[:, 0].numpy() * 10.0
    return f.numpy(), p @ m["G"], a
