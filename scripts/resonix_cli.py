#!/usr/bin/env python3
"""Resonix v6.0 - Synced classified interactive CLI (backed by resonix_core)."""

from __future__ import annotations

import os
import sys
from typing import Dict, List, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import cast_server  # noqa: E402
import resonix_core as core  # noqa: E402

# ANSI colors (classic walnut / brushed silver / warm bronze palette)
C_RST = "\x1b[0m"
C_BRONZE = "\x1b[33m"
C_GREEN = "\x1b[32m"
C_YELLOW = "\x1b[33m"
C_RED = "\x1b[31m"
C_WHITE = "\x1b[97m"
C_SILVER = "\x1b[37m"
C_DIM = "\x1b[90m"


def init_console() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="ignore")
    except Exception:
        pass
    cast_server.enable_windows_vt()


class ResonixCLI:
    def __init__(self) -> None:
        self.ctrl = core.ResonixController(preferred_port=8765)

    def print_menu(self) -> None:
        print()
        print(f"  {C_BRONZE}RESONIX{C_RST} {C_DIM}v{core.APP_VERSION} · classified audio suite · interactive CLI{C_RST}")
        print()
        print(f"  {C_BRONZE}TRANSMITTER (Laptop -> HP){C_RST}")
        print(f"  {C_GREEN}[1]{C_RST} {C_WHITE}Hub Laptop -> HP  {C_DIM}Web QR/USB · VBAN UDP (6980) · SonoBus P2P · QR Download App{C_RST}")
        print()
        print(f"  {C_BRONZE}RECEIVER (HP -> Laptop){C_RST}")
        print(f"  {C_SILVER}[2]{C_RST} {C_WHITE}Bluetooth         {C_DIM}HP ke laptop (native){C_RST}")
        print(f"  {C_SILVER}[3]{C_RST} {C_WHITE}Hotspot / Wi-Fi   {C_DIM}HP ke laptop (speaker HP tetap nyala; '3 mute' utk senyap){C_RST}")
        print(f"  {C_SILVER}[4]{C_RST} {C_WHITE}Pair nirkabel     {C_DIM}kode 6 digit tanpa kabel{C_RST}")
        print()
        print(f"  {C_BRONZE}MULTI-OUTPUT & UTILITAS{C_RST}")
        print(f"  {C_SILVER}[5]{C_RST} {C_WHITE}Voicemeeter       {C_DIM}Multi-output TWS + kabel (Potato A1-A5){C_RST}")
        print(f"  {C_SILVER}[6]{C_RST} {C_WHITE}Rapikan sound     {C_DIM}sisakan 1 jalur utama VAIO (out6/in6){C_RST}")
        print(f"  {C_SILVER}[7]{C_RST} {C_WHITE}Pulihkan sound    {C_DIM}aktifkan lagi semua jalur VAIO{C_RST}")
        print()
        print(f"  {C_BRONZE}SETUP{C_RST}")
        print(f"  {C_SILVER}[8]{C_RST} {C_WHITE}Setup & komponen  {C_DIM}cek & pasang seluruh kebutuhan{C_RST}")
        print(f"  {C_DIM}    status · qr · qr-apps · vban <IP> [24|16] · stop [web|vban|rx|all] · menu · 0 keluar{C_RST}")
        print()

    def _print_qr_block(self, st: Dict[str, object]) -> None:
        url = str(st["url"])
        ips: List[Tuple[str, str]] = st["ips"]  # type: ignore[assignment]
        port = int(st["port"])  # type: ignore[arg-type]
        usb_ok, _usb_msg, usb_data = self.ctrl.setup_usb_reverse(port)
        qr = cast_server.encode_qr(url)
        print()
        print(f"  {C_GREEN}RESONIX CAST{C_RST} {C_DIM}v{core.APP_VERSION}{C_RST}")
        print()
        print(cast_server.render_qr_terminal(qr))
        print()
        label0 = ips[0][1] if ips else "LAN"
        print(f"  {C_WHITE}{url}{C_RST}  {C_DIM}({label0}){C_RST}")
        if usb_ok:
            print(f"  {C_GREEN}USB Kabel  {C_RST}{usb_data['url']}  {C_DIM}(ADB Reverse · {usb_data['serial']}){C_RST}")
        for alt_ip, alt_label in ips[1:]:
            print(f"  {C_DIM}alt  http://{alt_ip}:{port}  ({alt_label}){C_RST}")
        rate_khz = float(st["sampleRate"]) / 1000.0  # type: ignore[arg-type]
        print(f"  {C_DIM}Sumber     {C_RST}{st['device']} · {rate_khz:.1f} kHz")
        engines = ["PCM (3D)"]
        if st.get("ffmpeg"):
            engines.append("Stream (FLAC/ALAC)")
        if st.get("webrtc"):
            engines.append("WebRTC (Opus UDP)")
        print(f"  {C_DIM}Mesin      {C_RST}{' · '.join(engines)}")
        print(f"  {C_DIM}Pendengar  {C_RST}{st['listeners']} · {st.get('mode', 'stereo')} · 'qr' / 'status' / 'stop web'")
        print()

    def _print_store_qrs(self, app_filter: str = "all") -> None:
        keys = ["vban", "sonobus"] if app_filter == "all" else [app_filter]
        for key in keys:
            meta = core.STORE_APPS.get(key)
            if not meta:
                continue
            print()
            print(f"  {C_BRONZE}DOWNLOAD {meta['name'].upper()}{C_RST}")
            for plat, url in [
                (f"Android - {meta['android_label']}", meta["android_url"]),
                (f"iOS     - {meta['ios_label']}", meta["ios_url"]),
            ]:
                print(f"\n  {C_WHITE}{plat}{C_RST}")
                print(cast_server.render_qr_terminal(cast_server.encode_qr(url)))
                print(f"  {C_DIM}{url}{C_RST}")
        print()

    def cmd_transmitter_hub(self) -> None:
        print()
        print(f"  {C_BRONZE}TRANSMITTER (Laptop -> HP){C_RST}")
        print(f"  {C_GREEN}[web]{C_RST}     Web Player QR / USB (PCM · Stream · WebRTC)")
        print(f"  {C_GREEN}[vban]{C_RST}    VBAN UDP 6980 (PCM 24/16-bit tanpa kompresi)")
        print(f"  {C_GREEN}[sonobus]{C_RST} SonoBus P2P Lossless UDP")
        print(f"  {C_SILVER}[qr-apps]{C_RST} Tampilkan QR Download Android & iOS (VBAN + SonoBus)")
        print()
        try:
            choice = input(f"  {C_BRONZE}tx{C_RST} {C_DIM}>{C_RST} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice in ("", "web", "1"):
            self.cmd_web_cast()
        elif choice in ("vban", "2"):
            self.cmd_vban("")
        elif choice in ("sonobus", "3"):
            self.cmd_sonobus()
        elif choice in ("qr-apps", "qr", "4"):
            self._print_store_qrs("all")
        else:
            print(f"  {C_DIM}Pilihan tidak dikenal.{C_RST}")

    def cmd_web_cast(self, reprint_only: bool = False) -> None:
        if reprint_only and not self.ctrl.cast_svc.is_running():
            print(f"  {C_DIM}Server Web belum aktif. Ketik '1' -> 'web' untuk menyalakan.{C_RST}")
            return
        ok, msg, st = self.ctrl.start_web_cast()
        if not ok:
            print(f"  {C_RED}Gagal menyalakan Web Cast:{C_RST} {msg}")
            return
        self._print_qr_block(st)
        if self.ctrl.wifi_receiver_status().get("running"):
            print(f"  {C_YELLOW}  Catatan:{C_RST} Receiver HP & Transmitter Web aktif bersamaan dapat memicu gema.")
            print()

    def cmd_vban(self, args_str: str = "") -> None:
        parts = args_str.strip().split()
        target_ip = parts[0] if parts else ""
        bits = 16 if (len(parts) > 1 and parts[1] == "16") else 24
        if not target_ip:
            default_ip = core.load_last_ip()
            prompt = f"  IP HP tujuan VBAN [{default_ip}] > " if default_ip else "  IP HP tujuan VBAN > "
            try:
                target_ip = input(prompt).strip() or default_ip
            except (EOFError, KeyboardInterrupt):
                print()
                return
        if not target_ip:
            print(f"  {C_DIM}Dibatalkan.{C_RST}")
            return
        ok, msg, _ = self.ctrl.start_vban(target_ip, bits=bits)
        color = C_GREEN if ok else C_RED
        print(f"  {color}[VBAN]{C_RST} {msg}")
        if ok:
            print(f"  {C_DIM}    Ketik 'qr-apps' untuk menampilkan QR download VBAN Receptor Android/iOS.{C_RST}")

    def cmd_sonobus(self) -> None:
        ok, msg, _ = self.ctrl.launch_sonobus()
        color = C_GREEN if ok else C_YELLOW
        print(f"  {color}[SonoBus]{C_RST} {msg}")
        if not ok:
            print(f"  {C_DIM}    Ketik '8' untuk memasang lewat Setup, atau 'qr-apps' untuk QR download HP.{C_RST}")

    def cmd_setup(self) -> None:
        items = core.check_prerequisites()
        print()
        print(f"  {C_BRONZE}SETUP & KOMPONEN{C_RST}")
        missing_ids: List[str] = []
        for it in items:
            mark = f"{C_GREEN}OK{C_RST}" if it["installed"] else f"{C_YELLOW}--{C_RST}"
            req = "Wajib" if it["required"] else "Opsional"
            uac = " · UAC" if it["needs_uac"] else ""
            print(f"  [{mark}] {C_WHITE}{it['name']:<24}{C_RST} {C_DIM}{req}{uac} · {it['path_or_note']}{C_RST}")
            if not it["installed"] and it["id"] != "bt_receiver":
                missing_ids.append(str(it["id"]))
        print()
        if not missing_ids:
            print(f"  {C_GREEN}Semua komponen utama & pendukung sudah terpasang.{C_RST}")
            return
        try:
            ans = input("  Pasang semua komponen yang belum ada? (y/N) > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if ans == "y":
            for cid in missing_ids:
                _ok, msg = core.install_prerequisite(cid, log_cb=lambda s: print(f"  {C_DIM}  {s}{C_RST}"))
                print(f"  {msg}")

    def cmd_status(self) -> None:
        wst = self.ctrl.web_cast_status()
        vb = self.ctrl.vban_status()
        wf = self.ctrl.wifi_receiver_status()
        vm = self.ctrl.voicemeeter_status()
        print()
        if wst["running"]:
            print(f"  {C_GREEN}[TX Web] AKTIF{C_RST}  {wst['url']} · pendengar {wst['listeners']} · {wst['device']}")
        else:
            print(f"  {C_DIM}[TX Web] Mati{C_RST}")
        if vb.get("active"):
            print(f"  {C_GREEN}[TX VBAN] AKTIF{C_RST} {vb['target']}:{vb['port']} ({vb['stream']}, {vb['bits']}-bit)")
        else:
            print(f"  {C_DIM}[TX VBAN] Mati{C_RST}")
        if wf.get("running"):
            print(f"  {C_GREEN}[RX Wi-Fi] AKTIF{C_RST} {wf.get('serial')} · {wf.get('band')} · {wf.get('buf')} · {wf.get('spk')}")
        else:
            print(f"  {C_DIM}[RX Wi-Fi] Mati{C_RST}")
        print(f"  {C_GREEN}[Multi] AKTIF{C_RST}   Voicemeeter Potato berjalan" if vm["running"] else f"  {C_DIM}[Multi] Mati{C_RST}")
        print()

    def cmd_stop(self, target: str) -> None:
        t = target.strip().lower()
        if t in ("", "all"):
            self.ctrl.stop_all()
            print(f"  {C_YELLOW}Semua proses audio aktif dihentikan.{C_RST}")
        elif t in ("web", "4"):
            _, msg, _ = self.ctrl.stop_web_cast()
            print(f"  {C_YELLOW}{msg}{C_RST}")
        elif t in ("vban", "8"):
            _, msg, _ = self.ctrl.stop_vban()
            print(f"  {C_YELLOW}{msg}{C_RST}")
        elif t in ("rx", "wifi", "2", "3"):
            _, msg, _ = self.ctrl.stop_wifi_receiver()
            print(f"  {C_YELLOW}{msg}{C_RST}")
        else:
            print(f"  {C_DIM}Pakai: stop [web|vban|rx|all]{C_RST}")

    def run(self) -> int:
        self.print_menu()
        try:
            while True:
                try:
                    raw = input(f"  {C_BRONZE}resonix{C_RST} {C_DIM}>{C_RST} ")
                except EOFError:
                    print()
                    break
                cmd = raw.strip().lower()
                if not cmd:
                    continue
                if cmd in ("0", "exit", "quit", "q"):
                    break
                elif cmd in ("menu", "help", "?"):
                    self.print_menu()
                elif cmd in ("1", "tx"):
                    self.cmd_transmitter_hub()
                elif cmd == "qr":
                    self.cmd_web_cast(reprint_only=True)
                elif cmd == "qr-apps":
                    self._print_store_qrs("all")
                elif cmd.startswith("vban "):
                    self.cmd_vban(cmd[5:])
                elif cmd == "sonobus":
                    self.cmd_sonobus()
                elif cmd == "2":
                    _, msg, _ = self.ctrl.launch_bt_receiver()
                    print(f"  {C_SILVER}[2]{C_RST} {msg}")
                elif cmd in ("3", "3 dup"):
                    ok, msg, _ = self.ctrl.start_wifi_receiver(mute_phone=False)
                    print(f"  {(C_GREEN if ok else C_YELLOW)}[3]{C_RST} {msg}")
                elif cmd == "3 mute":
                    ok, msg, _ = self.ctrl.start_wifi_receiver(mute_phone=True)
                    print(f"  {(C_GREEN if ok else C_YELLOW)}[3]{C_RST} {msg}")
                elif cmd == "4":
                    try:
                        pa = input("  IP:Port pairing > ").strip()
                        pc = input("  Kode 6 digit    > ").strip()
                    except (EOFError, KeyboardInterrupt):
                        print()
                        continue
                    ok, msg, _ = self.ctrl.pair_wireless_adb(pa, pc)
                    print(f"  {(C_GREEN if ok else C_YELLOW)}[4]{C_RST} {msg}")
                elif cmd == "5":
                    ok, msg, _ = self.ctrl.launch_voicemeeter()
                    print(f"  {(C_GREEN if ok else C_YELLOW)}[5]{C_RST} {msg}")
                elif cmd == "6":
                    ok, msg, data = self.ctrl.run_sound_cleanup(restore=False)
                    if data.get("output"):
                        print(data["output"])
                    print(f"  {(C_GREEN if ok else C_RED)}[6]{C_RST} {msg}")
                elif cmd == "7":
                    ok, msg, data = self.ctrl.run_sound_cleanup(restore=True)
                    if data.get("output"):
                        print(data["output"])
                    print(f"  {(C_GREEN if ok else C_RED)}[7]{C_RST} {msg}")
                elif cmd in ("8", "setup"):
                    self.cmd_setup()
                elif cmd == "status":
                    self.cmd_status()
                elif cmd == "stop" or cmd.startswith("stop "):
                    self.cmd_stop(cmd[4:])
                else:
                    print(f"  {C_DIM}Perintah tidak dikenal. Ketik 'menu' untuk daftar perintah.{C_RST}")
        except KeyboardInterrupt:
            print()
        finally:
            self.ctrl.shutdown()
        return 0


def main() -> int:
    init_console()
    return ResonixCLI().run()


if __name__ == "__main__":
    raise SystemExit(main())
