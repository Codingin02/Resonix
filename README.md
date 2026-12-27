# Resonix

Personal Windows audio bridge with a scrolling interactive CLI (no screen clearing, background modules) — phone audio to laptop (Bluetooth & 5 GHz Hotspot/Wi-Fi), laptop audio to phones via QR code, and multi-headset output routing.

## Modes
- **`[1]` Bluetooth** — native Windows A2DP receiver
- **`[2]` Hotspot / Wi-Fi** — auto-detects 5 GHz hotspot (75 ms), 2.4 GHz hotspot (120 ms), or LAN Wi-Fi (250 ms); runs in background with `--audio-source=playback --audio-dup` so the phone speaker stays on (`2 mute` silences phone speaker)
- **`[3]` Wireless Pairing** — cable-free 6-digit pairing inline
- **`[4]` Laptop → HP (QR)** — live WASAPI loopback audio streamed to one or more phones via WebSocket (`ws://`); classic wood/silver hi-fi player featuring an expandable Spotify-style Dynamic Island pop-up (ON/OFF, Mute, Volume, EQ — no skip controls), 360° circular spectrum around the wooden `R` medallion button, continuous `Super Ultra` ↔ `Super Stabil` latency slider, and 4 classic finishes (`Walnut`, `Mahogany`, `Marantz`, `Graphite`). Runs in background (`qr` re-prints QR, `status` shows listeners)
- **`[5]` Multi-Output** — TWS Bluetooth + wired headset routing via Voicemeeter Potato (A1–A5)
- **`[6]` Sound Cleanup** — keep only the true main VAIO Output (`out6`, Voicemeeter Input) and Input (`in6`, Voicemeeter Out B1) via `IPolicyConfig::SetEndpointVisibility`; hide the extra 7+7 slots
- **`[7]` Restore Sound** — restore all 8+8 VAIO endpoints

## CLI Commands
Type commands continuously in one scrolling terminal (`resonix > `):
- `1`–`7` run any mode (`2 mute` mutes phone speaker)
- `qr` re-print active QR code and listener count
- `status` show active `[2]`, `[4]`, and `[5]` state
- `stop`, `stop 2`, `stop 4`, `stop all` stop background streams
- `menu` / `help` re-print commands without clearing history
- `0` / `exit` stop background streams and quit

## Measured Latency (Ping Benchmark, 2.4 GHz Ch 10)

| Jalur & Kondisi | Min | Rata-rata | Max | Loss | Link Speed |
|---|---:|---:|---:|---:|---:|
| Laptop → Router (`192.168.0.1`) | `0 ms` | `1 ms` | `6 ms` | 0% | 144.4 Mbps |
| Laptop → HP (sebelum optimasi AX203, 40 MHz) | `17 ms` | `66 ms` | `135 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah Power Plan + USB Suspend OFF) | `9 ms` | `44 ms` | `89 ms` | 0% | 300 Mbps |
| Laptop → HP (setelah AX203 `20 MHz Only` + tuning) | `3 ms` | `35 ms` | `99 ms` | 0% | 144.4 Mbps |
| Laptop → HP (saat lonjakan putus-nyambung) | `22 ms` | `108 ms` | `183 ms` | 0% | 144.4 Mbps |

```text
Router (192.168.0.1)       | █ 1 ms avg (max 6 ms)
HP - AX203 Optimal (20MHz) | ███████ 35 ms avg (max 99 ms)
HP - Power Plan Fixed      | █████████ 44 ms avg (max 89 ms)
HP - Sebelum Optimasi      | █████████████ 66 ms avg (max 135 ms)
HP - Saat Lonjakan (Lag)   | ██████████████████████ 108 ms avg (max 183 ms)
```

## Mode & Buffer Configuration

| Mode | Jalur Koneksi | Audio Buffer | Output Buffer | Codec |
|---|---|---:|---:|---|
| `[2]` Hotspot 5 GHz | HP ↔ Laptop langsung | `75 ms` | `15 ms` | Opus `128 kbps` |
| `[2]` Hotspot 2.4 GHz | HP ↔ Laptop langsung | `120 ms` | `20 ms` | Opus `128 kbps` |
| `[2]` Wi-Fi 2.4 GHz | HP → Router → Laptop | `250 ms` | `30 ms` | Opus `128 kbps` |
| `[1]` Bluetooth Native | HP → Laptop (A2DP) | Windows default | Windows default | SBC/AAC |
| `[4]` Laptop → HP (QR) | Laptop → Browser HP (`ws://`) | `50 / 90 / 160 ms` | `20 ms` chunks | Stereo PCM `16-bit` |
| `[5]` Voicemeeter Potato | Laptop → A1–A5 | Delay kabel `120–200 ms` | — | `48 kHz` |

## Device Compatibility

| Perangkat | `[1]` Bluetooth (HP → Laptop) | `[2]`/`[3]` Hotspot/Wi-Fi (HP → Laptop) | `[4]` Laptop → HP (QR) |
|---|---|---|---|
| **Samsung (Android)** | Didukung penuh (A2DP) | Didukung penuh (`scrcpy` + `--audio-dup`) | Chrome / Samsung Internet |
| **Huawei (HarmonyOS / EMUI)** | Didukung penuh (A2DP) | Didukung *(jika ADB/Wireless Debugging aktif)* | Huawei Browser / Petal / Chrome *(fallback `Blob`)* |
| **iPhone / iPad (iOS)** | Didukung penuh (A2DP) | Tidak didukung *(khusus Android ADB)* | Safari 13–26 *(safe-area, `playsinline`, silent WAV bypass tombol Silent, `audioSession` iOS 17+)* |

## Design
Zero background services, zero auto-startup. Private personal utility.
