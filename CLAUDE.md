# CLAUDE.md: verder werken aan xtool-linux met Claude Code

Deze repo maakt van de officiële Windows-installer van xTool Studio een werkende Linux-installatie.
Lees eerst `FINDINGS.md`: daar staat hoe de app in elkaar zit en waarom elke aanpassing nodig is.

## Opbouw

- `install.sh`: het hele proces: uitpakken → Linux-Electron → native modules → patches → installeren in `~/.local/share/xtool-studio`
- `uninstall.sh`: verwijderen (`--purge` haalt ook instellingen en cache weg)
- `files/un7z.py`: 7z-uitpakker met alleen de Python-standaardbibliotheek (LZMA, LZMA2, BCJ, BCJ2); reserve als 7-Zip ontbreekt
- `files/extract_asar.py`: pakt `app.asar` uit (alleen standaardbibliotheek)
- `files/patch_app.py`: zet `rpc-preload.mjs` om naar CommonJS; **stopt met een foutmelding** als de imports veranderen
- `files/system-rs-linux.js`: JS-vervanger voor de Windows-only native module `@atomm-studio/system-rs`
- `files/algo-server-linux-x64` en `files/sockbridge.py`: draaien de Windows-algo-server onder Wine, achter de Unix-socket die de app verwacht
- `files/ico2png.py`: zet het icoon om
- `simulator/`: nagebootste F2 Ultra (protocol V2 en V1) om de app zonder machine te testen; zie `simulator/README.md`

## Werkafspraken

- Zet **nooit** bestanden of binaries van xTool (de `.exe`, uitgepakte app, DLL's) in deze repo: alleen eigen scripts.
- Alleen de Python-standaardbibliotheek en standaard-CLI-tools (bash, curl, unzip, tar, openssl, optioneel 7z, wine).
  Geen pip of npm nodig voor de gebruiker.
- Root is niet nodig: alles gaat naar `~/.local`. Ondersteunde distro's: Debian, Ubuntu, Linux Mint, Arch (en afgeleiden).
- Draai Python-scripts op onvertrouwde invoer met `python3 -I`.
- Downloads altijd checksum-controleren (Electron: `SHASUMS256.txt`; npm: `dist.shasum`).
- Documentatie in het Nederlands; commitberichten in het Engels.

## Testen na een wijziging

```bash
./install.sh /pad/naar/xTool-Studio-X64-<versie>.exe
xtool-studio > /tmp/xtool.log 2>&1      # in de app: afbeelding importeren → Verwerken/Voorbeeld, daarna afsluiten
grep -iE 'preload-error|algo invoke|spawned|algoServerPid' /tmp/xtool.log
```
Je verwacht: geen `preload-error`, `[xTool Studio-algo-server] spawned`, en `algo invoke result … ` met `code: 0`.

Algo-server los testen (zonder UI):
```bash
D=~/.local/share/xtool-studio/app/resources/tools/algo-server
ALGO_SERVER_ENDPOINT=/tmp/as.sock ALGO_SERVER_PLUGIN_DIR=$D/plugins ALGO_SERVER_TOKEN=x \
  XTOOL_WINEPREFIX=~/.local/share/xtool-studio/wineprefix $D/algo-server-linux-x64 &
curl --unix-socket /tmp/as.sock http://x/api/v1/health     # {"status":"ok",...}
```

## Bij een nieuwe xTool-versie

1. Draai `install.sh` met de nieuwe `.exe`. De Electron-versie en de versies van de native modules worden automatisch bepaald.
2. Faalt `patch_app.py`? Bekijk dan `resources/app/.vite/build/rpc-preload.mjs` en pas de lijst `known` aan.
3. Start de app niet door een ontbrekende native module? Zoek in `node_modules` naar `*.node` met alleen win32-builds
   en kies dan: een npm-prebuild ophalen (zoals `usb`) of een JS-shim schrijven (zoals `system-rs`).
4. Werk de geteste versie bij in `FINDINGS.md` en `README.md`.

## Simulator testen

```bash
python3 simulator/f2sim.py --auto-start 5 --out /tmp/f2sim-out &
xtool-studio > /tmp/xtool.log 2>&1     # IP-verbinding 127.0.0.2 → ontwerp → Start
```
Kijk in de simulatoruitvoer naar `(UNHANDLED)`: dat zijn verzoeken die de simulator nog niet kent. De verwachte
antwoordvorm vind je in `exts.zip` → `GS004-CLASS-4/index.js` (zoek op het pad), met `transformResult`.

## Openstaand werk (goede volgende opdrachten)

- Simulator: V2 vergelijken met een echte F2 Ultra; framing (kader lopen), batch, firmware-update en live camera (`media_stream`) nabootsen.
- Simulator: formaat van de kalibratiebestanden uitzoeken (door `GS004CorrectImageSync`/`GS004MeasureLocalSync`
  via de algo-server te testen), zodat de camera en hoogtemeting ook werken.
- Testen op Debian 12/13, Linux Mint en Arch; installatie-instructies per distro bijwerken.
- Een opdracht echt naar een machine sturen via wifi testen.
- USB-verbinding (netwerk-over-USB, `201.234.x` / `172.25.x`) onderzoeken: welke host-IP verwacht de app op Linux?
- Optioneel: `.desktop`-bestandskoppeling voor `.xcs`-projecten (MIME-type registreren).
- Optioneel: AppImage- of Flatpak-variant die de gebruiker zelf bouwt (zonder xTool-bestanden te verspreiden).
