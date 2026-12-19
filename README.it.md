# Driver Linux per Creamware / Sonic Core Pulsar II (snd-pulsar)

[English](README.md) | **Italiano**

![Pulsar Scope: rack modulare, cavo trascinato, mixer SCOPE con meter in tempo reale e tastiera a schermo](docs/media/pulsar-scope-demo.gif)

*Pulsar Scope, la GUI modulare. I livelli dei meter e le note sono stati registrati su un vero Pulsar II mentre suonava il synth sul DSP.*

Driver Linux per le schede audio DSP **Creamware / Sonic Core Pulsar II** (PCI `14b5:0600`, 6× SHARC ADSP-21065L).
È sviluppato tramite reverse engineering del software Windows SCOPE 5.1: il driver kernel `scScope.sys` e la libreria `Sim2k.dll`.

Sito del progetto: **https://pulsar.faghy.it/it**

> È un progetto indipendente, **non affiliato, approvato o supportato da Sonic Core** né da Creamware.
> "Creamware", "Sonic Core", "Pulsar" e "SCOPE" sono marchi dei rispettivi proprietari e sono citati solo
> per indicare l'hardware a cui è destinato il driver.

## Stato

| Funzione | Stato |
|---|---|
| Rilevamento PCI, mappatura BAR0, IRQ | funziona |
| Avvio dei 6 DSP (caricamento OS `puls2os*.21k`) | **funziona**: ogni DSP risponde |
| Clock audio interno 44,1 kHz | **funziona** (verificato: 44.095 campioni/s) |
| 48 kHz | **funziona** (predefinito, come PipeWire) |
| Clock esterno | implementato, non ancora testato |
| Caricamento moduli DSP (linker), uscite analogiche | **funziona**: tono di prova sulle uscite 1/2 |
| Riproduzione audio dal PC (ALSA PCM, PipeWire) | **funziona**: uscita "Pulsar2 Stereo" |
| Registrazione dagli ingressi analogici 1/2 | **funziona**: ingresso "Pulsar2 Stereo" |
| Monitor diretto ingressi → uscite, volumi in `alsamixer` | **funziona**: "DSP Out", "Input Monitor" |
| Installazione con avvio automatico (DKMS + servizio systemd) | **funziona**: la scheda parte da sola all'accensione |
| Servizio `pulsard`: moduli DSP caricati e collegati a scheda accesa (`pulsarctl`) | **funziona** |
| App grafica "Pulsar Scope" (Qt): libreria moduli, trascina e rilascia, cavi, cursori degli ingressi | **funziona** (prima versione) |
| Progetti: salva/apri (`.pulsar`), banco ripristinato da solo dopo un riavvio | **funziona** |
| Pacchetto `.deb` (driver DKMS, servizio, strumenti, app) | **funziona** |
| Dispositivi SCOPE (`.dev`): 36 effetti (EQ, filtri, dinamica, distorsione, phaser, flanger, chorus…) come un unico blocco con manopole in unità reali | **funziona** |
| Manopole in stile SCOPE (Hz, dB…) per dispositivi e moduli comuni, codifica corretta degli ingressi float/interi | **funziona** |
| Mixer di fabbrica di SCOPE (DynamicMixer, MicroMixer, STM 1632, STM 16 S, STM 48 S) come un unico blocco: i canali compaiono collegando gli ingressi, pannello a strisce con fader, pan, mute (On/Muted), mandate aux e meter d'ingresso per canale | **funziona** (DynamicMixer provato sulla scheda) |
| GUI: trascinamento della vista col mouse, zoom verso il puntatore, tastiera MIDI a schermo (mouse + tasti del computer), carico DSP colorato | **funziona** |
| Delay e riverberi (linee di ritardo nella RAM del PC, nuovi ioctl del kernel) | **funzionante** (Delay S provato sulla scheda) |
| Dispositivi "Effect Package" con licenza: sbloccati dalla scheda con il **tuo** file di licenza SCOPE (`sudo pulsar-import-dsp --license TUOSERIALE.v5`) | **funzionante**: 107 dispositivi con licenza |
| Preset di fabbrica (`.pre`): menu dei preset nel pannello del dispositivo, `pulsarctl load_preset` | **funzionante** |
| MIDI dal PC (client ALSA sequencer "Pulsar2 MIDI") + synth di prova polifonico (4 voci) | **funzionante**: note e accordi intonati |
| Synth di fabbrica (array di voci), porte ADAT/S/PDIF/MIDI | da fare |

