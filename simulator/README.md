# F2 Ultra-simulator

Een nagebootste **xTool F2 Ultra** (intern `GS004-CLASS-4`) waarmee je xTool Studio kunt testen zonder echte
machine: verbinden, ontwerpen, pad laten berekenen, opdracht versturen, starten, pauzeren, voltooien.
Elke ontvangen opdracht wordt bewaard en als SVG getekend, zodat je precies ziet wat de laser zou doen.
Alleen Python-standaardbibliotheek; geen root nodig.

## Gebruik

```bash
python3 simulator/f2sim.py                  # interactief, luistert op 127.0.0.2
python3 simulator/f2sim.py --auto-start 5   # "druk" 5 s na een upload zelf op de startknop
```

In xTool Studio: **machine verbinden → IP-verbinding → `127.0.0.2`**.

Commando's in de simulator-console:

| Commando | Wat het doet |
|---|---|
| `start` / `pause` / `stop` | startknop op de machine / pauzeren / annuleren |
| `cover open` / `cover close` | deksel open/dicht (pauzeert een lopende opdracht) |
| `usbkey on` / `usbkey off` | veiligheidssleutel erin/eruit |
| `estop on` / `estop off` | noodstop |
| `z <mm>` / `z none` | hoogte van de laserkop (in focus = materiaaldikte + 6 mm) |
| `status` | toestand tonen |
| `send <json>` | ruw statusbericht over de WebSocket sturen |

Opties: `--host`, `--out` (map voor opdrachten en log, standaard `f2sim-out`), `--sn`, `--name`,
`--firmware`, `--job-seconds`, `--no-console`, `-v` (ook polling en heartbeats loggen).

Per opdracht in de uitvoermap: het ontvangen bestand (`.xf`), de uitgepakte inhoud (`.d/`: `motion.gcode`,
`border.gcode`, `description.json`, `preview.jpg`), de G-code als tekst en de tekening (`.svg`).
`gcode_render.py` werkt ook los: `python3 simulator/gcode_render.py opdracht.xf`.

## Hoe het werkt

| Kanaal | Poort | Inhoud |
|---|---|---|
| HTTP | 8080 | REST-API: `/system?action=version_v2`, `/device/machineInfo`, `/device/runningStatus`, `/processing/upload`, `/processing/progress`, `/config/get`, `/peripheral/*`, `/focus/control`, … |
| WebSocket | 8081 | `ping` → `pong`, plus statusberichten zoals `{"module":"STATUS_CONTROLLER","type":"WORK_STARTED","info":"working"}` |
| HTTP | 8329 | camera: `/snap` geeft een testbeeld (grijs raster) |

- De app herkent het model aan de firmwareversie: `V40.54.xxx`, waarbij **54** het versionId van de F2 Ultra is.
- Het serienummer komt uit het veld `machine_type` van `/system?action=version_v2`.
- Een opdracht is een tar-archief (`xtool.xf`) met `motion.gcode`. Coördinaten zijn in mm, met de oorsprong linksboven
  en Y naar beneden. Vermogen staat als `S` en snelheid als `F`.
- De antwoordvormen en statusberichten komen uit de code van xTool Studio zelf, en uit het mock-profiel van de
  F2 Ultra dat in de extensie zit (`exts.zip` → `GS004-CLASS-4/index.js`).

## Beperkingen

- **Protocol V1.** Echte F2 Ultra's gebruiken volgens xTools eigen notities **V2** (`wss://…:28900`, met koppelen).
  Het pad ontwerpen → G-code → upload → start/pauze/klaar test je wel; de V2-verbindingscode van de app niet.
- **Camera, hoogtemeting en kalibratie** worden niet nagebootst. De hoogtemeting heeft een camerafoto van een IR-laserpunt
  nodig, plus fabriekskalibratie (`global_calib.json`, `global_ir.json`, `local_ir.txt`) in een onbekend formaat.
  De simulator meldt bij het opstarten "Z onbekend", zodat de app de hoogtecontrole overslaat.
  Zet je de Z-hoogte met `z`, dan moet die gelijk zijn aan *dikte + 6 mm*, anders wil de app opnieuw meten.
- **Machine vinden:** de netwerkscan van de app slaat zijn eigen IP-adres over en scant alleen het lokale /24-netwerk.
  Gebruik dus **IP-verbinding** met `127.0.0.2`.
- Firmware-updates, wifi-instellingen, framing (kader lopen) en batchbewerking zijn nog niet of maar minimaal nagebootst.

## Let op na een oude simulatorversie

xTool Studio bewaart de kalibratiebestanden per serienummer in
`~/.config/xTool Studio/atomm/GS004-CLASS-4/<SN>/`. Een simulatorversie van vóór 7-12-2026 gaf daar lege bestanden
(`{}`), waarop de hoogtemeting van de rekenkern crasht. Gooi die drie bestanden dan weg.
