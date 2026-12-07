# Wiimote Hub – projectoverzicht

Hobbyproject van Lucas: een eigen Mac-app om Wii-remotes (Wiimotes) te verbinden,
uit te lezen en aan te sturen (geluid, trillen), met als einddoel ook gebruik via Steam.

**Werkafspraken:** antwoorden in het Nederlands, kort en bondig. Beeldmateriaal of een
passend artefact mag als dat iets duidelijker maakt.

---

## Stand van zaken (5 december 2026)

| Onderdeel | Status |
|---|---|
| Venster met 4 spelers (batterij, knoppen, beweging, IR-punten) | gebouwd, getest met nep-Wiimote |
| Trillen, piep, geluid afspelen via Wiimote-speaker | gebouwd, getest met nep-Wiimote |
| Geluidsbibliotheek (map `geluiden`, audio + video, cache, slepen) | gebouwd en getest (omzetten werkt) |
| Event-triggers (knoppen, schudden, sensorbar, ...) → geluid/trillen | gebouwd, getest |
| Herstart-knop (⌘R), wordt blauw bij nieuwe versie | gebouwd |
| Logbestand `hub-log.txt` (ook crashes) | werkt |
| **Wiimote verbinden met de Mac** | **lukt niet** – zie hieronder |

### Het grote probleem: verbinden op Apple Silicon
- Laptop: MacBook Pro, Apple Silicon (arm64), macOS 27.2.1, Python 3.13 (conda: `~/tudelft-conda`).
- Gewoon koppelen via Bluetooth-instellingen: de Wiimote verschijnt, maar koppelen lukt niet
  (macOS vraagt sinds Monterey een pincode die je niet kunt invoeren).
- Geprobeerd: verbinden zonder koppelen via IOBluetooth (zoals Dolphin), in `wiimote_bt.py`.
  - Zoeken werkt: de Mac **ziet** "Nintendo RVL-CNT-01".
  - Basisverbinding (`openConnection…authenticationRequired:NO`) geeft na 20 s een
    **time-out (0xe00002d6)**. Ook de L2CAP-kanalen 0x11/0x13 gaven eerder een time-out.
  - Conclusie: de Bluetooth van de Mac bereikt de Wiimote niet. Dit past bij wat anderen
    melden over Apple Silicon.
- Nog te proberen: 1+2 in plaats van het rode sync-knopje (kleine kans).

### Mogelijke oplossingen
1. **Brug-apparaat (voorkeur):** Raspberry Pi / Linux / Windows / Steam Deck verbindt de
   Wiimote en stuurt de input via wifi (UDP) naar de Hub; geluid gaat terug.
   Per Wiimote ±25 bytes, ±100 Hz, alleen de nieuwste stand sturen (geen wachtrij).
2. **USB-Bluetooth-dongle met eigen Bluetooth-stack** (zoals Dolphin passthrough, via libusb):
   een grote klus, afhankelijk van de dongle, en ook bij Dolphin wisselend succes op Apple Silicon.

---

## Bestanden (`~/Programma's/wiimote/`)

