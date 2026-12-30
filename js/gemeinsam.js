// Gemeinsamer Code für alle Seiten: lädt inhalt/seite.json, baut Kopf- und
// Fußzeile, setzt den Seitentitel und füllt die Platzhalterfelder.
// Kein Netz, keine Cookies, nichts im Browser-Speicher: es werden nur Dateien
// dieser Seite gelesen.

const zwischenspeicher = new Map();

/** Lädt eine JSON-Datei dieser Seite (jede nur einmal). */
export function ladeJson(pfad) {
  if (!zwischenspeicher.has(pfad)) {
    zwischenspeicher.set(
      pfad,
      fetch(pfad).then((antwort) => {
        if (!antwort.ok) throw new Error(`${pfad}: ${antwort.status}`);
        return antwort.json();
      }),
    );
  }
  return zwischenspeicher.get(pfad);
}

export const seite = ladeJson("inhalt/seite.json");

export const istPlatzhalter = (text) => typeof text === "string" && text.includes("[HIER EINTRAGEN");

/** Kleine Hilfe zum Bauen von Elementen. Texte werden nie als HTML gelesen. */
export function el(tag, attribute = {}, ...kinder) {
  const knoten = document.createElement(tag);
  for (const [name, wert] of Object.entries(attribute)) {
    if (wert === false || wert == null) continue;
    if (name === "klasse") knoten.className = wert;
    else if (name === "text") knoten.textContent = wert;
    else knoten.setAttribute(name, wert === true ? "" : wert);
  }
  for (const kind of kinder.flat()) {
    if (kind != null) knoten.append(kind);
  }
  return knoten;
}

/** Zeigt Text an; Platzhalter werden gelb markiert, damit sie nicht übersehen werden. */
function textKnoten(text) {
  if (!istPlatzhalter(text)) return document.createTextNode(text);
  return el("span", { klasse: "platzhalter", text });
}

function dateiname() {
  const teil = location.pathname.split("/").pop();
  return teil === "" ? "index.html" : teil;
}

function baueKopf(daten) {
  const aktuell = dateiname();
  const gehoertZu = (ziel) => ziel === aktuell || (ziel === "galerien.html" && aktuell === "galerie.html");
  const liste = el(
    "ul",
    {},
    daten.navigation.map((punkt) =>
      el("li", {}, el("a", { href: punkt.ziel, text: punkt.text, "aria-current": gehoertZu(punkt.ziel) ? "page" : null })),
    ),
  );
  const menue = el("nav", { id: "hauptmenue", klasse: "hauptmenue", "aria-label": "Hauptmenü" }, liste);
  const knopf = el("button", { type: "button", klasse: "menue-knopf", "aria-expanded": "false", "aria-controls": "hauptmenue" });
  knopf.innerHTML =
    '<span class="nur-leser">Menü</span><svg aria-hidden="true" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>';
  const umschalten = (offen) => {
    menue.classList.toggle("offen", offen);
    knopf.setAttribute("aria-expanded", String(offen));
  };
  knopf.addEventListener("click", () => umschalten(!menue.classList.contains("offen")));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && menue.classList.contains("offen")) {
      umschalten(false);
      knopf.focus();
    }
  });
  return el(
    "header",
    { klasse: "kopf" },
    el("a", { klasse: "marke", href: "index.html", "aria-label": `${daten.name} – Startseite`, text: daten.name }),
    knopf,
    menue,
  );
}

/**
 * Die Fußzeile bleibt verborgen, bis der Inhalt steht: So springt sie nicht nach unten, wenn
 * Bilder nachgeladen werden (kein Layout-Sprung). Seiten mit nachgeladenem Inhalt
 * (`<main data-async>`) rufen dies selbst auf, alle anderen übernimmt `start()`.
 */
export function fussZeigen() {
  const fuss = document.querySelector("footer.fuss");
  if (fuss) fuss.hidden = false;
}

function baueFuss(daten) {
  const links = el(
    "ul",
    {},
    daten.fusszeile.map((punkt) => el("li", {}, el("a", { href: punkt.ziel, text: punkt.text }))),
  );
  return el(
    "footer",
    { klasse: "fuss", hidden: true },
    el("p", { klasse: "fuss-name" }, `© ${new Date().getFullYear()} ${daten.name}`, istPlatzhalter(daten.untertitel) ? null : ` · ${daten.untertitel}`),
    el("nav", { "aria-label": "Rechtliches" }, links),
  );
}

