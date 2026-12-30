"""Menü der Fotorunde, wird von FOTORUNDE.bat gestartet."""
import sys

import fotorunde
import vorbereiten


def main(frage=input):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    while True:
        print("\nFOTORUNDE\n  1 = Bilder aussuchen\n  2 = Ausgewählte Bilder für die Webseite vorbereiten\n  3 = Bilder von der Webseite löschen\n  4 = Reihenfolge der Bilder ändern\n  Enter = beenden")
        try:
            a = frage("Deine Wahl: ").strip()
            if not a:
                return
            if a == "1":
                fotorunde.main([])
                print("Als Nächstes: bei Bedarf in Lightroom bearbeiten, dann hier die 2.")
            elif a in ("2", "3", "4"):
                sperre = fotorunde.nur_einmal(fotorunde.AUSGABE)
                try:
                    {"2": vorbereiten.ablauf, "3": vorbereiten.loesche, "4": vorbereiten.ordne}[a]()
                finally:
                    sperre.close()
        except vorbereiten.Halt as h:
            print(f"\nABBRUCH: {h}")
        except SystemExit as h:   # klare Meldung aus der Fotorunde: zurück zum Menü
            print(f"\n{h}")
        except KeyboardInterrupt:
            print("\nAbgebrochen, Fertiges bleibt erhalten.")
        except EOFError:
            return
        except OSError as h:
            print(f"\nABBRUCH: {h}")


if __name__ == "__main__":
    main()
