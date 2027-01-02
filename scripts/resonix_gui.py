#!/usr/bin/env python3
"""Resonix v6.0 - Native Windows Desktop GUI (Walnut / Brushed Silver / Bronze)."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from typing import Callable, Dict, List, Optional

# High-DPI awareness BEFORE importing/creating Tk root
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import tkinter as tk
from tkinter import font as tkfont
from PIL import Image, ImageDraw, ImageTk

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import cast_server  # noqa: E402
import resonix_core as core  # noqa: E402

# Classic Walnut / Brushed Silver / Warm Bronze palette (zero neon AI slop)
BG = "#130e0b"
SIDEBAR_BG = "#1a130f"
CARD_BG = "#221914"
CARD_INNER = "#1b1410"
BORDER = "#3a2d24"
BORDER_HI = "#5c4534"
INPUT_BG = "#16100c"
HOVER_BG = "#2d2119"
BRONZE = "#c79256"
BRONZE_HI = "#d9a66b"
BRONZE_DK = "#150f0b"
TEXT = "#eceef1"
SILVER = "#cfd3d9"
MUTED = "#a3988c"
LIVE = "#6fa87a"
WARN = "#d4a259"
DANGER = "#c9645a"
LOG_BG = "#120d0a"


def apply_dark_titlebar(root: tk.Tk) -> None:
    if os.name != "nt":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        val = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 20H1+), fallback 19
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
            if res == 0:
                break
    except Exception:
        pass


def make_qr_photo(url: str, size_px: int = 200, quiet: int = 2) -> ImageTk.PhotoImage:
    matrix = cast_server.encode_qr(url)
    n = len(matrix)
    total = n + quiet * 2
    img = Image.new("RGB", (total, total), (255, 255, 255))
    px = img.load()
    for r in range(n):
        row = matrix[r]
        for c in range(n):
            if row[c]:
                px[c + quiet, r + quiet] = (17, 13, 10)
    # Integer-nearest upscale keeps QR edges razor-sharp for phone cameras
    scale = max(2, size_px // total)
    up = img.resize((total * scale, total * scale), Image.NEAREST)
    if up.width != size_px:
        canvas = Image.new("RGB", (size_px, size_px), (255, 255, 255))
        ox = (size_px - up.width) // 2
        oy = (size_px - up.height) // 2
        canvas.paste(up, (ox, oy))
        up = canvas
    return ImageTk.PhotoImage(up)


def make_placeholder_qr_photo(size_px: int = 220) -> ImageTk.PhotoImage:
    img = Image.new("RGB", (size_px, size_px), (28, 21, 16))
    draw = ImageDraw.Draw(img)
    draw.rectangle([2, 2, size_px - 3, size_px - 3], outline=(76, 58, 44), width=2)
    # Subtle corner finder silhouettes
    for x0, y0 in [(22, 22), (size_px - 66, 22), (22, size_px - 66)]:
        draw.rectangle([x0, y0, x0 + 44, y0 + 44], outline=(120, 92, 65), width=3)
        draw.rectangle([x0 + 12, y0 + 12, x0 + 32, y0 + 32], fill=(92, 70, 50))
    return ImageTk.PhotoImage(img)


def capture_window_png(root: tk.Tk, out_path: str) -> Dict[str, object]:
    """Capture crisp native window screenshot using Win32 PrintWindow."""
    root.update_idletasks()
    root.update()
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(1, rect.right - rect.left)
    h = max(1, rect.bottom - rect.top)

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    ok = user32.PrintWindow(hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT
    if not ok:
        ok = user32.PrintWindow(hwnd, mem_dc, 0)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h  # top-down DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0  # BI_RGB

    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)

    gdi32.SelectObject(mem_dc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)

    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img.save(out_path, "PNG")
    return {"path": out_path, "w": w, "h": h, "printWindowOk": bool(ok)}


class WalnutButton(tk.Label):
    """Flat, crisp custom button with hover state and disabled styling."""

    def __init__(
        self,
        parent: tk.Widget,
        text: str,
        command: Optional[Callable[[], None]] = None,
        variant: str = "secondary",
        padx: int = 14,
        pady: int = 7,
        font_spec: tuple = ("Segoe UI Semibold", 9),
        anchor: str = "center",
        width: Optional[int] = None,
    ) -> None:
        self._cmd = command
        self._variant = variant
        self._enabled = True
        self._hover = False
        kw = {
            "text": text,
            "padx": padx,
            "pady": pady,
            "font": font_spec,
            "anchor": anchor,
            "cursor": "hand2",
            "bd": 0,
            "highlightthickness": 1,
        }
        if width is not None:
            kw["width"] = width
        super().__init__(parent, **kw)
        self._apply_colors()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)

    def _palette(self):
        if not self._enabled:
            return "#241b15", "#6d645b", "#30241c"
        if self._variant == "primary":
            return (BRONZE_HI if self._hover else BRONZE), BRONZE_DK, (BRONZE_HI if self._hover else BRONZE)
        if self._variant == "danger":
            return ("#d47369" if self._hover else "#44211e"), ("#160d0b" if self._hover else "#f2c8c3"), DANGER
        if self._variant == "live":
            return ("#7db988" if self._hover else "#213624"), ("#101911" if self._hover else "#b7e4bf"), LIVE
        if self._variant == "ghost":
            return (HOVER_BG if self._hover else CARD_BG), TEXT, (BORDER_HI if self._hover else BORDER)
        if self._variant == "seg_on":
            return "#33261d", BRONZE_HI, BRONZE
        if self._variant == "seg_off":
            return (HOVER_BG if self._hover else CARD_INNER), (TEXT if self._hover else MUTED), BORDER
        # secondary
        return (HOVER_BG if self._hover else "#2b2018"), TEXT, (BORDER_HI if self._hover else BORDER)

    def _apply_colors(self) -> None:
        bg, fg, bd = self._palette()
        self.configure(bg=bg, fg=fg, highlightbackground=bd, highlightcolor=bd, cursor="hand2" if self._enabled else "arrow")

    def set_variant(self, variant: str) -> None:
        self._variant = variant
        self._apply_colors()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._apply_colors()

    def set_command(self, cmd: Optional[Callable[[], None]]) -> None:
        self._cmd = cmd

    def _on_enter(self, _e=None) -> None:
        self._hover = True
        self._apply_colors()

    def _on_leave(self, _e=None) -> None:
        self._hover = False
        self._apply_colors()

    def _on_click(self, _e=None) -> None:
        if self._enabled and self._cmd:
            self._cmd()


class ResonixGUI:
    def __init__(self, root: tk.Tk, capture_dir: Optional[str] = None) -> None:
        self.root = root
        self.capture_dir = capture_dir
        self.ctrl = core.ResonixController(preferred_port=8765)
        self._img_refs: List[object] = []
        self._closing = False
        self._busy_install = False

        self.prereqs: List[Dict[str, object]] = core.check_prerequisites()
        self.gate_active = core.is_setup_gate_needed(self.prereqs)
        self.active_section = "setup" if self.gate_active else "transmitter"
        self.tx_sub = "web"  # "web" | "vban" | "sonobus"
        self.vban_bits = tk.IntVar(value=24)
        self.vban_ip_var = tk.StringVar(value=core.load_last_ip())
        self.wifi_keep_spk = tk.BooleanVar(value=True)
        self.pair_addr_var = tk.StringVar(value="")
        self.pair_code_var = tk.StringVar(value="")

        self._qr_cache: Dict[str, ImageTk.PhotoImage] = {}
        self._last_web_qr_url = ""
        self._nav_buttons: Dict[str, tk.Frame] = {}
        self._pages: Dict[str, tk.Frame] = {}
        self._tx_frames: Dict[str, tk.Frame] = {}
        self._tx_seg_btns: Dict[str, WalnutButton] = {}
        self._status_line_var = tk.StringVar(value="Siap")
        self._setup_logs: List[str] = []

        self._setup_window()
        self._build_shell()
        self._build_setup_page()
        self._build_transmitter_page()
        self._build_receiver_page()
        self._build_multi_page()

        self._render_setup_list()
        self._apply_nav_gating()
        self._show_section(self.active_section)
        self._refresh_status_ui()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if self.capture_dir:
            self.root.after(450, self._run_auto_capture)
        else:
            self.root.after(1500, self._periodic_poll)

    # ------------------------------------------------------------------
    # Window & Theme Shell
    # ------------------------------------------------------------------
    def _setup_window(self) -> None:
        self.root.title("Resonix")
        self.root.configure(bg=BG)
        win_w, win_h = 1100, 760
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - win_w) // 2)
        y = max(0, (sh - win_h) // 2 - 20)
        self.root.geometry(f"{win_w}x{win_h}+{x}+{y}")
        self.root.minsize(920, 620)

        ico_path = os.path.join(core.ASSETS_DIR, "resonix_nb_max.ico")
        png_path = os.path.join(core.ASSETS_DIR, "resonix_256.png")
        if os.path.isfile(ico_path):
            try:
                self.root.iconbitmap(ico_path)
            except Exception:
                pass
        if os.path.isfile(png_path):
            try:
                icon_img = ImageTk.PhotoImage(Image.open(png_path).resize((64, 64), Image.LANCZOS))
                self._img_refs.append(icon_img)
                self.root.wm_iconphoto(True, icon_img)
            except Exception:
                pass

        apply_dark_titlebar(self.root)

        self.f_brand = tkfont.Font(family="Segoe UI Bold", size=14)
        self.f_title = tkfont.Font(family="Segoe UI Bold", size=17)
        self.f_h2 = tkfont.Font(family="Segoe UI Semibold", size=11)
        self.f_body = tkfont.Font(family="Segoe UI", size=9)
        self.f_bold = tkfont.Font(family="Segoe UI Semibold", size=9)
        self.f_small = tkfont.Font(family="Segoe UI", size=8)
        self.f_mono = tkfont.Font(family="Consolas", size=9)

    def _build_shell(self) -> None:
        # Left Sidebar
        self.sidebar = tk.Frame(self.root, bg=SIDEBAR_BG, width=254)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        sep = tk.Frame(self.root, bg=BORDER, width=1)
        sep.pack(side="left", fill="y")

        # Brand Header
        brand_row = tk.Frame(self.sidebar, bg=SIDEBAR_BG, padx=18, pady=18)
        brand_row.pack(fill="x")

        logo_path = os.path.join(core.ASSETS_DIR, "resonix_256.png")
        if os.path.isfile(logo_path):
            try:
                limg = Image.open(logo_path).convert("RGBA").resize((42, 42), Image.LANCZOS)
                lph = ImageTk.PhotoImage(limg)
                self._img_refs.append(lph)
                tk.Label(brand_row, image=lph, bg=SIDEBAR_BG, bd=0).pack(side="left", padx=(0, 11))
            except Exception:
                pass

        bt_col = tk.Frame(brand_row, bg=SIDEBAR_BG)
        bt_col.pack(side="left", fill="x")
        title_line = tk.Frame(bt_col, bg=SIDEBAR_BG)
        title_line.pack(anchor="w")
        tk.Label(title_line, text="RESONIX", font=self.f_brand, fg=TEXT, bg=SIDEBAR_BG).pack(side="left")
        tk.Label(
            title_line, text=f"v{core.APP_VERSION}", font=self.f_small,
            fg=BRONZE_HI, bg="#2c2017", padx=6, pady=1,
        ).pack(side="left", padx=(8, 0))
        tk.Label(bt_col, text="Audio Suite Desktop", font=self.f_small, fg=MUTED, bg=SIDEBAR_BG).pack(anchor="w", pady=(1, 0))

        tk.Frame(self.sidebar, bg=BORDER, height=1).pack(fill="x", padx=16, pady=(0, 12))

        # Section Nav Header
        tk.Label(self.sidebar, text="KATEGORI AUDIO", font=("Segoe UI Semibold", 8), fg="#81776c", bg=SIDEBAR_BG).pack(anchor="w", padx=20, pady=(0, 6))

        nav_defs = [
            ("transmitter", "Transmitter", "Laptop → HP (Web · VBAN · SonoBus)"),
            ("receiver", "Receiver", "HP → Laptop (BT · Wi-Fi · Pair)"),
            ("multi", "Multi-Output", "Voicemeeter & Sound VAIO"),
            ("setup", "Setup & Komponen", "Cek & Pasang Kebutuhan"),
        ]
        for key, label, sub in nav_defs:
            if key == "setup":
                tk.Frame(self.sidebar, bg=BORDER, height=1).pack(fill="x", padx=16, pady=10)
                tk.Label(self.sidebar, text="SISTEM", font=("Segoe UI Semibold", 8), fg="#81776c", bg=SIDEBAR_BG).pack(anchor="w", padx=20, pady=(0, 6))
            self._add_nav_item(key, label, sub)

        # Bottom Live Summary + Stop All
        bot = tk.Frame(self.sidebar, bg=SIDEBAR_BG, padx=16, pady=14)
        bot.pack(side="bottom", fill="x")
        tk.Frame(self.sidebar, bg=BORDER, height=1).pack(side="bottom", fill="x", padx=16)

        sum_card = tk.Frame(bot, bg=CARD_INNER, highlightthickness=1, highlightbackground=BORDER, padx=10, pady=8)
        sum_card.pack(fill="x", pady=(0, 10))
        self.sb_web_lbl = tk.Label(sum_card, text="● Web Cast: Mati", font=self.f_small, fg=MUTED, bg=CARD_INNER, anchor="w")
        self.sb_web_lbl.pack(fill="x")
        self.sb_vban_lbl = tk.Label(sum_card, text="● VBAN UDP: Mati", font=self.f_small, fg=MUTED, bg=CARD_INNER, anchor="w", pady=1)
        self.sb_vban_lbl.pack(fill="x")
        self.sb_wifi_lbl = tk.Label(sum_card, text="● Receiver HP: Mati", font=self.f_small, fg=MUTED, bg=CARD_INNER, anchor="w")
        self.sb_wifi_lbl.pack(fill="x")

        self.btn_stop_all = WalnutButton(
            bot, text="Hentikan Semua", command=self._on_stop_all, variant="danger", pady=7
        )
        self.btn_stop_all.pack(fill="x")

        # Right Scrollable Main Area
        right_wrap = tk.Frame(self.root, bg=BG)
        right_wrap.pack(side="left", fill="both", expand=True)

        # Bottom Status Bar MUST be packed side="bottom" BEFORE canvas expand=True
        sb_bar = tk.Frame(right_wrap, bg=SIDEBAR_BG, height=28)
        sb_bar.pack(side="bottom", fill="x")
        sb_bar.pack_propagate(False)
        tk.Frame(right_wrap, bg=BORDER, height=1).pack(side="bottom", fill="x")
        tk.Label(sb_bar, textvariable=self._status_line_var, font=self.f_small, fg=SILVER, bg=SIDEBAR_BG, padx=18).pack(side="left", fill="y")
        tk.Label(sb_bar, text="Rust + C++20 · Zero Auto-Startup · Walnut Edition", font=self.f_small, fg="#776d62", bg=SIDEBAR_BG, padx=18).pack(side="right", fill="y")

        self.canvas = tk.Canvas(right_wrap, bg=BG, highlightthickness=0, bd=0)
        self.vbar = tk.Scrollbar(right_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_yscroll)
        self.canvas.pack(side="left", fill="both", expand=True)

        self.content = tk.Frame(self.canvas, bg=BG)
        self._canvas_win = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", lambda _e: self._update_scrollbar())
        self.canvas.bind("<Configure>", self._on_canvas_cfg)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)

    def _add_nav_item(self, key: str, label: str, sub: str) -> None:
        wrap = tk.Frame(self.sidebar, bg=SIDEBAR_BG, cursor="hand2")
        wrap.pack(fill="x", padx=12, pady=2)
        bar = tk.Frame(wrap, bg=SIDEBAR_BG, width=3)
        bar.pack(side="left", fill="y")
        inner = tk.Frame(wrap, bg=SIDEBAR_BG, padx=12, pady=8)
        inner.pack(side="left", fill="x", expand=True)
        lbl = tk.Label(inner, text=label, font=self.f_bold, fg=TEXT, bg=SIDEBAR_BG, anchor="w")
        lbl.pack(fill="x")
        sub_lbl = tk.Label(inner, text=sub, font=("Segoe UI", 8), fg=MUTED, bg=SIDEBAR_BG, anchor="w")
        sub_lbl.pack(fill="x", pady=(1, 0))

        wrap._bar = bar  # type: ignore[attr-defined]
        wrap._inner = inner  # type: ignore[attr-defined]
        wrap._lbl = lbl  # type: ignore[attr-defined]
        wrap._sub = sub_lbl  # type: ignore[attr-defined]
        wrap._enabled = True  # type: ignore[attr-defined]

        def on_click(_e=None, k=key):
            if wrap._enabled:  # type: ignore[attr-defined]
                self._show_section(k)

        def on_enter(_e=None, k=key):
            if wrap._enabled and self.active_section != k:  # type: ignore[attr-defined]
                for w in (wrap, inner, lbl, sub_lbl):
                    w.configure(bg=HOVER_BG)

        def on_leave(_e=None, k=key):
            if self.active_section != k:
                for w in (wrap, inner, lbl, sub_lbl):
                    w.configure(bg=SIDEBAR_BG)

        for w in (wrap, bar, inner, lbl, sub_lbl):
            w.bind("<Button-1>", on_click)
            w.bind("<Enter>", on_enter)
            w.bind("<Leave>", on_leave)
        self._nav_buttons[key] = wrap

    def _on_yscroll(self, first: str, last: str) -> None:
        self.vbar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.vbar.pack_forget()
        elif not self.vbar.winfo_ismapped():
            self.vbar.pack(side="right", fill="y", before=self.canvas)

    def _on_canvas_cfg(self, event) -> None:
        self.canvas.itemconfigure(self._canvas_win, width=event.width)
        self._update_scrollbar()

    def _update_scrollbar(self) -> None:
        bbox = self.canvas.bbox("all")
        if bbox:
            self.canvas.configure(scrollregion=bbox)
            if bbox[3] <= self.canvas.winfo_height() + 2:
                self.vbar.pack_forget()
            elif not self.vbar.winfo_ismapped():
                self.vbar.pack(side="right", fill="y", before=self.canvas)

    def _on_mousewheel(self, event) -> None:
        bbox = self.canvas.bbox("all")
        if bbox and bbox[3] > self.canvas.winfo_height() + 2:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _set_status(self, msg: str) -> None:
        self.root.after(0, lambda: self._status_line_var.set(msg))

    def _copy_text(self, text: str, label: str = "Teks") -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._set_status(f"{label} disalin ke clipboard.")
        except Exception:
            pass

    def _card(self, parent: tk.Widget, padx: int = 18, pady: int = 15, bg: str = CARD_BG) -> tk.Frame:
        return tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=BORDER, padx=padx, pady=pady)

    def _page_header(self, parent: tk.Widget, title: str, subtitle: str) -> tk.Frame:
        hdr = tk.Frame(parent, bg=BG)
        hdr.pack(fill="x", padx=28, pady=(22, 14))
        left = tk.Frame(hdr, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=title, font=self.f_title, fg=TEXT, bg=BG, anchor="w").pack(fill="x")
        tk.Label(left, text=subtitle, font=self.f_body, fg=MUTED, bg=BG, anchor="w").pack(fill="x", pady=(2, 0))
        return hdr

    def _pill(self, parent: tk.Widget, text: str, fg: str = MUTED, bg: str = "#2d221b") -> tk.Label:
        return tk.Label(parent, text=text, font=("Segoe UI Semibold", 8), fg=fg, bg=bg, padx=8, pady=2)

    def _apply_nav_gating(self) -> None:
        missing_req = any(bool(it["required"]) and not bool(it["installed"]) for it in self.prereqs)
        for key, wrap in self._nav_buttons.items():
            enabled = True if key == "setup" else (not missing_req)
            wrap._enabled = enabled  # type: ignore[attr-defined]
            wrap.configure(cursor="hand2" if enabled else "arrow")
            wrap._lbl.configure(fg=(TEXT if enabled else "#6d6359"))  # type: ignore[attr-defined]
            wrap._sub.configure(fg=(MUTED if enabled else "#524a42"))  # type: ignore[attr-defined]
        self._style_nav_active()

    def _style_nav_active(self) -> None:
        for key, wrap in self._nav_buttons.items():
            is_act = (key == self.active_section)
            bg = "#281e17" if is_act else SIDEBAR_BG
            wrap.configure(bg=bg)
            wrap._bar.configure(bg=(BRONZE if is_act else bg))  # type: ignore[attr-defined]
            wrap._inner.configure(bg=bg)  # type: ignore[attr-defined]
            if wrap._enabled:  # type: ignore[attr-defined]
                wrap._lbl.configure(bg=bg, fg=(BRONZE_HI if is_act else TEXT))  # type: ignore[attr-defined]
                wrap._sub.configure(bg=bg, fg=(SILVER if is_act else MUTED))  # type: ignore[attr-defined]
            else:
                wrap._lbl.configure(bg=bg, fg="#6d6359")  # type: ignore[attr-defined]
                wrap._sub.configure(bg=bg, fg="#524a42")  # type: ignore[attr-defined]

    def _show_section(self, key: str) -> None:
        self.active_section = key
        for k, fr in self._pages.items():
            if k == key:
                fr.pack(fill="both", expand=True)
            else:
                fr.pack_forget()
        self._style_nav_active()
        self.canvas.yview_moveto(0)
        if key == "setup":
            self._render_setup_list()
        elif key == "transmitter":
            self._show_tx_sub(self.tx_sub)
        elif key == "multi":
            self._refresh_vm_status()

    # ------------------------------------------------------------------
    # Page 4: Setup & Komponen (First-Run Gate)
    # ------------------------------------------------------------------
    def _build_setup_page(self) -> None:
        page = tk.Frame(self.content, bg=BG)
        self._pages["setup"] = page

        hdr = self._page_header(
            page,
            "Setup & Komponen",
            "Periksa dan pasang seluruh kebutuhan sebelum menggunakan Resonix.",
        )
        btn_row = tk.Frame(hdr, bg=BG)
        btn_row.pack(side="right", anchor="s")
        WalnutButton(btn_row, text="Cek Ulang", command=self._refresh_prereqs_async, variant="secondary", padx=12, pady=6).pack(side="left", padx=(0, 8))
        self.btn_install_all = WalnutButton(btn_row, text="Pasang Semua yang Belum Ada", command=self._install_all_missing, variant="primary", padx=14, pady=6)
        self.btn_install_all.pack(side="left")

        # First-run wizard gate banner
        self.setup_banner = self._card(page, padx=16, pady=12, bg="#281d14")
        self.setup_banner.configure(highlightbackground=BRONZE)
        self.setup_banner.pack(fill="x", padx=28, pady=(0, 12))
        sb_left = tk.Frame(self.setup_banner, bg="#281d14")
        sb_left.pack(side="left", fill="x", expand=True)
        self.setup_banner_title = tk.Label(
            sb_left,
            text="Langkah Awal: Pastikan seluruh komponen inti terpasang sebelum menggunakan Resonix",
            font=self.f_bold, fg=BRONZE_HI, bg="#281d14", anchor="w",
        )
        self.setup_banner_title.pack(fill="x")
        self.setup_banner_sub = tk.Label(
            sb_left,
            text="Komponen bertanda Wajib diperlukan untuk fitur utama. Voicemeeter & SonoBus memerlukan izin UAC Windows.",
            font=self.f_small, fg=SILVER, bg="#281d14", anchor="w",
        )
        self.setup_banner_sub.pack(fill="x", pady=(2, 0))
        self.btn_continue_app = WalnutButton(
            self.setup_banner,
            text="Lanjut ke Resonix →",
            command=self._acknowledge_and_continue,
            variant="primary",
            padx=16,
            pady=8,
        )
        self.btn_continue_app.pack(side="right", padx=(14, 0))

        # Checklist container
        self.setup_list_frame = tk.Frame(page, bg=BG)
        self.setup_list_frame.pack(fill="x", padx=28, pady=(0, 12))

        # Activity Log
        log_card = self._card(page, padx=14, pady=10, bg=CARD_INNER)
        log_card.pack(fill="x", padx=28, pady=(0, 24))
        tk.Label(log_card, text="Log Aktivitas Setup", font=self.f_bold, fg=SILVER, bg=CARD_INNER, anchor="w").pack(fill="x", pady=(0, 6))
        self.setup_log_txt = tk.Text(
            log_card, height=5, bg=LOG_BG, fg="#cfc7bc", font=self.f_mono,
            bd=0, highlightthickness=1, highlightbackground=BORDER, wrap="word", state="disabled",
            padx=8, pady=6,
        )
        self.setup_log_txt.pack(fill="x")
        self._append_setup_log("Pemeriksaan awal selesai. Gunakan tombol Pasang bila ada komponen yang belum terpasang.")

    def _append_setup_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}\n"
        self._setup_logs.append(line)

        def _do() -> None:
            if not hasattr(self, "setup_log_txt"):
                return
            self.setup_log_txt.configure(state="normal")
            self.setup_log_txt.insert("end", line)
            self.setup_log_txt.see("end")
            self.setup_log_txt.configure(state="disabled")

        self.root.after(0, _do)

    def _render_setup_list(self) -> None:
        for w in self.setup_list_frame.winfo_children():
            w.destroy()

        missing_req = [it for it in self.prereqs if bool(it["required"]) and not bool(it["installed"])]
        missing_any = [it for it in self.prereqs if not bool(it["installed"])]

        if missing_req:
            self.setup_banner_title.configure(
                text=f"Langkah Awal: {len(missing_req)} komponen inti belum terpasang",
                fg=WARN,
            )
            self.setup_banner_sub.configure(text="Pasang komponen bertanda Wajib terlebih dahulu untuk membuka semua fitur Resonix.")
            self.btn_continue_app.set_enabled(False)
        else:
            self.setup_banner_title.configure(
                text="Seluruh komponen inti sudah siap digunakan",
                fg=LIVE,
            )
            opt_txt = (
                f"{len(missing_any)} komponen opsional belum terpasang (bisa dipasang kapan saja)."
                if missing_any else "Semua komponen inti & opsional sudah terpasang."
            )
            self.setup_banner_sub.configure(text=opt_txt)
            self.btn_continue_app.set_enabled(True)

        self.btn_install_all.set_enabled(bool(missing_any) and not self._busy_install)

        for it in self.prereqs:
            row = self._card(self.setup_list_frame, padx=13, pady=7, bg=CARD_BG)
            row.pack(fill="x", pady=3)

            left = tk.Frame(row, bg=CARD_BG)
            left.pack(side="left", fill="x", expand=True)

            top_line = tk.Frame(left, bg=CARD_BG)
            top_line.pack(fill="x", anchor="w")
            tk.Label(top_line, text=str(it["name"]), font=self.f_bold, fg=TEXT, bg=CARD_BG).pack(side="left")

            is_req = bool(it["required"])
            self._pill(
                top_line,
                "Wajib" if is_req else "Opsional",
                fg=(BRONZE_HI if is_req else MUTED),
                bg=("#342519" if is_req else "#2a221c"),
            ).pack(side="left", padx=(8, 4))

            if bool(it["needs_uac"]):
                self._pill(top_line, "UAC", fg=WARN, bg="#352816").pack(side="left", padx=(2, 4))

            self._pill(top_line, str(it["category"]), fg=SILVER, bg="#2b241f").pack(side="left", padx=(2, 0))

            tk.Label(left, text=str(it["desc"]), font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w").pack(fill="x", pady=(3, 0))
            tk.Label(left, text=str(it["path_or_note"]), font=("Consolas", 8), fg="#81776c", bg=CARD_BG, anchor="w").pack(fill="x", pady=(1, 0))

            right = tk.Frame(row, bg=CARD_BG)
            right.pack(side="right", padx=(12, 0))
            installed = bool(it["installed"])
            self._pill(
                right,
                "Terpasang" if installed else "Belum Terpasang",
                fg=(LIVE if installed else WARN),
                bg=("#1d2e20" if installed else "#332717"),
            ).pack(side="left", padx=(0, 8))

            if not installed:
                cid = str(it["id"])
                lbl = "Pasang (UAC)" if bool(it["needs_uac"]) else ("Buka Store" if cid == "bt_receiver" else "Pasang")
                b = WalnutButton(
                    right, text=lbl,
                    command=lambda c=cid: self._install_single_async(c),
                    variant="secondary", padx=11, pady=5, font_spec=("Segoe UI Semibold", 8),
                )
                b.set_enabled(not self._busy_install)
                b.pack(side="left")

        self._apply_nav_gating()

    def _acknowledge_and_continue(self) -> None:
        core.mark_setup_acknowledged()
        self.gate_active = False
        self._show_section("transmitter")
        self._set_status("Resonix siap digunakan.")

    def _refresh_prereqs_async(self) -> None:
        def _work() -> None:
            self._set_status("Memeriksa komponen...")
            self.prereqs = core.check_prerequisites()
            self.ctrl.refresh_tools()
            self.root.after(0, lambda: (self._render_setup_list(), self._refresh_sonobus_card(), self._refresh_status_ui()))
            self._append_setup_log("Status komponen diperbarui.")
            self._set_status("Pemeriksaan komponen selesai.")

        threading.Thread(target=_work, daemon=True).start()

    def _install_single_async(self, comp_id: str) -> None:
        if self._busy_install:
            return
        self._busy_install = True
        self._render_setup_list()

        def _work() -> None:
            ok, msg = core.install_prerequisite(comp_id, log_cb=self._append_setup_log)
            self._append_setup_log(msg)
            self._set_status(msg)
            self.prereqs = core.check_prerequisites()
            self.ctrl.refresh_tools()
            self._busy_install = False
            self.root.after(0, lambda: (self._render_setup_list(), self._refresh_sonobus_card(), self._refresh_status_ui()))

        threading.Thread(target=_work, daemon=True).start()

    def _install_all_missing(self) -> None:
        if self._busy_install:
            return
        missing = [str(it["id"]) for it in self.prereqs if not bool(it["installed"]) and str(it["id"]) != "bt_receiver"]
        if not missing:
            self._append_setup_log("Tidak ada komponen winget/otomatis yang perlu dipasang.")
            return
        self._busy_install = True
        self._render_setup_list()

        def _work() -> None:
            for cid in missing:
                _ok, msg = core.install_prerequisite(cid, log_cb=self._append_setup_log)
                self._append_setup_log(msg)
            self.prereqs = core.check_prerequisites()
            self.ctrl.refresh_tools()
            self._busy_install = False
            self.root.after(0, lambda: (self._render_setup_list(), self._refresh_sonobus_card(), self._refresh_status_ui()))
            self._set_status("Batch pemasangan komponen selesai.")

        threading.Thread(target=_work, daemon=True).start()

    # ------------------------------------------------------------------
    # Page 1: Unified TRANSMITTER (Laptop -> HP)
    # ------------------------------------------------------------------
    def _build_transmitter_page(self) -> None:
        page = tk.Frame(self.content, bg=BG)
        self._pages["transmitter"] = page

        self._page_header(
            page,
            "Transmitter — Laptop → HP",
            "Semua jalur kirim suara dari laptop ke HP dalam satu tempat. Pilih metode yang ingin dipakai.",
        )

        # Unified Segmented Switcher
        seg_wrap = tk.Frame(page, bg=BG)
        seg_wrap.pack(fill="x", padx=28, pady=(0, 14))
        for key, title in [
            ("web", "Web Player (QR / USB)"),
            ("vban", "VBAN UDP (6980)"),
            ("sonobus", "SonoBus P2P"),
        ]:
            b = WalnutButton(
                seg_wrap, text=title,
                command=lambda k=key: self._show_tx_sub(k),
                variant=("seg_on" if key == "web" else "seg_off"),
                padx=16, pady=8,
            )
            b.pack(side="left", padx=(0, 8))
            self._tx_seg_btns[key] = b

        self._build_tx_web(page)
        self._build_tx_vban(page)
        self._build_tx_sonobus(page)

    def _show_tx_sub(self, sub: str) -> None:
        self.tx_sub = sub
        for k, fr in self._tx_frames.items():
            if k == sub:
                fr.pack(fill="both", expand=True, padx=28, pady=(0, 24))
            else:
                fr.pack_forget()
        for k, btn in self._tx_seg_btns.items():
            btn.set_variant("seg_on" if k == sub else "seg_off")
        if sub == "sonobus":
            self._refresh_sonobus_card()
        elif sub == "vban":
            self._refresh_vban_ip_chips()
        self._refresh_status_ui()

    def _build_tx_web(self, parent: tk.Widget) -> None:
        fr = tk.Frame(parent, bg=BG)
        self._tx_frames["web"] = fr

        cols = tk.Frame(fr, bg=BG)
        cols.pack(fill="x")

        # Left column: controls & telemetry
        left_card = self._card(cols, padx=20, pady=18)
        left_card.pack(side="left", fill="both", expand=True, padx=(0, 14))

        top = tk.Frame(left_card, bg=CARD_BG)
        top.pack(fill="x")
        tk.Label(top, text="Web Audio Player", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack(side="left")
        self.web_pill = self._pill(top, "Mati", fg=MUTED, bg="#2c221b")
        self.web_pill.pack(side="right")

        tk.Label(
            left_card,
            text="Buka langsung di browser HP (Android & iOS) tanpa instal aplikasi. Mendukung PCM 3D, Stream FLAC/ALAC, dan WebRTC UDP.",
            font=self.f_small, fg=MUTED, bg=CARD_BG, justify="left", wraplength=410, anchor="w",
        ).pack(fill="x", pady=(6, 14))

        self.btn_web_toggle = WalnutButton(
            left_card, text="Nyalakan Transmitter Web", command=self._toggle_web_cast, variant="primary", pady=9
        )
        self.btn_web_toggle.pack(fill="x", pady=(0, 14))

        # URL Box
        url_box = tk.Frame(left_card, bg=CARD_INNER, highlightthickness=1, highlightbackground=BORDER, padx=12, pady=10)
        url_box.pack(fill="x", pady=(0, 12))
        tk.Label(url_box, text="ALAMAT LAN", font=("Segoe UI Semibold", 8), fg=MUTED, bg=CARD_INNER, anchor="w").pack(fill="x")
        self.web_url_lbl = tk.Label(url_box, text="Belum aktif", font=("Consolas", 11, "bold"), fg=BRONZE_HI, bg=CARD_INNER, anchor="w")
        self.web_url_lbl.pack(fill="x", pady=(2, 8))
        u_btns = tk.Frame(url_box, bg=CARD_INNER)
        u_btns.pack(fill="x")
        self.btn_web_copy = WalnutButton(u_btns, text="Salin URL", command=self._copy_web_url, variant="secondary", padx=12, pady=5, font_spec=("Segoe UI Semibold", 8))
        self.btn_web_copy.pack(side="left", padx=(0, 8))
        self.btn_web_open = WalnutButton(u_btns, text="Buka di Browser", command=self._open_web_url, variant="secondary", padx=12, pady=5, font_spec=("Segoe UI Semibold", 8))
        self.btn_web_open.pack(side="left")

        self.web_alt_lbl = tk.Label(left_card, text="", font=("Consolas", 8), fg="#8c8175", bg=CARD_BG, anchor="w", justify="left")
        self.web_alt_lbl.pack(fill="x", pady=(0, 10))

        # Telemetry grid
        tele = tk.Frame(left_card, bg=CARD_BG)
        tele.pack(fill="x", pady=(0, 12))
        self.tele_dev = self._tele_row(tele, "Sumber Audio", "-")
        self.tele_sr = self._tele_row(tele, "Sample Rate", "48.0 kHz")
        self.tele_lst = self._tele_row(tele, "Pendengar", "0 perangkat · stereo")
        self.tele_eng = self._tele_row(tele, "Mesin Aktif", "PCM · Stream · WebRTC")

        # USB ADB Reverse bar
        tk.Frame(left_card, bg=BORDER, height=1).pack(fill="x", pady=(4, 10))
        usb_row = tk.Frame(left_card, bg=CARD_BG)
        usb_row.pack(fill="x")
        usb_txt = tk.Frame(usb_row, bg=CARD_BG)
        usb_txt.pack(side="left", fill="x", expand=True)
        tk.Label(usb_txt, text="Kabel USB (ADB Reverse)", font=self.f_bold, fg=TEXT, bg=CARD_BG, anchor="w").pack(fill="x")
        self.web_usb_lbl = tk.Label(usb_txt, text="Sambungkan HP via USB untuk latensi paling stabil.", font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w")
        self.web_usb_lbl.pack(fill="x")
        WalnutButton(usb_row, text="Aktifkan USB", command=self._activate_usb_reverse, variant="secondary", padx=12, pady=6, font_spec=("Segoe UI Semibold", 8)).pack(side="right", padx=(8, 0))

        # Right column: QR card
        qr_card = self._card(cols, padx=20, pady=20)
        qr_card.pack(side="right", fill="y")
        tk.Label(qr_card, text="QR Code Web Player", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack()
        tk.Label(qr_card, text="Scan pakai kamera HP", font=self.f_small, fg=MUTED, bg=CARD_BG).pack(pady=(2, 12))

        self.web_qr_frame = tk.Frame(qr_card, bg="#ffffff", padx=10, pady=10, highlightthickness=1, highlightbackground=BORDER_HI)
        self.web_qr_frame.pack()
        self._web_qr_placeholder = make_placeholder_qr_photo(220)
        self._img_refs.append(self._web_qr_placeholder)
        self.web_qr_lbl = tk.Label(self.web_qr_frame, image=self._web_qr_placeholder, bg="#1c1510", bd=0)
        self.web_qr_lbl.pack()

        self.web_qr_hint = tk.Label(
            qr_card, text="Nyalakan Transmitter\nuntuk menampilkan QR", font=self.f_small,
            fg=MUTED, bg=CARD_BG, justify="center",
        )
        self.web_qr_hint.pack(pady=(12, 0))

    def _tele_row(self, parent: tk.Widget, label: str, val: str) -> tk.Label:
        r = tk.Frame(parent, bg=CARD_BG)
        r.pack(fill="x", pady=2)
        tk.Label(r, text=label, font=self.f_small, fg=MUTED, bg=CARD_BG, width=15, anchor="w").pack(side="left")
        vl = tk.Label(r, text=val, font=self.f_small, fg=SILVER, bg=CARD_BG, anchor="w")
        vl.pack(side="left", fill="x", expand=True)
        return vl

    def _build_store_qr_pair(self, parent: tk.Widget, app_key: str) -> None:
        meta = core.STORE_APPS[app_key]
        card = self._card(parent, padx=18, pady=12)
        card.pack(fill="x", pady=(10, 0))

        tk.Label(card, text=f"Download Aplikasi HP ({meta['name']})", font=self.f_h2, fg=TEXT, bg=CARD_BG, anchor="w").pack(fill="x")
        tk.Label(card, text="Scan QR dari kamera HP untuk memasang langsung dari toko resmi.", font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w").pack(fill="x", pady=(1, 8))

        grid = tk.Frame(card, bg=CARD_BG)
        grid.pack(fill="x")

        items = [
            ("Android — Google Play", meta["android_label"], meta["android_url"]),
            ("iOS — App Store", meta["ios_label"], meta["ios_url"]),
        ]
        for idx, (plat, sub, url) in enumerate(items):
            box = tk.Frame(grid, bg=CARD_INNER, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=10)
            box.pack(side="left", fill="both", expand=True, padx=(0 if idx == 0 else 7, 7 if idx == 0 else 0))

            tk.Label(box, text=plat, font=self.f_bold, fg=BRONZE_HI, bg=CARD_INNER).pack()
            tk.Label(box, text=sub, font=self.f_small, fg=SILVER, bg=CARD_INNER).pack(pady=(1, 6))

            qr_bg = tk.Frame(box, bg="#ffffff", padx=6, pady=6)
            qr_bg.pack()
            if url not in self._qr_cache:
                self._qr_cache[url] = make_qr_photo(url, size_px=152, quiet=2)
                self._img_refs.append(self._qr_cache[url])
            tk.Label(qr_bg, image=self._qr_cache[url], bg="#ffffff", bd=0).pack()

            tk.Label(box, text=url.replace("https://", ""), font=("Consolas", 7), fg="#8c8175", bg=CARD_INNER, wraplength=330, justify="center").pack(pady=(7, 6))

            brow = tk.Frame(box, bg=CARD_INNER)
            brow.pack()
            WalnutButton(brow, text="Buka Link", command=lambda u=url: webbrowser.open(u), variant="secondary", padx=12, pady=4, font_spec=("Segoe UI Semibold", 8)).pack(side="left", padx=(0, 6))
            WalnutButton(brow, text="Salin", command=lambda u=url, p=plat: self._copy_text(u, p), variant="secondary", padx=12, pady=4, font_spec=("Segoe UI Semibold", 8)).pack(side="left")

    def _build_tx_vban(self, parent: tk.Widget) -> None:
        fr = tk.Frame(parent, bg=BG)
        self._tx_frames["vban"] = fr

        ctrl_card = self._card(fr, padx=18, pady=12)
        ctrl_card.pack(fill="x")

        top = tk.Frame(ctrl_card, bg=CARD_BG)
        top.pack(fill="x")
        tk.Label(top, text="VBAN UDP (Port 6980)", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack(side="left")
        self.vban_pill = self._pill(top, "Mati", fg=MUTED, bg="#2c221b")
        self.vban_pill.pack(side="right")

        tk.Label(
            ctrl_card,
            text="Kirim PCM tanpa kompresi (24/16-bit) ke aplikasi VBAN Receptor di HP lewat Wi-Fi/Hotspot.",
            font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w",
        ).pack(fill="x", pady=(4, 12))

        form = tk.Frame(ctrl_card, bg=CARD_BG)
        form.pack(fill="x")

        tk.Label(form, text="IP HP Tujuan", font=self.f_bold, fg=SILVER, bg=CARD_BG).pack(side="left", padx=(0, 8))
        ent = tk.Entry(
            form, textvariable=self.vban_ip_var, width=18, bg=INPUT_BG, fg=TEXT,
            insertbackground=BRONZE_HI, relief="flat", font=self.f_mono,
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=BRONZE,
        )
        ent.pack(side="left", ipady=5, padx=(0, 12))

        tk.Label(form, text="Kedalaman Bit", font=self.f_bold, fg=SILVER, bg=CARD_BG).pack(side="left", padx=(0, 6))
        for bval in (24, 16):
            rb = tk.Radiobutton(
                form, text=f"{bval}-bit", variable=self.vban_bits, value=bval,
                bg=CARD_BG, fg=TEXT, selectcolor=INPUT_BG, activebackground=CARD_BG,
                activeforeground=BRONZE_HI, font=self.f_body, highlightthickness=0,
            )
            rb.pack(side="left", padx=(0, 8))

        self.btn_vban_toggle = WalnutButton(
            form, text="Nyalakan VBAN", command=self._toggle_vban, variant="primary", padx=16, pady=6
        )
        self.btn_vban_toggle.pack(side="right")

        self.vban_chips_frame = tk.Frame(ctrl_card, bg=CARD_BG)
        self.vban_chips_frame.pack(fill="x", pady=(10, 0))

        self.vban_info_lbl = tk.Label(
            ctrl_card,
            text="Konfigurasi di HP (VBAN Receptor):  Stream = Resonix  ·  Port = 6980  ·  SR = 48000 Hz",
            font=("Consolas", 8), fg=SILVER, bg=CARD_INNER, anchor="w", padx=10, pady=7,
            highlightthickness=1, highlightbackground=BORDER,
        )
        self.vban_info_lbl.pack(fill="x", pady=(12, 0))

        self._build_store_qr_pair(fr, "vban")

    def _refresh_vban_ip_chips(self) -> None:
        for w in self.vban_chips_frame.winfo_children():
            w.destroy()
        ips = core.get_candidate_ips()
        if not ips:
            return
        tk.Label(self.vban_chips_frame, text="IP Terdeteksi:", font=self.f_small, fg=MUTED, bg=CARD_BG).pack(side="left", padx=(0, 6))
        for ip in ips[:4]:
            WalnutButton(
                self.vban_chips_frame, text=ip,
                command=lambda x=ip: self.vban_ip_var.set(x),
                variant="ghost", padx=8, pady=2, font_spec=("Consolas", 8),
            ).pack(side="left", padx=(0, 6))

    def _build_tx_sonobus(self, parent: tk.Widget) -> None:
        fr = tk.Frame(parent, bg=BG)
        self._tx_frames["sonobus"] = fr

        ctrl_card = self._card(fr, padx=18, pady=12)
        ctrl_card.pack(fill="x")

        top = tk.Frame(ctrl_card, bg=CARD_BG)
        top.pack(fill="x")
        tk.Label(top, text="SonoBus P2P Lossless UDP", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack(side="left")
        self.sb_pill = self._pill(top, "Cek...", fg=MUTED, bg="#2c221b")
        self.sb_pill.pack(side="right")

        tk.Label(
            ctrl_card,
            text="Transmitter audio peer-to-peer tanpa kompresi berlatensi sangat rendah (15–40 ms) antara laptop dan HP.",
            font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w",
        ).pack(fill="x", pady=(4, 12))

        act_row = tk.Frame(ctrl_card, bg=CARD_BG)
        act_row.pack(fill="x")
        self.btn_sonobus_action = WalnutButton(
            act_row, text="Buka SonoBus", command=self._on_sonobus_action, variant="primary", padx=18, pady=8
        )
        self.btn_sonobus_action.pack(side="left")
        tk.Label(
            act_row, text="  Tip: Pilih LAN / Private Group → Send Quality: PCM 24-bit Lossless",
            font=self.f_small, fg=SILVER, bg=CARD_BG,
        ).pack(side="left", padx=(10, 0))

        self._build_store_qr_pair(fr, "sonobus")

    def _refresh_sonobus_card(self) -> None:
        ok = self.ctrl.sonobus_installed()
        if ok:
            self.sb_pill.configure(text="Terpasang", fg=LIVE, bg="#1d2e20")
            self.btn_sonobus_action.configure(text="Buka SonoBus")
            self.btn_sonobus_action.set_variant("primary")
        else:
            self.sb_pill.configure(text="Belum Terpasang", fg=WARN, bg="#332717")
            self.btn_sonobus_action.configure(text="Pasang SonoBus (UAC)")
            self.btn_sonobus_action.set_variant("secondary")

    def _on_sonobus_action(self) -> None:
        if self.ctrl.sonobus_installed():
            _ok, msg, _ = self.ctrl.launch_sonobus()
            self._set_status(msg)
        else:
            self._install_single_async("sonobus")

    # ------------------------------------------------------------------
    # Page 2: RECEIVER (HP -> Laptop)
    # ------------------------------------------------------------------
    def _build_receiver_page(self) -> None:
        page = tk.Frame(self.content, bg=BG)
        self._pages["receiver"] = page

        self._page_header(
            page,
            "Receiver — HP → Laptop",
            "Putar suara dari HP melalui speaker atau headset laptop secara langsung.",
        )

        # Card 1: Bluetooth
        c1 = self._card(page, padx=20, pady=16)
        c1.pack(fill="x", padx=28, pady=(0, 12))
        row1 = tk.Frame(c1, bg=CARD_BG)
        row1.pack(fill="x")
        l1 = tk.Frame(row1, bg=CARD_BG)
        l1.pack(side="left", fill="x", expand=True)
        tk.Label(l1, text="Bluetooth Audio Receiver (Native)", font=self.f_h2, fg=TEXT, bg=CARD_BG, anchor="w").pack(fill="x")
        tk.Label(l1, text="Paling praktis tanpa Wi-Fi. Pastikan HP sudah di-pair Bluetooth ke laptop.", font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w").pack(fill="x", pady=(2, 0))
        WalnutButton(row1, text="Buka Bluetooth Receiver", command=self._on_bt_open, variant="secondary", padx=16, pady=8).pack(side="right", padx=(12, 0))

        # Card 2: Hotspot / Wi-Fi (scrcpy)
        c2 = self._card(page, padx=20, pady=16)
        c2.pack(fill="x", padx=28, pady=(0, 12))
        top2 = tk.Frame(c2, bg=CARD_BG)
        top2.pack(fill="x")
        tk.Label(top2, text="Hotspot / Wi-Fi Audio (scrcpy)", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack(side="left")
        self.wifi_pill = self._pill(top2, "Mati", fg=MUTED, bg="#2c221b")
        self.wifi_pill.pack(side="right")

        tk.Label(
            c2,
            text="Kualitas lebih jernih & latensi rendah dibanding Bluetooth (Opus 128 kbps adaptive buffer 5 GHz / Hotspot).",
            font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w",
        ).pack(fill="x", pady=(4, 10))

        cb = tk.Checkbutton(
            c2, text="Speaker HP tetap nyala (non-mute / --audio-dup)",
            variable=self.wifi_keep_spk, bg=CARD_BG, fg=TEXT, selectcolor=INPUT_BG,
            activebackground=CARD_BG, activeforeground=BRONZE_HI, font=self.f_body, highlightthickness=0,
        )
        cb.pack(anchor="w", pady=(0, 10))

        row2 = tk.Frame(c2, bg=CARD_BG)
        row2.pack(fill="x")
        self.btn_wifi_toggle = WalnutButton(row2, text="Sambungkan Audio HP", command=self._toggle_wifi_rx, variant="primary", padx=18, pady=8)
        self.btn_wifi_toggle.pack(side="left")
        self.wifi_status_lbl = tk.Label(row2, text="Belum terhubung.", font=self.f_small, fg=SILVER, bg=CARD_BG, anchor="w")
        self.wifi_status_lbl.pack(side="left", padx=(14, 0), fill="x", expand=True)

        self.wifi_echo_warn = tk.Label(
            c2,
            text="Catatan: Transmitter Web & Receiver HP aktif bersamaan dapat memicu gema. Hentikan salah satu bila perlu.",
            font=self.f_small, fg=WARN, bg="#332717", anchor="w", padx=10, pady=6,
        )

        # Card 3: Wireless Pair
        c3 = self._card(page, padx=20, pady=16)
        c3.pack(fill="x", padx=28, pady=(0, 24))
        tk.Label(c3, text="Pair Nirkabel (Kode 6 Digit)", font=self.f_h2, fg=TEXT, bg=CARD_BG, anchor="w").pack(fill="x")
        tk.Label(c3, text="Di HP: Developer Options → Wireless Debugging → Pair device with pairing code.", font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w").pack(fill="x", pady=(2, 12))

        pform = tk.Frame(c3, bg=CARD_BG)
        pform.pack(fill="x")
        tk.Label(pform, text="IP:Port Pairing", font=self.f_bold, fg=SILVER, bg=CARD_BG).pack(side="left", padx=(0, 8))
        tk.Entry(
            pform, textvariable=self.pair_addr_var, width=20, bg=INPUT_BG, fg=TEXT,
            insertbackground=BRONZE_HI, relief="flat", font=self.f_mono,
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=BRONZE,
        ).pack(side="left", ipady=5, padx=(0, 14))

        tk.Label(pform, text="Kode 6 Digit", font=self.f_bold, fg=SILVER, bg=CARD_BG).pack(side="left", padx=(0, 8))
        tk.Entry(
            pform, textvariable=self.pair_code_var, width=10, bg=INPUT_BG, fg=TEXT,
            insertbackground=BRONZE_HI, relief="flat", font=self.f_mono,
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=BRONZE,
        ).pack(side="left", ipady=5, padx=(0, 14))

        self.btn_pair = WalnutButton(pform, text="Pair & Sambungkan", command=self._on_pair_wireless, variant="secondary", padx=16, pady=6)
        self.btn_pair.pack(side="left")

        self.pair_msg_lbl = tk.Label(c3, text="", font=self.f_small, fg=SILVER, bg=CARD_BG, anchor="w")
        self.pair_msg_lbl.pack(fill="x", pady=(10, 0))

    # ------------------------------------------------------------------
    # Page 3: MULTI-OUTPUT & UTILITAS (Laptop)
    # ------------------------------------------------------------------
    def _build_multi_page(self) -> None:
        page = tk.Frame(self.content, bg=BG)
        self._pages["multi"] = page

        self._page_header(
            page,
            "Multi-Output & Utilitas",
            "Kirim suara laptop ke TWS + headset kabel bersamaan dan rapikan perangkat virtual VAIO.",
        )

        # Card 1: Voicemeeter Potato
        vm_card = self._card(page, padx=20, pady=16)
        vm_card.pack(fill="x", padx=28, pady=(0, 12))
        top = tk.Frame(vm_card, bg=CARD_BG)
        top.pack(fill="x")
        tk.Label(top, text="Voicemeeter Potato (TWS + Kabel, A1–A5)", font=self.f_h2, fg=TEXT, bg=CARD_BG).pack(side="left")
        self.vm_pill = self._pill(top, "Mati", fg=MUTED, bg="#2c221b")
        self.vm_pill.pack(side="right")

        self.vm_a1_lbl = tk.Label(vm_card, text="Output A1: -", font=self.f_body, fg=SILVER, bg=CARD_BG, anchor="w")
        self.vm_a1_lbl.pack(fill="x", pady=(8, 4))
        tk.Label(
            vm_card,
            text="1. Windows Output → Speakers (VB-Audio Voicemeeter VAIO) [pin 6]\n2. Kolom VAIO → nyalakan tombol hijau A1 (kabel) dan A2 (TWS)",
            font=self.f_small, fg=MUTED, bg=CARD_INNER, justify="left", anchor="w", padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        ).pack(fill="x", pady=(4, 12))
        WalnutButton(vm_card, text="Buka Voicemeeter Potato", command=self._on_launch_vm, variant="primary", padx=18, pady=8).pack(anchor="w")

        # Card 2: Sound Cleanup Utilities
        cl_card = self._card(page, padx=20, pady=16)
        cl_card.pack(fill="x", padx=28, pady=(0, 24))
        tk.Label(cl_card, text="Utilitas Jalur Sound Windows (VAIO)", font=self.f_h2, fg=TEXT, bg=CARD_BG, anchor="w").pack(fill="x")
        tk.Label(
            cl_card,
            text="Sembunyikan pin duplikat VB-Audio VAIO agar hanya tersisa 1 jalur output & 1 jalur input utama (out6/in6).",
            font=self.f_small, fg=MUTED, bg=CARD_BG, anchor="w",
        ).pack(fill="x", pady=(2, 12))

        brow = tk.Frame(cl_card, bg=CARD_BG)
        brow.pack(fill="x", pady=(0, 12))
        WalnutButton(brow, text="Rapikan Sound (out6 / in6)", command=lambda: self._on_cleanup(False), variant="secondary", padx=14, pady=7).pack(side="left", padx=(0, 8))
        WalnutButton(brow, text="Pulihkan Semua Jalur VAIO", command=lambda: self._on_cleanup(True), variant="secondary", padx=14, pady=7).pack(side="left")

        self.cleanup_out = tk.Text(
            cl_card, height=7, bg=LOG_BG, fg="#cfc7bc", font=self.f_mono,
            bd=0, highlightthickness=1, highlightbackground=BORDER, wrap="word", state="disabled",
            padx=10, pady=8,
        )
        self.cleanup_out.pack(fill="x")

    # ------------------------------------------------------------------
    # Actions & Live Polling
    # ------------------------------------------------------------------
    def _toggle_web_cast(self) -> None:
        self.btn_web_toggle.set_enabled(False)

        def _work() -> None:
            if self.ctrl.cast_svc.is_running():
                _ok, msg, _ = self.ctrl.stop_web_cast()
            else:
                _ok, msg, _ = self.ctrl.start_web_cast()
            self._set_status(msg)
            self.root.after(0, lambda: (self.btn_web_toggle.set_enabled(True), self._refresh_status_ui()))

        threading.Thread(target=_work, daemon=True).start()

    def _copy_web_url(self) -> None:
        st = self.ctrl.web_cast_status()
        if st.get("url"):
            self._copy_text(str(st["url"]), "URL Web Player")

    def _open_web_url(self) -> None:
        st = self.ctrl.web_cast_status()
        if st.get("url"):
            webbrowser.open(str(st["url"]))

    def _activate_usb_reverse(self) -> None:
        def _work() -> None:
            ok, msg, data = self.ctrl.setup_usb_reverse()
            self._set_status(msg)
            self.root.after(0, lambda: self.web_usb_lbl.configure(
                text=(f"USB aktif: {data['url']} ({data['serial']})" if ok else msg),
                fg=(LIVE if ok else WARN),
            ))

        threading.Thread(target=_work, daemon=True).start()

    def _toggle_vban(self) -> None:
        def _work() -> None:
            vb = self.ctrl.vban_status()
            if vb.get("active"):
                _ok, msg, _ = self.ctrl.stop_vban()
            else:
                _ok, msg, _ = self.ctrl.start_vban(self.vban_ip_var.get(), bits=self.vban_bits.get())
            self._set_status(msg)
            self.root.after(0, self._refresh_status_ui)

        threading.Thread(target=_work, daemon=True).start()

    def _on_bt_open(self) -> None:
        _ok, msg, _ = self.ctrl.launch_bt_receiver()
        self._set_status(msg)

    def _toggle_wifi_rx(self) -> None:
        self.btn_wifi_toggle.set_enabled(False)

        def _work() -> None:
            st = self.ctrl.wifi_receiver_status()
            if st.get("running"):
                _ok, msg, _ = self.ctrl.stop_wifi_receiver()
            else:
                self._set_status("Mencari perangkat Android...")
                _ok, msg, _ = self.ctrl.start_wifi_receiver(mute_phone=(not self.wifi_keep_spk.get()))
            self._set_status(msg)
            self.root.after(0, lambda: (self.btn_wifi_toggle.set_enabled(True), self._refresh_status_ui()))

        threading.Thread(target=_work, daemon=True).start()

    def _on_pair_wireless(self) -> None:
        self.btn_pair.set_enabled(False)
        self.pair_msg_lbl.configure(text="Melakukan pairing...", fg=SILVER)

        def _work() -> None:
            ok, msg, _ = self.ctrl.pair_wireless_adb(
                self.pair_addr_var.get(),
                self.pair_code_var.get(),
                mute_phone=(not self.wifi_keep_spk.get()),
            )
            self._set_status(msg)
            self.root.after(0, lambda: (
                self.btn_pair.set_enabled(True),
                self.pair_msg_lbl.configure(text=msg, fg=(LIVE if ok else WARN)),
                self._refresh_status_ui(),
            ))

        threading.Thread(target=_work, daemon=True).start()

    def _on_launch_vm(self) -> None:
        def _work() -> None:
            _ok, msg, _ = self.ctrl.launch_voicemeeter()
            self._set_status(msg)
            self.root.after(0, self._refresh_vm_status)

        threading.Thread(target=_work, daemon=True).start()

    def _refresh_vm_status(self) -> None:
        st = self.ctrl.voicemeeter_status()
        if st["running"]:
            self.vm_pill.configure(text="Berjalan", fg=LIVE, bg="#1d2e20")
            a1 = str(st["a1"]) or f"Belum dipilih (pilih {st['wiredTip']})"
            self.vm_a1_lbl.configure(text=f"Output A1: {a1}", fg=(SILVER if st["a1"] else WARN))
        else:
            self.vm_pill.configure(text=("Mati" if st["installed"] else "Belum Terpasang"), fg=(MUTED if st["installed"] else WARN), bg=("#2c221b" if st["installed"] else "#332717"))
            self.vm_a1_lbl.configure(text=(f"Output A1: Voicemeeter belum berjalan" if st["installed"] else "Buka Setup & Komponen untuk memasang Voicemeeter Potato."), fg=MUTED)

    def _on_cleanup(self, restore: bool) -> None:
        self._set_status("Menjalankan cleanup VAIO...")

        def _work() -> None:
            _ok, msg, data = self.ctrl.run_sound_cleanup(restore=restore)
            out = str(data.get("output", ""))
            self._set_status(msg)

            def _upd() -> None:
                self.cleanup_out.configure(state="normal")
                self.cleanup_out.delete("1.0", "end")
                self.cleanup_out.insert("end", out or msg)
                self.cleanup_out.configure(state="disabled")

            self.root.after(0, _upd)

        threading.Thread(target=_work, daemon=True).start()

    def _on_stop_all(self) -> None:
        def _work() -> None:
            self.ctrl.stop_all()
            self._set_status("Semua proses audio aktif dihentikan.")
            self.root.after(0, self._refresh_status_ui)

        threading.Thread(target=_work, daemon=True).start()

    def _refresh_status_ui(self) -> None:
        wst = self.ctrl.web_cast_status()
        vb = self.ctrl.vban_status()
        wf = self.ctrl.wifi_receiver_status()

        # Web Transmitter UI
        if wst["running"]:
            url = str(wst["url"])
            self.web_pill.configure(text="LIVE", fg=LIVE, bg="#1d2e20")
            self.btn_web_toggle.configure(text="Hentikan Transmitter Web")
            self.btn_web_toggle.set_variant("danger")
            self.web_url_lbl.configure(text=url)
            self.btn_web_copy.set_enabled(True)
            self.btn_web_open.set_enabled(True)
            ips = wst.get("ips") or []
            alt_lines = [f"alt: http://{ip}:{wst['port']} ({lbl})" for ip, lbl in ips[1:]]  # type: ignore[index]
            self.web_alt_lbl.configure(text="\n".join(alt_lines))
            self.tele_dev.configure(text=str(wst["device"]))
            self.tele_sr.configure(text=f"{float(wst['sampleRate']) / 1000.0:.1f} kHz · {wst['channels']}ch")  # type: ignore[arg-type]
            self.tele_lst.configure(text=f"{wst['listeners']} perangkat · {wst['mode']}")
            engs = ["PCM"]
            if wst.get("ffmpeg"):
                engs.append("Stream")
            if wst.get("webrtc"):
                engs.append("WebRTC")
            backend_tag = " · Rust+C++20" if wst.get("engine") == "rust+cpp20" else ""
            self.tele_eng.configure(text=" · ".join(engs) + backend_tag)
            if url != self._last_web_qr_url:
                try:
                    ph = make_qr_photo(url, size_px=220, quiet=2)
                    self._qr_cache[url] = ph
                    self._img_refs.append(ph)
                    self.web_qr_lbl.configure(image=ph, bg="#ffffff")
                    self._last_web_qr_url = url
                except Exception:
                    pass
            self.web_qr_hint.configure(text="Scan QR pakai kamera HP\nAndroid / iOS → tekan Play", fg=SILVER)
            self.sb_web_lbl.configure(text=f"● Web Cast: LIVE ({wst['listeners']})", fg=LIVE)
        else:
            self.web_pill.configure(text="Mati", fg=MUTED, bg="#2c221b")
            self.btn_web_toggle.configure(text="Nyalakan Transmitter Web")
            self.btn_web_toggle.set_variant("primary")
            self.web_url_lbl.configure(text="Belum aktif")
            self.btn_web_copy.set_enabled(False)
            self.btn_web_open.set_enabled(False)
            self.web_alt_lbl.configure(text="")
            self.tele_dev.configure(text="-")
            self.tele_lst.configure(text="0 perangkat · stereo")
            if self._last_web_qr_url:
                self.web_qr_lbl.configure(image=self._web_qr_placeholder, bg="#1c1510")
                self._last_web_qr_url = ""
            self.web_qr_hint.configure(text="Nyalakan Transmitter\nuntuk menampilkan QR", fg=MUTED)
            self.sb_web_lbl.configure(text="● Web Cast: Mati", fg=MUTED)

        # VBAN UI
        if vb.get("active"):
            self.vban_pill.configure(text="LIVE", fg=LIVE, bg="#1d2e20")
            self.btn_vban_toggle.configure(text="Hentikan VBAN")
            self.btn_vban_toggle.set_variant("danger")
            self.vban_info_lbl.configure(
                text=f"Aktif -> {vb['target']}:{vb['port']}  ·  Stream = {vb['stream']}  ·  {vb['bits']}-bit PCM",
                fg=LIVE,
            )
            self.sb_vban_lbl.configure(text=f"● VBAN: {vb['target']}", fg=LIVE)
        else:
            self.vban_pill.configure(text="Mati", fg=MUTED, bg="#2c221b")
            self.btn_vban_toggle.configure(text="Nyalakan VBAN")
            self.btn_vban_toggle.set_variant("primary")
            self.vban_info_lbl.configure(
                text="Konfigurasi di HP (VBAN Receptor):  Stream = Resonix  ·  Port = 6980  ·  SR = 48000 Hz",
                fg=SILVER,
            )
            self.sb_vban_lbl.configure(text="● VBAN UDP: Mati", fg=MUTED)

        # Wi-Fi Receiver UI
        if wf.get("running"):
            self.wifi_pill.configure(text="LIVE", fg=LIVE, bg="#1d2e20")
            self.btn_wifi_toggle.configure(text="Hentikan")
            self.btn_wifi_toggle.set_variant("danger")
            self.wifi_status_lbl.configure(text=f"{wf.get('serial')} · {wf.get('band')} · {wf.get('buf')} · {wf.get('spk')}", fg=LIVE)
            self.sb_wifi_lbl.configure(text="● Receiver HP: LIVE", fg=LIVE)
            if wst["running"]:
                self.wifi_echo_warn.pack(fill="x", pady=(10, 0))
            else:
                self.wifi_echo_warn.pack_forget()
        else:
            self.wifi_pill.configure(text="Mati", fg=MUTED, bg="#2c221b")
            self.btn_wifi_toggle.configure(text="Sambungkan Audio HP")
            self.btn_wifi_toggle.set_variant("primary")
            self.wifi_status_lbl.configure(text="Belum terhubung.", fg=MUTED)
            self.sb_wifi_lbl.configure(text="● Receiver HP: Mati", fg=MUTED)
            self.wifi_echo_warn.pack_forget()

    def _periodic_poll(self) -> None:
        if self._closing:
            return
        self._refresh_status_ui()
        if self.active_section == "multi":
            self._refresh_vm_status()
        self.root.after(2000, self._periodic_poll)

    # ------------------------------------------------------------------
    # Verification Auto-Capture Mode
    # ------------------------------------------------------------------
    def _run_auto_capture(self) -> None:
        out_dir = self.capture_dir or "."
        os.makedirs(out_dir, exist_ok=True)
        results = []
        try:
            # Start web cast briefly so transmitter_web.png displays a real live QR code!
            ok, msg, _ = self.ctrl.start_web_cast()
            print(f"CAPTURE_CAST_START ok={ok} msg={msg}", flush=True)
            shots = [
                ("setup", lambda: self._show_section("setup")),
                ("transmitter_web", lambda: (self._show_section("transmitter"), self._show_tx_sub("web"))),
                ("transmitter_vban", lambda: (self._show_section("transmitter"), self._show_tx_sub("vban"))),
                ("transmitter_sonobus", lambda: (self._show_section("transmitter"), self._show_tx_sub("sonobus"))),
                ("receiver", lambda: self._show_section("receiver")),
                ("multi", lambda: self._show_section("multi")),
            ]
            for name, fn in shots:
                fn()
                self._refresh_status_ui()
                self._update_scrollbar()
                self.root.update_idletasks()
                self.root.update()
                time.sleep(0.18)
                p = os.path.join(out_dir, f"{name}.png")
                info = capture_window_png(self.root, p)
                results.append(info)
                print(f"CAPTURE_OK {name} {info['w']}x{info['h']} pw={info['printWindowOk']} -> {p}", flush=True)
        finally:
            self.ctrl.shutdown()
            self._closing = True
            self.root.destroy()

    def on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.ctrl.shutdown()
        finally:
            self.root.destroy()


def main() -> int:
    parser = argparse.ArgumentParser(description="Resonix v6.0 Desktop GUI")
    parser.add_argument("--capture-tabs", default=None, help="Capture screenshots of all GUI tabs and exit")
    args = parser.parse_args()

    root = tk.Tk()
    ResonixGUI(root, capture_dir=args.capture_tabs)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
