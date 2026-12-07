# xTool Studio op Linux

> **Onofficieel.** Dit project hoort niet bij xTool/Makeblock en wordt niet door hen ondersteund.
> Deze repo bevat geen software van xTool: het script bouwt de Linux-versie op je eigen computer,
> uit de installer die je zelf bij xTool downloadt. Gebruik op eigen risico, zeker bij het aansturen van een laser.

*English: unofficial installer that turns the official xTool Studio Windows installer into a working
Linux install (Debian/Ubuntu/Mint/Arch). Run `./install.sh xTool-Studio-X64-<version>.exe`.
See [FINDINGS.md](FINDINGS.md) for technical details.*

Bouwt een Linux-versie van xTool Studio uit de officiële Windows-installer.
Getest op Ubuntu 26.04; bedoeld voor Debian, Ubuntu, Linux Mint en Arch.

## Installeren

```bash
# Debian / Ubuntu / Mint
sudo apt install python3 curl unzip 7zip wine
# Arch (zet eerst [multilib] aan in /etc/pacman.conf)
sudo pacman -S --needed python curl unzip 7zip wine

./install.sh ~/Downloads/xTool-Studio-X64-1.11.12.exe
```

Daarna staat **xTool Studio** in het menu, of start je het met `xtool-studio`.
Root is niet nodig: alles komt in `~/.local/share/xtool-studio`.
7-Zip is optioneel (anders gebruikt het script een ingebouwde, tragere uitpakker).
Bij een nieuwe xTool-versie draai je `install.sh` opnieuw met de nieuwe `.exe`.

## Hoe het werkt

xTool Studio is een Electron-app waarvan de code Linux al ondersteunt. Het script:

| Onderdeel | Windows | Linux |
|---|---|---|
| Runtime | gepatchte Electron 36.2.0 | officiële Linux-Electron van dezelfde versie (checksum gecontroleerd) |
| `serialport`, `usb` | win32-prebuilds | linux-x64-prebuilds van dezelfde npm-versie |
| `@atomm-studio/system-rs` | Rust-module | kleine JS-vervanger die `/proc` leest |
| `rpc-preload.mjs` | ES-module, werkt alleen met xTools gepatchte Electron | omgezet naar CommonJS |
| `algo-server` (rekenkern: paden, G-code, afbeeldingen) | Windows-exe | dezelfde exe onder **Wine**, met een brug van Unix-socket naar TCP |

## Bekende beperkingen

- Zonder Wine start de app wel, maar werkt het verwerken en voorbereiden van opdrachten niet.
- USB-verbinding met een machine: zet jezelf in de groep `dialout` (Debian/Ubuntu/Mint) of `uucp` (Arch).
  Wifi- en netwerkverbindingen hebben dat niet nodig.
- De app draait met `--no-sandbox` (de Chromium-sandbox heeft anders root-rechten nodig voor `chrome-sandbox`).
- De ingebouwde updater is voor Windows; update door `install.sh` opnieuw te draaien.
- Onderdelen die alleen voor Windows zijn (firmware-flashen via `esptool.exe`, `RingCheck`) werken niet.

## Meer informatie

- [FINDINGS.md](FINDINGS.md): technische bevindingen; hoe de installer en de app in elkaar zitten
- [simulator/](simulator/README.md): nagebootste **F2 Ultra** om xTool Studio zonder machine te testen
- [CLAUDE.md](CLAUDE.md): instructies om met [Claude Code](https://claude.com/claude-code) verder te werken
  (open de map in Claude Code en vraag bijvoorbeeld *"test dit op Arch"* of *"maak het werkend met xTool Studio 1.12"*)

## Verwijderen

```bash
./uninstall.sh          # instellingen in ~/.config/xTool Studio blijven bewaard
./uninstall.sh --purge  # alles weg
```
