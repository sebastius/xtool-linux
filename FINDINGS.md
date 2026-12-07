# Bevindingen: xTool Studio onder Linux

Technisch verslag van hoe de Windows-installer van xTool Studio 1.11.12 (december 2026) in elkaar zit
en wat er nodig was om hem op Linux te laten draaien.

## Opbouw van de Windows-installer

- `xTool-Studio-X64-<versie>.exe` is een **NSIS**-installer (electron-builder).
- Vanaf een offset van een paar honderd KB zit er een volledig **7z-archief** in, met de app zelf.
  `7z l` op de `.exe` laat alleen de PE-structuur zien; je moet het 7z-archief
  op de signatuur `37 7A BC AF 27 1C` zoeken en van daaruit uitpakken (zie `install.sh`).
- Het archief gebruikt LZMA, LZMA2 en **BCJ2** (x86-filter met 4 invoerstromen).
  `files/un7z.py` is een uitpakker die alleen de Python-standaardbibliotheek gebruikt en dit allemaal ondersteunt.
  Hij is bedoeld als reserve voor systemen zonder 7-Zip.

## Opbouw van de app

| Onderdeel | Inhoud |
|---|---|
| `xTool Studio.exe` | Electron **36.2.0** (Chromium 136), een door xTool gepatchte build (`isXtoolPatched`) |
| `resources/app.asar` | main-procesbundel (`.vite/build/*.js`, ESM) en de renderer (Vue) |
| `resources/app.asar.unpacked` | native modules: `usb` 2.19.2, `@serialport/bindings-cpp` 13.0.0, `@atomm-studio/system-rs` (alleen win32) |
| `resources/tools/algo-server` | `algo-server-win32-x64.exe` (Rust/axum) en 10 plugin-DLL's (paden, G-code, beeldbewerking, tijdschatting, …) |
| `resources/esptool`, `ringcheck`, `tools/7za.exe`, `elevate.exe` | Windows-hulpprogramma's (firmware, updater) |

`package.json` van de app bevat `"platforms": ["darwin","win","linux"]` en een `unpack:linux`-script:
**xTool bouwt intern dus ook een Linux-versie.** De main-code heeft overal paden voor `process.platform === 'linux'`.

## Wat er op Linux misgaat en hoe het is opgelost

1. **Electron-runtime**: vervangen door de officiële `electron-v36.2.0-linux-x64.zip`
   (SHA-256 gecontroleerd tegen `SHASUMS256.txt` van de release).
2. **`usb` en `serialport`**: de npm-pakketten van precies dezelfde versie bevatten `linux-x64`-prebuilds (N-API).
   Die worden van registry.npmjs.org gehaald (sha1 gecontroleerd) en in plaats van de win32-prebuilds gezet.
3. **`@atomm-studio/system-rs`**: een privé Rust/N-API-module (makeblock-registry), die alleen als win32 is meegeleverd.
   Wordt statisch geïmporteerd (`getAppProcesses`), dus de app start niet zonder.
   Vervangen door `files/system-rs-linux.js`, dat dezelfde API (`getAppProcesses`, `getMemoryInfo`, `getOsInfo`) uit `/proc` haalt.
4. **`rpc-preload.mjs`**: wordt via `session.registerPreloadScript({type:'frame'})` in elk frame geladen.
   Standaard-Electron kan geen ES-module-preload laden in een *sandboxed* renderer
   (`SyntaxError: Cannot use import statement outside a module`); xTools gepatchte Electron kan dat blijkbaar wel.
   `files/patch_app.py` zet het om naar `rpc-preload.cjs` (`require("electron")`, `globalThis.crypto`, en *geen*
   eigen `process`-declaratie, want de sandbox geeft die al mee) en past de twee verwijzingen in de bundel aan.
5. **algo-server**: op Linux start de app `resources/tools/algo-server/algo-server-linux-x64` met de omgevingsvariabelen
   `ALGO_SERVER_ENDPOINT=/tmp/algo-server-<pid>-<id>.sock`, `ALGO_SERVER_PLUGIN_DIR`, `ALGO_SERVER_TOKEN`, enzovoort,
   en praat daarna HTTP over die Unix-socket (health check: `GET /api/v1/health`).
   Er bestaat geen Linux-build, maar de Windows-server ondersteunt ook TCP via `ALGO_SERVER_HOST` en `ALGO_SERVER_PORT`
   (als `ALGO_SERVER_ENDPOINT` leeg is). `files/algo-server-linux-x64` is een wrapper die:
   - een vrije TCP-poort kiest, `ALGO_SERVER_ENDPOINT` weghaalt en HOST/PORT zet;
   - paden via `winepath -w` omzet;
   - de `.exe` onder Wine start, met een eigen prefix in `~/.local/share/xtool-studio/wineprefix`;
   - met `files/sockbridge.py` de Unix-socket doorstuurt naar de TCP-poort;
   - bij SIGTERM de server in Wine stopt.
   Alle plugins laden zonder extra DLL's of winetricks (Wine 10.0). De drie meldingen
   `probe version: algo_get_manifest failed` zijn onschuldig: daarna slaagt de metadatascan met `errors=0`.

