#!/usr/bin/env python3
"""Resonix v7.1 - Audacity-style Organic Walnut Desktop Studio Host."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import resonix_core as core  # noqa: E402

STUDIO_HTML_PATH = os.path.join(core.APP_ROOT, "web", "studio.html")
LOGO_PNG = os.path.join(core.ASSETS_DIR, "resonix_logo_512.png")
ICON_PNG = os.path.join(core.ASSETS_DIR, "resonix_256.png")


def _focus_existing_window() -> None:
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found = []

        def cb(hwnd, _lp):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if "Resonix" in buf.value:
                        found.append(hwnd)
                        return False
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        if found:
            h = found[0]
            if user32.IsIconic(h):
                user32.ShowWindow(h, 9)  # SW_RESTORE
            user32.SetForegroundWindow(h)
    except Exception:
        pass


def find_app_browser() -> Optional[str]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
        shutil.which("chrome.exe") or "",
        os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
        shutil.which("msedge.exe") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


class StudioServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Tuple[str, int], handler_cls, ctrl: core.ResonixController) -> None:
        super().__init__(server_address, handler_cls)
        self.ctrl = ctrl
        self.lock = threading.Lock()
        self.usb_url = ""
        self.last_web_qr_url = ""
        self.last_web_qr_svg = ""
        self.store_apps_payload: Dict[str, Dict[str, str]] = {}
        for key, meta in core.STORE_APPS.items():
            item = dict(meta)
            item["android_svg"] = core.render_qr_svg(meta["android_url"], quiet=2)
            item["ios_svg"] = core.render_qr_svg(meta["ios_url"], quiet=2)
            self.store_apps_payload[key] = item
        self.client_seen = False
        self.last_heartbeat = time.monotonic()
        self.close_requested_at: Optional[float] = None
        self.shutdown_event = threading.Event()

    def touch_heartbeat(self) -> None:
        with self.lock:
            self.client_seen = True
            self.last_heartbeat = time.monotonic()
            self.close_requested_at = None

    def mark_close(self) -> None:
        with self.lock:
            self.close_requested_at = time.monotonic()

    def build_state(self) -> Dict[str, object]:
        wst = self.ctrl.web_cast_status()
        w_url = str(wst.get("url", ""))
        if wst.get("running") and w_url:
            if w_url != self.last_web_qr_url:
                self.last_web_qr_url = w_url
                self.last_web_qr_svg = core.render_qr_svg(w_url, quiet=2)
            wst["qrSvg"] = self.last_web_qr_svg
        else:
            wst["qrSvg"] = ""
            if not wst.get("running"):
                self.usb_url = ""
        prereqs = core.check_prerequisites()
        return {
            "version": core.APP_VERSION,
            "web": wst,
            "usbUrl": self.usb_url,
            "vban": self.ctrl.vban_status(),
            "wifiRx": self.ctrl.wifi_receiver_status(),
            "voicemeeter": self.ctrl.voicemeeter_status(),
            "sonobus": {"installed": self.ctrl.sonobus_installed()},
            "btReceiver": {"installed": core.is_bt_receiver_installed()},
            "prereqs": prereqs,
            "storeApps": self.store_apps_payload,
            "lastIp": core.load_last_ip(),
        }


class StudioHandler(BaseHTTPRequestHandler):
    server: StudioServer  # type: ignore[assignment]

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send_bytes(self, code: int, ctype: str, data: bytes, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

    def _send_json(self, code: int, payload: Dict[str, object]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(code, "application/json; charset=utf-8", raw)

    def _read_json(self) -> Dict[str, object]:
        try:
            length = min(int(self.headers.get("Content-Length", "0") or 0), 65536)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/studio.html"):
            self.server.touch_heartbeat()
            try:
                data = open(STUDIO_HTML_PATH, "rb").read()
            except OSError:
                data = b"<h1>studio.html tidak ditemukan</h1>"
            self._send_bytes(200, "text/html; charset=utf-8", data)
            return
        if path == "/logo.png" and os.path.isfile(LOGO_PNG):
            self._send_bytes(200, "image/png", open(LOGO_PNG, "rb").read(), "public, max-age=3600")
            return
        if path in ("/icon.png", "/favicon.ico") and os.path.isfile(ICON_PNG):
            self._send_bytes(200, "image/png", open(ICON_PNG, "rb").read(), "public, max-age=3600")
            return
        if path == "/api/state":
            self._send_json(200, self.server.build_state())
            return
        if path == "/api/meter":
            self._send_json(200, self.server.ctrl.audio_meter())
            return
        self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json()
        ctrl = self.server.ctrl

        if path == "/api/heartbeat":
            self.server.touch_heartbeat()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/close":
            self.server.mark_close()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/open_url":
            url = str(body.get("url", "")).strip()
            if url.startswith(("http://", "https://", "ms-windows-store://")):
                try:
                    webbrowser.open(url)
                    self._send_json(200, {"ok": True})
                    return
                except Exception as exc:
                    self._send_json(500, {"ok": False, "message": str(exc)})
                    return
            self._send_json(400, {"ok": False, "message": "URL tidak valid."})
            return

        if path == "/api/stop_all":
            ctrl.stop_all()
            self.server.usb_url = ""
            self._send_json(200, {"ok": True, "message": "Semua siaran & receiver dihentikan."})
            return

        if path == "/api/tx/web/start":
            ok, msg, data = ctrl.start_web_cast()
            self._send_json(200 if ok else 500, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/tx/web/stop":
            ok, msg, data = ctrl.stop_web_cast()
            self.server.usb_url = ""
            self._send_json(200, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/tx/usb":
            if not ctrl.cast_svc.is_running():
                ok_s, msg_s, _ = ctrl.start_web_cast()
                if not ok_s:
                    self._send_json(500, {"ok": False, "message": msg_s})
                    return
            ok, msg, data = ctrl.setup_usb_reverse()
            if ok:
                self.server.usb_url = str(data.get("url", ""))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/tx/vban/start":
            ok, msg, data = ctrl.start_vban(
                str(body.get("target", "")),
                bits=int(body.get("bits", 24) or 24),
                port=int(body.get("port", 6980) or 6980),
                stream_name=str(body.get("stream", "Resonix") or "Resonix"),
            )
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/tx/vban/stop":
            ok, msg, data = ctrl.stop_vban()
            self._send_json(200, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/tx/sonobus":
            ok, msg, data = ctrl.launch_sonobus()
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/rx/bt":
            ok, msg, data = ctrl.launch_bt_receiver()
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/rx/wifi/start":
            ok, msg, data = ctrl.start_wifi_receiver(mute_phone=bool(body.get("mute", False)))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/rx/wifi/stop":
            ok, msg, data = ctrl.stop_wifi_receiver()
            self._send_json(200, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/rx/pair":
            ok, msg, data = ctrl.pair_wireless_adb(
                str(body.get("pairAddr", "")),
                str(body.get("pairCode", "")),
                connect_addr=str(body.get("connectAddr", "")),
                mute_phone=bool(body.get("mute", False)),
            )
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/multi/voicemeeter":
            ok, msg, data = ctrl.launch_voicemeeter()
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "data": data})
            return

        if path == "/api/multi/cleanup":
            ok, msg, data = ctrl.run_sound_cleanup(restore=bool(body.get("restore", False)))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "output": data.get("output", "")})
            return

        if path == "/api/setup/install":
            comp_id = str(body.get("id", "")).strip()
            ok, msg = core.install_prerequisite(comp_id)
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/setup/ack":
            core.mark_setup_acknowledged()
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"ok": False, "message": "Endpoint tidak ditemukan."})


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Resonix Studio Desktop App")
    parser.add_argument("--port", type=int, default=0, help="Port lokal UI studio (0 = otomatis)")
    parser.add_argument("--no-browser", action="store_true", help="Jalankan backend studio tanpa membuka jendela")
    args = parser.parse_args(argv)

    mutex_handle = None
    if os.name == "nt" and not args.no_browser:
        kernel32 = ctypes.windll.kernel32
        mutex_handle = kernel32.CreateMutexW(None, True, "Local\\ResonixDesktopStudio_v71")
        if mutex_handle and kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            _focus_existing_window()
            kernel32.CloseHandle(mutex_handle)
            return 0

    ctrl = core.ResonixController(preferred_port=8765)
    server = StudioServer(("127.0.0.1", args.port), StudioHandler, ctrl)
    port = server.server_address[1]
    ui_url = f"http://127.0.0.1:{port}/"

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()

    if args.no_browser:
        print(f"STUDIO_LISTENING {ui_url}", flush=True)

    browser_proc: Optional[subprocess.Popen] = None
    if not args.no_browser:
        browser = find_app_browser()
        if browser:
            profile_dir = os.path.join(core.STATE_DIR, "studio_profile")
            os.makedirs(profile_dir, exist_ok=True)
            browser_proc = subprocess.Popen(
                [
                    browser,
                    f"--app={ui_url}",
                    "--window-size=1220,780",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            webbrowser.open(ui_url)

    try:
        while not server.shutdown_event.is_set():
            time.sleep(0.35)
            now = time.monotonic()
            with server.lock:
                close_at = server.close_requested_at
                seen = server.client_seen
                last_hb = server.last_heartbeat
            if close_at is not None and (now - close_at) >= 1.5:
                break
            if not args.no_browser:
                if browser_proc is not None and browser_proc.poll() is not None and seen:
                    break
                if seen and (now - last_hb) >= 10.0:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        ctrl.shutdown()
        if mutex_handle and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