| Bestand | Inhoud |
|---|---|
| `Wiimote Hub.command` | Starter (dubbelklik). Installeert `hidapi`, `tkinterdnd2`, `pyobjc-framework-IOBluetooth`; logt naar `hub-log.txt` |
| `Wiimote Hub.bat` | Starter voor Windows (dubbelklik). Installeert `hidapi` en `tkinterdnd2`; logt naar `hub-log.txt`. Niet in Program Files zetten (alleen-lezen) |
| `wiimote_hub.py` | Venster (tkinter) in Wii-menu-stijl: licht/blauw, ronde 'kanaal'-tegels per speler met tv-ruis als er niets verbonden is, onderbalk met klok + ronde Herstart/Stop-knoppen, zijpaneel Geluiden/Triggers. Schaalt mee met het venster; volledig scherm via knop, ⌘F of F11 (Esc = terug), ook op ultrawide. Alles zelf getekend, geen Nintendo-assets |
| `beeldmateriaal/` | Originele ruis-GIF + kant-en-klare ruis-GIF's per schaal (`ruis_100.gif` … `ruis_300.gif`, rechthoekig, 85 beelden à 30 ms). De app kiest de kleinste die past, snijdt op het midden bij, speelt elk 2e beeld af en rondt de hoeken af met hoekstukjes. Ook `hand.png` (muis) |
| `maak_hand.py` | Maakt de muiscursor `beeldmateriaal/hand.png` uit `hand_bron.png` (cijfer weg, zwart-wit, vingertop in het midden = klikpunt) |
| `snij_ruis.py` | Snijdt de ruis uit de originele GIF (logo weggeplakt, schoon stuk herhaald) per schaal |
| `wiimote_hub.py.bak-donker` | Vorige (donkere) versie van het venster, als reservekopie |
| `wiimote_core.py` | Wiimote-logica, los van de interface: `Wiimote`, `Manager`, `HidTransport`, events, speaker, trillen |
| `wiimote_bt.py` | macOS: Wiimote zoeken/verbinden zonder koppelen (IOBluetooth via PyObjC); ook echt koppelen met zelf gegeven pincode (`Scanner.pair`, zoals Dolphin's WiimotePair) |
| `wiimote_pair.py` | Koppelen zonder pincode typen. Windows: Bluetooth-API (`bthprops.cpl`, zoals Dolphin): oude halve koppelingen wissen, pincode = eigen BT-adres omgekeerd (sync-knopje) of Wiimote-adres (1+2), HID-dienst aan. Knop **Koppelen** in de hub (rechtsklik = 1+2) |
| `wiimote_audio.py` | Omzetten (afconvert → avconvert → ffmpeg), klaarmaken voor de speaker (hoogdoorlaat 350 Hz, compressor, in-/uitfaden), ADPCM/PCM-codering, `Library` met cache (`CODEC_VERSION` ophogen = cache vernieuwen) |
| `wiimote_adpcm.py` | Yamaha-ADPCM: snelle en trellis-codering, decoder volgen, `settle` (decoder terug naar nul) |
| `geluiden/` | Geluiden en video's voor de bibliotheek |
| `.cache/` | Omgezette geluiden (verborgen, ruimt zichzelf op) |
| `triggers.json` | Triggerregels: `{"enabled": true, "rules": [{"event", "sound", "rumble"}]}` |
| `hub-log.txt` | Log van de laatste start |
| `wiimote_reader.py` | Eerste simpele terminal-uitlezer (oud) |

**Transportlaag:** `Wiimote` praat met een `link` met `write(data)`, `read(size, timeout_ms)` en
`close()`. Nu: `HidTransport` (gekoppeld, via hidapi) en `BTLink` (zonder koppelen).
Een brug-apparaat kan straks gewoon een derde transport worden (bijv. `UdpLink`).

---

## Technische notities (Wiimote-protocol)
- Rapportmodus `0x37`: knoppen + versnelling + 10 bytes IR + 6 bytes extensie, continu (~100 Hz).
- IR-camera aanzetten: `0x13 04`, `0x1A 04`, registers `B00030=08`, gevoeligheid
  `B00000` / `B0001A`, modus `B00033=01` (basic), `B00030=08`.
- Na elk statusrapport (`0x20`) moet de rapportmodus opnieuw worden gezet.
- Trillen: bit 0 van de eerste byte van **elk** uitgaand rapport.
- Speaker: `0x14 04` aan, `0x19 04` dempen, registers `A20009=01`, `A20001=08`,
  config `A20001 = 00 FF RR RR VV 00 00`, `A20008=01`, `0x19 00` ontdempen;
  data via `0x18` (max. 20 bytes, lengte << 3).
  - ADPCM (Yamaha, 4 bit): 3000 Hz, deler 6 MHz/3000, volume max 0x40 → 75 pakketjes/s.
  - ADPCM 4000 Hz (deler 1500) → 100 pakketjes/s: meer hoge tonen, maar meer verlies (zie
    metingen). 5 en 6 kHz zijn getest en weer weggehaald. Volgens de Linux-driver is via
    Bluetooth ~1000–4000 Hz realistisch; Dolphin meldt dat originele (niet-TR) Wiimotes
    speakergeluid zonder "sniff mode" (niet instelbaar op Windows) vaak verminkt afspelen.
  - **Oordeel Lucas (7 dec): ADPCM 3 kHz klinkt het best**; volume boven 100%
    (register tot 0x7F) hielp niet → weer weggehaald. Volledig verstaanbare spraak lukt
    niet met deze Wiimote via Windows; een Wii Remote Plus (TR) zou beter moeten gaan.
  - Verstaanbaarheid (SII-schatting, 7 dec): binnen de doorgelaten band is spraak al
    volledig; wat ontbreekt zijn de hoge tonen. 3 kHz ≈ 0,40 · 4 kHz ≈ 0,49 · 5 kHz ≈ 0,57.
    EQ/hoge tonen opkrikken hielp niet. Alleen een hogere samplerate (of luider) helpt nog.
  - Na elk geluid schrijft `_play` een regel `· speaker P1: …` in het log: gehaalde
    pakketjes/s, hoe laat, langste write, en foutmeldingen van de Wiimote (rapport `0x22`
    op `0x18` met foutcode ≠ 0 = speakerdata geweigerd).
  - **Metingen op echte Wiimote (7 dec, Windows, originele RVL-CNT-01, foutcode altijd 4):**
    - Geweigerd: 3 kHz ~5–8%, 4 kHz ~15–18%, 5 kHz ~21%, 6 kHz ~29%. Willekeurig verdeeld,
      vanaf het begin van een geluid; bij half tempo nog ~1%.
    - Helpt **niet**: 5% trager sturen, tijdens afspelen alleen knoppen rapporteren,
      IR-camera uit, pakketjes op de invoerrapporten van de Wiimote laten aansluiten (erger).
    - Geen bevestiging per pakketje (bit 0x02 op `0x18` doet niets). Antwoordtijd van de
      Wiimote 16–36 ms (mediaan ~22), sterk wisselend → een weigering is niet betrouwbaar
      aan één pakketje te koppelen; herstel achteraf leverde in simulatie weinig op.
    - Een geweigerd pakketje geeft vooral een DC-sprong (hoorbaar als tikje) + 13 ms
      weg; binnen de speakerband ~25 dB onder het signaal. SII-schatting incl. verlies:
      3 kHz 0,35 · 4 kHz 0,37 · 5 kHz 0,41 · 6 kHz 0,43 → het oor moet kiezen.
    - Invoerrapporten komen met ~93/s binnen (niet 100).
  - PCM (8 bit signed): 2000 Hz, deler 12 MHz/2000, volume max 0xFF → 100 pakketjes/s.
  - Speaker blijft 10 s "warm" na afspelen (snelle triggers), daarna uit.
  - Warm = alleen dempen/ontdempen, dus de ADPCM-decoder onthoudt waar hij was. Na elk
    geluid (ook als het onderbroken wordt) stuurt `_play` een kort staartje dat de
    decoder naar nul brengt; anders begint het volgende geluid vervormd (getest in simulatie).
- Batterij: byte 6 van het statusrapport (~0xC8 = vol), plus een vlag voor bijna leeg.

## Ideeën en plannen
- **Steam:** virtuele controller. Windows: `vgamepad` (ViGEmBus, retired maar werkt);
  Linux/Steam Deck: `uinput`. Liever een DualShock 4 nadoen dan een Xbox-controller,
  vanwege de bewegingskanalen. Op macOS vergt een virtuele controller een DriverKit-driver met
  beperkte Apple-rechten (niet praktisch).
- Input bundelen en via UDP doorsturen (zie brug-apparaat).
- Trilpatronen, Mii's uitlezen uit het EEPROM, "piep om terug te vinden" (bestaat al).
- Lo-fi geluid is juist leuk: elk audio-/videofragment comprimeren en afspelen.

## Werkwijze bij nieuwe versies
Claude zet bestanden direct in `~/Programma's/wiimote/` (map is aan de chat gekoppeld);
de Herstart-knop in de app wordt dan blauw. Na een test leest Claude `hub-log.txt`.