## Geverifieerd (Ubuntu 26.04, Wine 10.0)

- App start, onboarding (land en privacy), startscherm, discover en editor-canvas.
- In de app: `graphic_image.bitmapCv` → `path_planning.genGCodeSync` → `genBorderGCodeSync` →
  `time_estimate.GCodeTimeEstimateSync` geven allemaal `code: 0, success`, en de G-code-bestanden worden geschreven.
- De eerste keer opstarten van de algo-server duurt ongeveer 2 s, daarna duurt een aanroep een paar honderd ms.
- Na het afsluiten blijven er geen Wine-processen achter.

## Nog niet getest of bekende gaten

- Een opdracht echt naar een machine sturen (wifi zou gewoon moeten werken, het is HTTP op poort 8080).
- USB-verbinding: sommige modellen gebruiken netwerk-over-USB (`201.234.3.1` / `172.25.3.1`, adressen die per OS
  in de code staan, alleen voor WIN en MAC). Op Linux is dat nog onbekend.
- Firmware-updates (`esptool.exe`), RingCheck en de ingebouwde updater: alleen voor Windows.
- Debian, Mint en Arch: het script is ervoor geschreven, maar is daar nog niet gedraaid.
- Onschuldige meldingen in het log die niet met Linux te maken hebben: `aiAgentAction:getRuntimeContext not found`,
  Google One Tap/FedCM en `Failed to check driver status: adapter is empty` (een Windows-drivercheck).

## Communicatie met de machine (F2 Ultra), zie ook `simulator/`

- Machines zoeken: de app scant het lokale /24-netwerk op poort 8080 (`/system?action=version` en `version_v2`)
  en luistert naar versleutelde multicast. Zijn eigen IP-adres slaat hij over. Handmatig kan via **IP-verbinding**.
- Protocol V1: HTTP-REST op 8080, een WebSocket op 8081 (`ping`/`pong` en statusberichten) en een camera op 8329.
  Protocol V2 (huidige firmware): versleutelde UDP-ontdekking (25353/25454), `wss://…:28900` met binaire frames
  (`BA BE`-kop, CRC16), JSON-verzoeken op `/v1/...`, koppelen via `/v1/user/parity` en een bestandsoverdracht
  die de machine aanstuurt. Volledige beschrijving in `simulator/f2sim_v2.py` en `simulator/README.md`.
- Bij IP-verbinding probeert de app eerst V2 (UDP-unicast naar het IP), en valt anders terug op V1.
- Apparaten worden onthouden in IndexedDB `connect-db` → `UseRecords` (per serienummer en protocolversie).
- Het model wordt herkend aan de firmwareversie `V<xx>.<versionId>.<xxx>`; de F2 Ultra heeft versionId 54.
- Een opdracht is een tar-archief `xtool.xf` met `motion.gcode`, `border.gcode`, `description.json` en `preview.jpg`.
  De G-code gebruikt mm, met de oorsprong linksboven en Y naar beneden; commentaar staat achter `#`.
- Vóór het starten controleert de app de bewerkingshoogte: de Z van de laserkop moet gelijk zijn aan materiaaldikte + 6 mm
  (±0,5). Anders volgt een automatische meting (camera + IR-laser + fabriekskalibratie).
- De app bevat zelf een mock-machineconsole (`apps/device-mock-console`, alleen in debugmodus) en per extensie
  een mock-profiel. Die nemen het netwerkverkeer niet mee.
- Als een rekenproces van de algo-server crasht, geeft de server HTTP 500 terug. Wine zou er een crashvenster bij tonen,
  maar `install.sh` zet dat uit (`HKCU\Software\Wine\WineDbg\ShowCrashDialog=0`).

## Fouten zoeken

```bash
xtool-studio 2>&1 | tee /tmp/xtool.log          # log van de main- en renderer-processen
grep -iE 'algo|preload-error' /tmp/xtool.log
```
Logs van de app zelf staan in `~/.config/xTool Studio/logs/`.
