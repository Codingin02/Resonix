# Resonix v7.0 (Rust + C++20)

Personal Windows desktop audio suite powered by a **zero-GC native C++20 + Rust engine**, classic Walnut / Brushed Silver / Bronze desktop UI (`Resonix.exe`), Windows Setup Wizard (`ResonixSetup.exe`, Inno Setup 6 with UAC prompt & install folder picker), synced CLI (`Resonix.exe --cli`), and mobile Web Audio player (`web/player.html`) with 3D Surround, honest source detection, and Dynamic Island / background playback fixes.

## Arsitektur Engine Native (v7.0 — Zero C# / Zero GC)

| Komponen | Bahasa | File | Peran |
|---|---|---|---|
| **WASAPI Capture** | **C++20** (MMCSS `Pro Audio`) | `native/wasapi_capture.cpp` → `bin/wasapi_capture.exe` | Loopback sistem & per-aplikasi Win11 (`VAD\Process_Loopback`), prioritas thread real-time, enumerasi sesi UTF-8 |
| **Server & DSP Core** | **Rust** (pure stdlib, LTO) | `engine/src/*.rs` → `bin/resonix_engine.exe` | HTTP/1.1 + Range `206`, WebSocket RFC 6455, DSP Surround 3D Pro Logic II + Haas + VBAP, FFT `0x31` 256-pt, VBAN UDP 24/16-bit, HLS ALAC, WebRTC WHEP relay |
| **Desktop Launcher** | **C++20** (Win32) | `launcher/ResonixLauncher.cpp` → `Resonix.exe` | Single-instance mutex, ikon tertanam Nano Banana, tanpa jendela terminal hitam |
| **Desktop Control UI** | Python + Tk 9.0 | `scripts/resonix_gui.py` | UI konfigurasi desktop (Transmitter, Receiver, Multi-Output, Setup Wizard, QR Code) |
| **Web Player (HP)** | HTML/CSS/JS | `web/player.html` | Player mobile Android/iOS (PCM 3D, Stream FLAC/ALAC, WebRTC, EQ 8-band, Dynamic Island) |

## Klasifikasi Fitur

### Transmitter (Laptop → HP)
- **Web Player (QR / USB)** — browser HP tanpa instal app (`PCM` 3D, `Stream` FLAC 24-bit / ALAC iOS / AAC, `WebRTC` Opus 510 kbps UDP + `USB ADB Reverse`)
- **VBAN UDP (6980)** — PCM 24/16-bit tanpa kompresi ke **VBAN Receptor**, lengkap dengan **QR download Android & iOS**
- **SonoBus P2P** — P2P Lossless UDP latensi rendah (~15–40 ms), lengkap dengan **QR download Android & iOS**

### Receiver (HP → Laptop)
- **Bluetooth Audio Receiver (Native)** — A2DP Windows
- **Hotspot / Wi-Fi Audio (`scrcpy`)** — Opus 128 kbps adaptive buffer (5 GHz `75 ms` / Hotspot `120 ms` / Wi-Fi `250 ms`), speaker HP tetap nyala atau mute
- **Pair Nirkabel** — kode 6 digit tanpa kabel

### Multi-Output & Utilitas (Laptop)
- **Voicemeeter Potato (A1–A5)** — TWS + headset kabel bersamaan
- **Rapikan / Pulihkan Sound VAIO** — sisakan hanya `out6` / `in6` atau pulihkan semua jalur virtual

### Setup & Komponen
- Gate setup awal memeriksa `wasapi_capture.exe` (C++20), `resonix_engine.exe` (Rust), `FFmpeg`, `MediaMTX`, `ADB & scrcpy`, serta opsional `Voicemeeter Potato` (`UAC`), `SonoBus` (`UAC`), dan `Bluetooth Audio Receiver` (`Microsoft Store`).

## Build Native & Installer
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1
```
Memerlukan MinGW-W64 `g++` + `windres`, Rust `cargo` (`x86_64-pc-windows-gnu`), dan Inno Setup 6 (`ISCC.exe`). Menghasilkan:
- `bin\wasapi_capture.exe`
- `bin\resonix_engine.exe`
- `Resonix.exe`
- `dist\ResonixSetup.exe`

## Mode CLI & Self-Test
- `Resonix.exe --cli` atau `Resonix.bat --cli` — menu interaktif terklasifikasi (`tx`, `qr`, `qr-apps`, `vban <IP> [24|16]`, `sonobus`, `status`, `stop`, `menu`, `0`)
- `bin\resonix_engine.exe --self-test` — unit test bawaan Rust (VBAP, kurva jarak, klasifikasi sumber audio, `keepalive.wav` 8s `20 Hz`, FFT `0x31`, VBAN 24-bit UDP)

## Measured Latency (Ping Benchmark, 2.4 GHz Ch 10)

| Jalur & Kondisi | Min | Rata-rata | Max | Loss | Link Speed |
|---|---:|---:|---:|---:|---:|
| Laptop → Router (`192.168.0.1`) | `0 ms` | `1 ms` | `6 ms` | 0% | 144.4 Mbps |
| Laptop → HP (sebelum optimasi AX203, 40 MHz) | `17 ms` | `66 ms` | `135 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah Power Plan + USB Suspend OFF) | `9 ms` | `44 ms` | `89 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah AX203 `20 MHz Only` + tuning) | `3 ms` | `35 ms` | `99 ms` | 0% | 144.4 Mbps |

## Design
Zero background services, zero auto-startup. Private personal utility (MIT License).
