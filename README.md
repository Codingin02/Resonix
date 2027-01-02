# Resonix v7.1

Personal Windows audio suite with an organic Walnut studio desktop UI (`Resonix.exe`), Audacity-style live stereo VU meter and waveform monitor, Windows Setup Wizard (`ResonixSetup.exe`, Inno Setup 6 with UAC prompt and `D:\Programs\Resonix` default install folder), synced CLI (`Resonix.exe --cli`), and mobile Web Audio player (`web/player.html`) with 3D Surround, honest source detection, unified menu, studio buffer fader, and background / Dynamic Island playback fixes.

## Klasifikasi Fitur

### Transmitter (Laptop → HP)
- **Web Player (QR / USB)** — browser HP tanpa instal app (`PCM` 3D, `Stream` FLAC 24-bit / ALAC iOS / AAC, `WebRTC` Opus 510 kbps UDP + `USB ADB Reverse`)
- **VBAN UDP (6980)** — PCM 24/16-bit tanpa kompresi ke **VBAN Receptor Lite**, lengkap dengan **QR download resmi Android & iOS** yang telah diverifikasi
- **SonoBus P2P** — P2P Lossless UDP latensi rendah, lengkap dengan **QR download resmi Android & iOS** yang telah diverifikasi

### Receiver (HP → Laptop)
- **Bluetooth Audio Receiver (Native)** — A2DP Windows
- **Hotspot / Wi-Fi Audio (`scrcpy`)** — Opus 128 kbps adaptive buffer (5 GHz `75 ms` / Hotspot `120 ms` / Wi-Fi `250 ms`), speaker HP tetap nyala atau senyap
- **Pair Nirkabel** — kode 6 digit tanpa kabel

### Multi-Output & Utilitas (Laptop)
- **Voicemeeter Potato (A1–A5)** — TWS + headset kabel bersamaan
- **Rapikan / Pulihkan Sound VAIO** — sisakan jalur utama atau pulihkan semua jalur virtual

### Setup & Komponen
- Gate setup memeriksa seluruh komponen inti serta `FFmpeg`, `MediaMTX`, `ADB & scrcpy`, `Voicemeeter Potato` (`UAC`), `SonoBus` (`UAC`), dan `Bluetooth Audio Receiver` (`Microsoft Store`).

## Tautan Resmi Aplikasi Pendamping (Terverifikasi)
- **VBAN Receptor Lite (Android):** https://play.google.com/store/apps/details?id=vbaudio.vbanreceptorlite
- **VBAN Receptor Lite (iOS):** https://apps.apple.com/app/vban-receptor-lite/id1220009303
- **SonoBus (Android):** https://play.google.com/store/apps/details?id=com.sonosaurus.sonobus
- **SonoBus (iOS):** https://apps.apple.com/app/sonobus/id1523236365

## Build & Installer
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1
```
Menghasilkan:
- `bin\wasapi_capture.exe`
- `bin\resonix_engine.exe`
- `Resonix.exe`
- `dist\ResonixSetup.exe`

## Mode CLI & Self-Test
- `Resonix.exe --cli` atau `Resonix.bat --cli` — menu interaktif terklasifikasi (`tx`, `qr`, `qr-apps`, `vban <IP> [24|16]`, `sonobus`, `status`, `stop`, `menu`, `0`)
- `bin\resonix_engine.exe --self-test` — unit test bawaan server audio

## Measured Latency (Ping Benchmark, 2.4 GHz Ch 10)

| Jalur & Kondisi | Min | Rata-rata | Max | Loss | Link Speed |
|---|---:|---:|---:|---:|---:|
| Laptop → Router (`192.168.0.1`) | `0 ms` | `1 ms` | `6 ms` | 0% | 144.4 Mbps |
| Laptop → HP (sebelum optimasi AX203, 40 MHz) | `17 ms` | `66 ms` | `135 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah Power Plan + USB Suspend OFF) | `9 ms` | `44 ms` | `89 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah AX203 `20 MHz Only` + tuning) | `3 ms` | `35 ms` | `99 ms` | 0% | 144.4 Mbps |

## Design
Zero background services, zero auto-startup. Private personal utility (MIT License).