## Architettura

Come su Windows, il driver kernel si limita a esporre l'hardware. L'avvio dei DSP avviene da userspace:

- **`snd-pulsar.ko`**: modulo kernel. Rileva la scheda e gestisce l'IRQ. Il device hwdep `/dev/snd/hwC<n>D0` permette `mmap` della BAR0 (4 MB).
  Il dispositivo PCM ALSA viene creato quando il loader ha caricato i moduli DSP (ioctl `PULSAR_IOCTL_SET_ROUTE`).
- **`tools/pulsar_loader.py`**: reset della scheda, caricamento degli OS dei DSP, avvio e configurazione del clock.
- **`tools/sc_decode.py`**: decodifica i file DSP di SCOPE (`.21k`/`.dsp`/`.ol`, COFF Analog Devices offuscati).
- **`tools/pulsar_modules.py`**: linker dei moduli DSP (rilocazione, caricamento, catena di esecuzione, collegamenti).
- **`tools/scope_dev.py`**: decodifica i file dispositivo di SCOPE (`.io`/`.dev`/`.mdl`/`.pro`).
- **`tools/pulsard.py`** + **`tools/pulsarctl.py`**: servizio che tiene la scheda dopo l'avvio e accetta comandi (`pulsarctl status`, `load`, `connect`, `set`, `unload`) sul socket `/run/pulsard.sock` (gruppo `audio`).
- **`tools/pulsar_scope.py`**: app modulare "Pulsar Scope" (Qt/PySide6, qualsiasi desktop): si trascinano i moduli
  dalla libreria al banco, si collegano le prese con il mouse, si regolano i valori e si salvano/aprono i progetti
  (`.pulsar`). Si avvia dal menu delle applicazioni. Il banco corrente viene anche salvato da solo e ripristinato all'avvio.
- **`tools/scope_device.py`**: trasforma un dispositivo SCOPE (`.dev`) in un piano di montaggio: moduli DSP, cavi
  interni, prese esterne, parametri con unità e curve di SCOPE (`plan`, `survey`, `raw`).
- **`tools/pulsar_values.py`** / **`tools/pulsar_widgets.py`**: codifica dei valori degli ingressi (fixed 1.31, interi,
  float) e la manopola in stile SCOPE usata da Pulsar Scope.
- **`tools/sharc_dis.py`**: disassemblatore SHARC (port di `sharc_dasm.cpp` di MAME, BSD-3).
- **`docs/`**: note di reverse engineering (mappa registri, protocollo dei comandi, sequenza di boot, clock).

## File DSP (non inclusi)

I file DSP sono di proprietà di Sonic Core e **non sono distribuiti** in questo repository.
Servono l'installer ufficiale `SONIC_CORE_SCOPE_PCI_v5.1.2709-x64_EN.exe` e una licenza valida.
Estrai l'installer con `innoextract` in una cartella `scope_full` accanto al repository:
```bash
innoextract -d ../scope_full SONIC_CORE_SCOPE_PCI_v5.1.2709-x64_EN.exe
```
In alternativa puoi indicare la cartella `App/Dsp` con la variabile `PULSAR_DSP_DIR`.

## Installazione dal pacchetto .deb (Debian / Ubuntu)

