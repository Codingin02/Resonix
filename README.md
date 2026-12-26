# Resonix

Personal Windows audio bridge — phone audio to laptop (Bluetooth & 5 GHz Hotspot/Wi-Fi), laptop audio to phones via QR code, and multi-headset output routing.

## Modes
- **Bluetooth** — native Windows A2DP receiver
- **Hotspot / Wi-Fi** — auto-detects 5 GHz hotspot (75 ms), 2.4 GHz hotspot (120 ms), or LAN Wi-Fi (250 ms)
- **Wireless Pairing** — cable-free 6-digit pairing
- **Laptop → HP (QR)** — live WASAPI loopback audio streamed to one or more phones via WebSocket (`ws://`); scan the terminal QR code and tap Play (zero app install, zero pip dependencies)
- **Multi-Output** — TWS Bluetooth + wired headset routing via Voicemeeter Potato (A1–A5)
- **Sound Cleanup** — keep only 1 Output (`out1`) and 1 Input (`in1`) VAIO endpoint via `IPolicyConfig::SetEndpointVisibility`; disable/restore the extra 7+7 channels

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

## Design
Zero background services, zero auto-startup. Private personal utility.