/** Füllt Felder aus inhalt/seiten.json (Name, E-Mail, Absätze, Schalter). */
async function fuelleSeitentexte() {
  const felder = document.querySelectorAll("[data-feld],[data-email],[data-absaetze],[data-wenn],[data-liste],[data-entwurf]");
  if (!felder.length) return;
  const seiten = await ladeJson("inhalt/seiten.json");
  const email = mailAdresse(seiten.inhaber);

  for (const knoten of document.querySelectorAll("[data-feld]")) {
    const wert = knoten.dataset.feld.split(".").reduce((o, k) => (o == null ? o : o[k]), seiten);
    if (typeof wert === "string") knoten.replaceChildren(textKnoten(wert));
  }
  for (const knoten of document.querySelectorAll("[data-absaetze]")) {
    const absaetze = seiten[knoten.dataset.absaetze] || [];
    knoten.replaceChildren(...absaetze.map((t) => el("p", {}, textKnoten(t))));
  }
  for (const knoten of document.querySelectorAll("[data-wenn]")) {
    knoten.hidden = !seiten[knoten.dataset.wenn];
  }
  for (const knoten of document.querySelectorAll("[data-email]")) {
    // Die Adresse steht nicht im HTML, sie wird erst hier aus zwei Teilen zusammengesetzt.
    if (!email) {
      if (knoten.dataset.email === "knopf") {
        knoten.removeAttribute("href");
        knoten.setAttribute("aria-disabled", "true");
      } else {
        knoten.replaceChildren(textKnoten("[HIER EINTRAGEN: E-Mail-Adresse]"));
        knoten.removeAttribute("href");
      }
      continue;
    }
    if (knoten.matches("a")) {
      knoten.href = `mailto:${email}`;
      if (knoten.dataset.email === "adresse") knoten.textContent = email;
    } else {
      knoten.textContent = email;
    }
  }
  for (const knoten of document.querySelectorAll("[data-liste]")) {
    const eintraege = seiten[knoten.dataset.liste] || [];
    knoten.replaceChildren(...eintraege.map((e) => el("li", {}, el("a", { href: e.ziel, text: e.text, rel: "noopener noreferrer" }))));
    knoten.hidden = eintraege.length === 0;
  }
  const offen = Object.values(seiten.inhaber).some(istPlatzhalter);
  for (const knoten of document.querySelectorAll("[data-entwurf]")) knoten.hidden = !offen;
}

function mailAdresse(inhaber) {
  const { email_lokal: lokal, email_domain: domain } = inhaber;
  if (!lokal || !domain || istPlatzhalter(lokal) || istPlatzhalter(domain)) return null;
  return `${lokal}@${domain}`;
}

async function start() {
  const daten = await seite;
  const seitenTitel = document.title;
  document.title = document.body.dataset.titelNurName === undefined ? `${seitenTitel} – ${daten.name}` : daten.name;
  const sprung = el("a", { klasse: "sprunglink", href: "#inhalt", text: "Zum Inhalt springen" });
  // Kopf und Fuß stehen als leere Elemente schon im HTML und halten den Platz frei (kein Springen beim Laden).
  const kopf = baueKopf(daten);
  const fuss = baueFuss(daten);
  const kopfAlt = document.querySelector("header.kopf");
  const fussAlt = document.querySelector("footer.fuss");
  if (kopfAlt) kopfAlt.replaceWith(kopf);
  else document.body.prepend(kopf);
  if (fussAlt) fussAlt.replaceWith(fuss);
  else document.body.append(fuss);
  document.body.prepend(sprung);
  await fuelleSeitentexte();
  if (!document.querySelector("[data-async]")) fussZeigen();
  setTimeout(fussZeigen, 4000); // Sicherheitsnetz, falls ein Skript scheitert (Impressum muss erreichbar bleiben)
  document.dispatchEvent(new CustomEvent("specktrum:bereit", { detail: daten }));
}

/** Zeigt im Hauptbereich, dass die Galerien nicht geladen werden konnten. */
export function ladeFehler(fehler) {
  console.error(fehler);
  document.querySelector("main")?.prepend(
    el("p", { klasse: "fehler", role: "alert" }, "Die Bilder konnten nicht geladen werden. Bitte die Seite neu laden."),
  );
}

start().catch((fehler) => {
  console.error(fehler);
  const hinweis = el("p", { klasse: "fehler", role: "alert" }, "Die Seite konnte nicht geladen werden. Bitte über einen Webserver öffnen (siehe README) und die Seite neu laden.");
  document.body.prepend(hinweis);
  fussZeigen();
});

/**
 * Baut ein <picture> mit WebP und JPEG-Rückfall.
 * `bild` stammt aus inhalt/galerien-daten.json, `sizes` sagt dem Browser,
 * wie breit das Bild angezeigt wird (so lädt er nur die passende Größe).
 */
export function bildElement(bild, { sizes, eifrig = false, wichtig = false, alt = bild.alt, klasse } = {}) {
  const srcset = (liste) => liste.map((v) => `${v.pfad} ${v.breite}w`).join(", ");
  const vorgabe = bild.jpeg[Math.min(1, bild.jpeg.length - 1)];
  return el(
    "picture",
    {},
    el("source", { type: "image/webp", srcset: srcset(bild.webp), sizes }),
    el("img", {
      src: vorgabe.pfad,
      srcset: srcset(bild.jpeg),
      sizes,
      alt,
      width: bild.breite,
      height: bild.hoehe,
      loading: eifrig ? "eager" : "lazy",
      fetchpriority: wichtig ? "high" : null,
      decoding: "async",
      klasse,
    }),
  );
}

/** Galerien aus inhalt/galerien.json mit den Bildern aus galerien-daten.json verbinden. */
export async function ladeGalerien() {
  const [konfig, daten] = await Promise.all([ladeJson("inhalt/galerien.json"), ladeJson("inhalt/galerien-daten.json")]);
  return konfig.galerien.map((g) => ({ ...g, bilder: daten.galerien[g.id]?.bilder ?? [], titelbilder: daten.galerien.titelbilder?.bilder ?? [] }));
}
