#!/usr/bin/env bash
# Holt die fertigen Webbilder (bilder/ und inhalt/galerien-daten.json) vom Release "bilder" auf GitHub.
# Aufruf: bash tools/bilder_holen.sh [Dateiname]   ohne Namen: die neueste freigegebene (bilder-...). Braucht gh und Python.
set -euo pipefail
cd "$(dirname "$0")/.."
if python3 -c '' >/dev/null 2>&1; then PY=python3; else PY=python; fi   # unter Windows ist python3 oft nur ein Platzhalter
muster='[0-9]{8}-[0-9]{6}-[0-9a-f]{12}[.]zip$'
name="${1:-}"
[ -n "$name" ] || name=$(gh release view bilder --json assets --jq "[.assets[].name | select(test(\"^bilder-$muster\"))] | sort | last // \"\"")
[[ "$name" =~ ^(bilder|neu)-$muster ]] || { echo "Keine passende Bilder-Datei am Release: '$name'" >&2; exit 1; }
tmp=.bilder-holen; rm -rf "$tmp"; mkdir "$tmp"; trap 'rm -rf "$tmp"' EXIT
gh release download bilder --pattern "$name" --dir "$tmp"
$PY -m zipfile -e "$tmp/$name" "$tmp/neu"
[ -d "$tmp/neu/bilder" ] && [ -f "$tmp/neu/inhalt/galerien-daten.json" ] || { echo "Die Datei $name ist unvollständig." >&2; exit 1; }
# Erst jetzt den alten Stand ersetzen
[ ! -d bilder ] || mv bilder "$tmp/alt"
mv "$tmp/neu/bilder" bilder || { [ ! -d "$tmp/alt" ] || mv "$tmp/alt" bilder; exit 1; }
mv -f "$tmp/neu/inhalt/galerien-daten.json" inhalt/galerien-daten.json
echo "Bilder geholt: $name"
