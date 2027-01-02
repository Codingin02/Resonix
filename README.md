# Resonix v6.0

Personal Windows desktop audio suite with a classic Walnut / Brushed Silver / Bronze GUI (`Resonix.exe`), real Windows Setup Wizard (`ResonixSetup.exe`, Inno Setup 6 with UAC elevation & install folder picker), synced interactive CLI (`Resonix.exe --cli`), and a mobile Web Audio player featuring 3D Surround, honest source detection, and fixed Dynamic Island / background playback.

## Klasifikasi Fitur

### Transmitter (Laptop → HP)
Semua metode kirim audio dari laptop ke HP digabung dalam satu hub **Transmitter**:
- **Web Player (QR / USB)** — langsung buka di browser HP (Android & iOS) tanpa instal app; mendukung **PCM** (3D Surround + EQ 8-band), **Stream** (FLAC 24-bit / ALAC iOS / AAC), dan **WebRTC** (Opus 510 kbps UDP), plus **USB Kabel (ADB Reverse)**
- **VBAN UDP (6980)** — PCM 24/16-bit tanpa kompresi ke **VBAN Receptor**, lengkap dengan **QR download Android (Google Play) & iOS (App Store)**
- **SonoBus P2P** — transmisi P2P Lossless UDP berlatensi rendah (~15–40 ms), lengkap dengan **QR download Android & iOS**

### Receiver (HP → Laptop)
- **Bluetooth Audio Receiver (Native)** — A2DP native Windows
- **Hotspot / Wi-Fi Audio (`scrcpy`)** — Opus 128 kbps adaptive buffer (5 GHz `75 ms` / Hotspot `120 ms` / Wi-Fi `250 ms`), speaker HP tetap nyala (`--audio-dup`) atau mode mute
- **Pair Nirkabel** — pairing 6 digit tanpa kabel (Wireless Debugging)

### Multi-Output & Utilitas (Laptop)
- **Voicemeeter Potato (A1–A5)** — kirim audio laptop ke TWS + headset kabel bersamaan
- **Rapikan Sound VAIO** — sisakan hanya `out6` / `in6` lewat `IPolicyConfig::SetEndpointVisibility`
- **Pulihkan Sound VAIO** — aktifkan kembali seluruh jalur virtual VAIO

### Setup & Komponen
- Gate setup awal memeriksa dan memasang komponen inti (`wasapi_capture.exe`, `FFmpeg`, `MediaMTX`, `ADB & scrcpy`) serta opsional (`Voicemeeter Potato` [UAC], `SonoBus` [UAC], `Bluetooth Audio Receiver` [Microsoft Store]) sebelum masuk ke hub utama.

## Build Installer & Executable
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1
```
Menghasilkan:
- `bin\wasapi_capture.exe` — capture audio WASAPI & process loopback per-aplikasi
- `Resonix.exe` — launcher WinExe tanpa jendela terminal hitam
- `dist\ResonixSetup.exe` — installer Inno Setup 6 (UAC prompt, pilih lokasi folder, komponen pendukung, shortcut Desktop/Start Menu, Uninstaller)

## Mode CLI (Opsional)
Jalankan `Resonix.exe --cli` atau `Resonix.bat --cli` untuk memakai menu teks terklasifikasi dengan dukungan perintah `tx`, `qr`, `qr-apps`, `vban <IP> [24|16]`, `sonobus`, `status`, `stop [web|vban|rx|all]`, `menu`, `0`.

## Dynamic Island & Background Playback (v6.0)
- `/keepalive.wav` ditingkatkan ke `8s` `48 kHz` stereo carrier subsonik `20 Hz` (`~-42.7 dBFS`, exact integer cycles tanpa klik loop) agar melewati ambang durasi `≥5s` & deteksi hening Chromium/iOS WebKit.
- Endpoint `/keepalive.wav` mendukung penuh **`206 Partial Content` (HTTP Range)** dan `HEAD` untuk iOS Safari `AVPlayer`.
- Elemen `<audio>` menggunakan positioning non-`display:none`, `MediaMetadata` artwork ganda (`256px` & `512px`), watchdog resume latar belakang, dan perlindungan transisi `visibilitychange` agar swipe-up / kunci layar tidak mematikan audio.

## Measured Latency (Ping Benchmark, 2.4 GHz Ch 10)

| Jalur & Kondisi | Min | Rata-rata | Max | Loss | Link Speed |
|---|---:|---:|---:|---:|---:|
| Laptop → Router (`192.168.0.1`) | `0 ms` | `1 ms` | `6 ms` | 0% | 144.4 Mbps |
| Laptop → HP (sebelum optimasi AX203, 40 MHz) | `17 ms` | `66 ms` | `135 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah Power Plan + USB Suspend OFF) | `9 ms` | `44 ms` | `89 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah AX203 `20 MHz Only` + tuning) | `3 ms` | `35 ms` | `99 ms` | 0% | 144.4 Mbps |
| Laptop → HP (saat lonjakan putus-nyambung) | `22 ms` | `108 ms` | `183 ms` | 0% | 144.4 Mbps |

## Design
Zero background services, zero auto-startup. Private personal utility (MIT License).