Scarica `snd-pulsar_<versione>_all.deb` dalla pagina [Releases](https://github.com/faghy/SONIC_CORE_SCOPE_PCI_x64-Linux-driver/releases), poi:
```bash
sudo apt install ./snd-pulsar_0.6.1_all.deb                          # driver (DKMS), servizio, strumenti, Pulsar Scope
sudo pulsar-import-dsp SONIC_CORE_SCOPE_PCI_v5.1.2709-x64_EN.exe      # una volta: file DSP e dispositivi di Sonic Core
```
Riavvia (o ricarica il modulo) e la scheda parte da sola. Si rimuove con `sudo apt remove snd-pulsar`
(`purge` cancella anche i file DSP importati e il banco salvato). Il pacchetto si costruisce con
`packaging/build-deb.sh`.

## Ardour (e altre applicazioni JACK)

Provato con Ardour 8.12 su Debian 13: riproduzione, registrazione dagli ingressi analogici e tracce MIDI che suonano il synth sul DSP.
Usa il backend **JACK** servito da PipeWire (non il backend ALSA di Ardour: la scheda è già di PipeWire e
il suo buffer ha 4 periodi da 1024 campioni):

```bash
sudo apt install pipewire-jack
sudo cp /usr/share/doc/pipewire/examples/ld.so.conf.d/pipewire-jack-*.conf /etc/ld.so.conf.d/ && sudo ldconfig
```

Nella finestra Audio/MIDI Setup di Ardour scegli **Audio System: JACK** e premi Start (non serve un server JACK,
risponde PipeWire). Porte: `Pulsar2 Stereo:capture_FL/FR` (ingressi analogici 1/2), `Pulsar2 Stereo:playback_FL/FR`
(uscite analogiche 1/2), `Pulsar2 MIDI:Synth In` (MIDI verso il rack DSP). 48 kHz, buffer 1024 campioni (21 ms).

## Installazione dai sorgenti (avvio automatico)

```bash
sudo ./install.sh --dsp-from ../scope_full/app/App/Dsp     # oppure --dsp-from SONIC_CORE_SCOPE_PCI_v5.1.2709-x64_EN.exe
```
Lo script installa le dipendenze (`dkms`, header del kernel) e il driver tramite DKMS, che lo ricompila a ogni
aggiornamento del kernel. Installa anche gli strumenti in `/usr/lib/snd-pulsar`, i file DSP in
`/var/lib/snd-pulsar/dsp` e il servizio `snd-pulsar@.service`. Il servizio parte da solo quando la scheda viene
rilevata e avvia DSP, clock, audio e monitor. Le impostazioni stanno in `/etc/default/snd-pulsar`, i log si leggono
con `journalctl -u 'snd-pulsar@*'`. Disinstallazione: `sudo ./uninstall.sh` (`--purge` rimuove anche i file DSP).

## Compilazione e test

```bash
make                                   # usa /lib/modules/$(uname -r)/build
pulsarctl status                       # con il servizio installato: stato della scheda e dei moduli
pkexec tools/pulsar_test.sh boot       # carica il modulo, avvia i DSP e il clock
pkexec tools/pulsar_test.sh clock      # misura il word clock dei DSP
pkexec tools/pulsar_test.sh boot --tone 440 --volume -40   # tono di prova sulle uscite analogiche 1/2
pkexec tools/pulsar_test.sh reload boot --bus-master --irq --pcm --monitor -12   # scheda audio ALSA/PipeWire + monitor
alsamixer -c Pulsar2                   # volumi "DSP Out" e "Input Monitor"
tools/pulsar_loader.py boot --dry-run  # simulazione senza hardware
```
Altri comandi di `pulsar_test.sh` (tutti richiedono root):
- `info`: legge registri e stato della scheda;
- `diag`: diagnostica sullo stato del bus tra i DSP e della SRAM condivisa;
- `dump`: salva su file i registri e la SRAM della scheda;
- `peek --dsp N --sym NOME`: legge una variabile dall'OS di un DSP in esecuzione;
- `clock`: misura il word clock dei DSP.

## Licenza

Copyright (C) 2026 Serafino Christian (Faghy) <fag@faghy.it>.

GPL-2.0-or-later (vedi [LICENSE](LICENSE)): driver kernel, strumenti e pacchetto. `tools/sharc_dis.py`
deriva da MAME e resta BSD-3-Clause. I file DSP, i device e i preset di Sonic Core non fanno parte del progetto
e restano sotto la loro licenza.
