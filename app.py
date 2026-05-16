import os
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    _DND_AVAILABLE = True
except ImportError:
    _DND_AVAILABLE = False

import processor


# ── Appearance ───────────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

HANDLE_RADIUS = 7          # corner handle size on canvas, pixels
MIN_RECT_PX   = 10         # minimum mask rect dimension in image pixels
PREVIEW_QUALITY_DRAG = Image.BILINEAR   # fast during interaction
PREVIEW_QUALITY_IDLE = Image.LANCZOS    # quality when still


class App(ctk.CTk, TkinterDnD.DnDWrapper if _DND_AVAILABLE else object):
    def __init__(self):
        super().__init__()
        if _DND_AVAILABLE:
            self.TkdndVersion = TkinterDnD._require(self)
        self.title("TV Watermark Remover")
        self.geometry("1280x800")
        self.minsize(900, 600)

        # ── State ──────────────────────────────────────────────────────────
        self.image_paths: list[str] = []
        self.current_path: str | None = None
        self.orig_image: Image.Image | None = None   # full-res PIL
        self.preview_base: Image.Image | None = None  # scaled-to-canvas PIL

        # mask_rect: (x, y, w, h) in ORIGINAL image pixel coords
        self.mask_rect: tuple[float, float, float, float] | None = None

        # canvas display geometry
        self._scale: float = 1.0
        self._off_x: int = 0
        self._off_y: int = 0

        # interaction
        self._drag_state: str = "idle"   # idle|drawing|moving|resize_nw|..._ne|..._sw|..._se
        self._drag_anchor: tuple[float, float] = (0, 0)
        self._drag_orig_rect: tuple[float, float, float, float] | None = None

        # batch processing
        self._work_queue: queue.Queue | None = None
        self._cancel_event = threading.Event()

        self._build_ui()

    # ═══════════════════════════════════════════════════════════════════════
    #  UI CONSTRUCTION
    # ═══════════════════════════════════════════════════════════════════════

    def _build_ui(self):
        self.grid_rowconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=0)
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)

        self._build_left_panel()
        self._build_canvas_panel()
        self._build_right_panel()
        self._build_bottom_bar()

    # ── Left panel: file list ─────────────────────────────────────────────

    def _build_left_panel(self):
        f = ctk.CTkFrame(self, width=200, corner_radius=0)
        f.grid(row=0, column=0, sticky="nsew")
        f.grid_propagate(False)
        f.grid_rowconfigure(1, weight=1)
        f.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(f, text="Images", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, columnspan=2, padx=12, pady=(12, 4), sticky="w")

        # native Listbox (CTk has no listbox widget)
        self.file_list = tk.Listbox(
            f, bg="#2b2b2b", fg="#ebebeb", selectbackground="#1f6aa5",
            activestyle="none", borderwidth=0, highlightthickness=0,
            font=("Segoe UI", 9), relief="flat")
        self.file_list.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=8, pady=4)
        self.file_list.bind("<<ListboxSelect>>", self._on_list_select)
        if _DND_AVAILABLE:
            self.file_list.drop_target_register(DND_FILES)
            self.file_list.dnd_bind("<<Drop>>", self._on_drop)

        btn_row = ctk.CTkFrame(f, fg_color="transparent")
        btn_row.grid(row=2, column=0, columnspan=2, padx=8, pady=(0, 4), sticky="ew")
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(btn_row, text="Add Files", height=30,
                      command=self._add_files).grid(row=0, column=0, padx=(0, 2), sticky="ew")
        ctk.CTkButton(btn_row, text="Remove", height=30, fg_color="#3a3a3a",
                      hover_color="#2a2a2a",
                      command=self._remove_selected).grid(row=0, column=1, padx=(2, 0), sticky="ew")

        ctk.CTkButton(f, text="Clear All", height=26, fg_color="#3a3a3a",
                      hover_color="#2a2a2a",
                      command=self._clear_all).grid(row=3, column=0, columnspan=2,
                                                    padx=8, pady=(0, 10), sticky="ew")

    # ── Center: canvas ────────────────────────────────────────────────────

    def _build_canvas_panel(self):
        f = ctk.CTkFrame(self, corner_radius=0, fg_color="#1a1a1a")
        f.grid(row=0, column=1, sticky="nsew")
        f.grid_rowconfigure(1, weight=1)
        f.grid_columnconfigure(0, weight=1)

        hint = ("Drop images here or use Add Files  ·  Draw a box over the logo  ·  drag to move, corners to resize"
                if _DND_AVAILABLE else
                "Draw a box over the logo / watermark  (drag to move, corners to resize)")
        lbl = ctk.CTkLabel(f, text=hint, font=ctk.CTkFont(size=11), text_color="#888888")
        lbl.grid(row=0, column=0, pady=(8, 2))

        self.canvas = tk.Canvas(f, bg="#111111", highlightthickness=0, cursor="crosshair")
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))

        self.canvas.bind("<Configure>",       self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>",   self._on_mouse_down)
        self.canvas.bind("<B1-Motion>",       self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.canvas.bind("<Motion>",          self._on_mouse_hover)
        if _DND_AVAILABLE:
            self.canvas.drop_target_register(DND_FILES)
            self.canvas.dnd_bind("<<Drop>>", self._on_drop)

        self._canvas_image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._tk_image = None  # keep ref to prevent GC

    # ── Right panel: controls ─────────────────────────────────────────────

    def _build_right_panel(self):
        f = ctk.CTkScrollableFrame(self, width=230, corner_radius=0)
        f.grid(row=0, column=2, sticky="nsew")
        f.grid_columnconfigure(0, weight=1)

        row = 0

        def section(label, r):
            ctk.CTkLabel(f, text=label, font=ctk.CTkFont(size=12, weight="bold"),
                         text_color="#aaaaaa").grid(
                row=r, column=0, sticky="w", padx=14, pady=(14, 3))
            return r + 1

        # ── Quick presets ──
        row = section("Quick Logo Position", row)
        grid = ctk.CTkFrame(f, fg_color="transparent")
        grid.grid(row=row, column=0, padx=10, pady=2, sticky="ew")
        grid.grid_columnconfigure((0, 1), weight=1)
        row += 1

        presets = [("Top Left", "tl"), ("Top Right", "tr"),
                   ("Bot Left", "bl"), ("Bot Right", "br")]
        for i, (lbl, pos) in enumerate(presets):
            ctk.CTkButton(grid, text=lbl, height=32,
                          command=lambda p=pos: self._apply_preset(p)).grid(
                row=i // 2, column=i % 2, padx=3, pady=3, sticky="ew")

        # ── Preset size ──
        row = section("Logo Size (% of image)", row)
        ctk.CTkLabel(f, text="Width %", font=ctk.CTkFont(size=11)).grid(
            row=row, column=0, sticky="w", padx=14, pady=(2, 0))
        row += 1
        self.preset_w = ctk.IntVar(value=18)
        ctk.CTkSlider(f, from_=5, to=50, variable=self.preset_w,
                      command=self._update_size_labels).grid(
            row=row, column=0, sticky="ew", padx=12)
        row += 1
        self.lbl_pw = ctk.CTkLabel(f, text="18%", font=ctk.CTkFont(size=10),
                                   text_color="#888888")
        self.lbl_pw.grid(row=row, column=0, sticky="w", padx=14)
        row += 1

        ctk.CTkLabel(f, text="Height %", font=ctk.CTkFont(size=11)).grid(
            row=row, column=0, sticky="w", padx=14, pady=(4, 0))
        row += 1
        self.preset_h = ctk.IntVar(value=12)
        ctk.CTkSlider(f, from_=3, to=40, variable=self.preset_h,
                      command=self._update_size_labels).grid(
            row=row, column=0, sticky="ew", padx=12)
        row += 1
        self.lbl_ph = ctk.CTkLabel(f, text="12%", font=ctk.CTkFont(size=10),
                                   text_color="#888888")
        self.lbl_ph.grid(row=row, column=0, sticky="w", padx=14)
        row += 1

        # ── Mask expand ──
        row = section("Mask Expand (px)", row)
        self.expand_var = ctk.IntVar(value=4)
        ctk.CTkSlider(f, from_=0, to=30, variable=self.expand_var,
                      command=self._update_expand_label).grid(
            row=row, column=0, sticky="ew", padx=12)
        row += 1
        self.lbl_expand = ctk.CTkLabel(f, text="4 px", font=ctk.CTkFont(size=10),
                                       text_color="#888888")
        self.lbl_expand.grid(row=row, column=0, sticky="w", padx=14)
        row += 1

        # ── Method ──
        row = section("Inpainting Method", row)
        self.method_var = ctk.StringVar(value="opencv")
        ctk.CTkRadioButton(f, text="OpenCV TELEA  (fast, no download)",
                           variable=self.method_var, value="opencv").grid(
            row=row, column=0, sticky="w", padx=14, pady=2)
        row += 1
        ctk.CTkRadioButton(f, text="LaMa AI  (best quality, ~200 MB)",
                           variable=self.method_var, value="lama").grid(
            row=row, column=0, sticky="w", padx=14, pady=2)
        row += 1

        # ── Output ──
        row = section("Output", row)
        self.out_mode = ctk.StringVar(value="same")
        ctk.CTkRadioButton(f, text="Same folder as input",
                           variable=self.out_mode, value="same",
                           command=self._on_out_mode).grid(
            row=row, column=0, sticky="w", padx=14, pady=2)
        row += 1
        ctk.CTkRadioButton(f, text="Custom folder",
                           variable=self.out_mode, value="custom",
                           command=self._on_out_mode).grid(
            row=row, column=0, sticky="w", padx=14, pady=2)
        row += 1

        self.out_path_var = ctk.StringVar()
        self.out_entry = ctk.CTkEntry(f, textvariable=self.out_path_var,
                                      placeholder_text="Select output folder…",
                                      state="disabled")
        self.out_entry.grid(row=row, column=0, sticky="ew", padx=10, pady=(2, 0))
        row += 1
        self.out_browse_btn = ctk.CTkButton(f, text="Browse…", height=28,
                                            fg_color="#3a3a3a", hover_color="#2a2a2a",
                                            state="disabled",
                                            command=self._browse_out)
        self.out_browse_btn.grid(row=row, column=0, sticky="ew", padx=10, pady=(2, 0))
        row += 1

        ctk.CTkLabel(f, text="Output filename suffix", font=ctk.CTkFont(size=11)).grid(
            row=row, column=0, sticky="w", padx=14, pady=(10, 2))
        row += 1
        self.suffix_var = ctk.StringVar(value="_clean")
        ctk.CTkEntry(f, textvariable=self.suffix_var).grid(
            row=row, column=0, sticky="ew", padx=10, pady=(0, 4))

    # ── Bottom bar: process / progress ───────────────────────────────────

    def _build_bottom_bar(self):
        f = ctk.CTkFrame(self, height=68, corner_radius=0)
        f.grid(row=1, column=0, columnspan=3, sticky="ew")
        f.grid_propagate(False)
        f.grid_columnconfigure(3, weight=1)

        self.process_btn = ctk.CTkButton(
            f, text="Remove Logos from All Images",
            font=ctk.CTkFont(size=13, weight="bold"),
            width=260, height=44, command=self._start_batch)
        self.process_btn.grid(row=0, column=0, padx=14, pady=12)

        self.replace_btn = ctk.CTkButton(
            f, text="✓ Replace Originals", height=44,
            fg_color="#1a5c2a", hover_color="#145022",
            command=self._start_replace)
        self.replace_btn.grid(row=0, column=1, padx=(0, 6), pady=12)

        self.cancel_btn = ctk.CTkButton(
            f, text="Cancel", width=90, height=44,
            fg_color="#3a3a3a", hover_color="#2a2a2a",
            state="disabled", command=self._cancel_batch)
        self.cancel_btn.grid(row=0, column=2, padx=(0, 10), pady=12)

        self.progress_bar = ctk.CTkProgressBar(f, height=16)
        self.progress_bar.grid(row=0, column=3, sticky="ew", padx=(0, 14), pady=12)
        self.progress_bar.set(0)

        self.status_lbl = ctk.CTkLabel(f, text="Add images to get started",
                                       font=ctk.CTkFont(size=11), width=220,
                                       text_color="#888888")
        self.status_lbl.grid(row=0, column=4, padx=(0, 14))

    # ═══════════════════════════════════════════════════════════════════════
    #  FILE LIST
    # ═══════════════════════════════════════════════════════════════════════

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select Images",
            filetypes=[("Image files", "*.jpg *.jpeg *.png *.bmp *.tiff *.tif *.webp")])
        added = 0
        for p in paths:
            if p not in self.image_paths:
                self.image_paths.append(p)
                self.file_list.insert(tk.END, Path(p).name)
                added += 1
        if added and self.current_path is None:
            self.file_list.selection_set(0)
            self._load_preview(self.image_paths[0])
        self._update_status_count()

    def _remove_selected(self):
        sel = self.file_list.curselection()
        if not sel:
            return
        idx = sel[0]
        self.image_paths.pop(idx)
        self.file_list.delete(idx)
        if self.image_paths:
            new_idx = min(idx, len(self.image_paths) - 1)
            self.file_list.selection_set(new_idx)
            self._load_preview(self.image_paths[new_idx])
        else:
            self.current_path = None
            self.orig_image = None
            self.preview_base = None
            self.canvas.delete("all")
            self._canvas_image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._update_status_count()

    def _clear_all(self):
        self.image_paths.clear()
        self.file_list.delete(0, tk.END)
        self.current_path = None
        self.orig_image = None
        self.preview_base = None
        self.canvas.delete("all")
        self._canvas_image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._update_status_count()

    def _on_list_select(self, _event):
        sel = self.file_list.curselection()
        if sel:
            self._load_preview(self.image_paths[sel[0]])

    def _on_drop(self, event):
        paths = self._parse_drop_paths(event.data)
        valid_exts = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}
        added = 0
        for p in paths:
            if Path(p).suffix.lower() in valid_exts and p not in self.image_paths:
                self.image_paths.append(p)
                self.file_list.insert(tk.END, Path(p).name)
                added += 1
        if added:
            if self.current_path is None:
                self.file_list.selection_set(0)
                self._load_preview(self.image_paths[0])
            self._update_status_count()

    @staticmethod
    def _parse_drop_paths(data: str) -> list[str]:
        # tkinterdnd2 wraps paths containing spaces in {braces}
        return [m[1] or m[2] for m in re.finditer(r'\{([^}]*)\}|(\S+)', data) if m[1] or m[2]]

    # ═══════════════════════════════════════════════════════════════════════
    #  PREVIEW / CANVAS
    # ═══════════════════════════════════════════════════════════════════════

    def _load_preview(self, path):
        self.current_path = path
        try:
            self.orig_image = Image.open(path).convert("RGB")
        except Exception as e:
            messagebox.showerror("Error", f"Cannot open image:\n{e}")
            return
        self._refit()

    def _on_canvas_resize(self, _event):
        self._refit()

    def _refit(self):
        if self.orig_image is None:
            return
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if cw < 10 or ch < 10:
            return
        iw, ih = self.orig_image.size
        scale = min(cw / iw, ch / ih)
        self._scale = scale
        nw, nh = int(iw * scale), int(ih * scale)
        self._off_x = (cw - nw) // 2
        self._off_y = (ch - nh) // 2
        self.preview_base = self.orig_image.resize((nw, nh), PREVIEW_QUALITY_IDLE)
        self._redraw(dragging=False)

    def _redraw(self, dragging=False):
        if self.preview_base is None:
            return

        quality = PREVIEW_QUALITY_DRAG if dragging else PREVIEW_QUALITY_IDLE

        # Start from the already-scaled base (don't re-scale during drag)
        img = self.preview_base.copy().convert("RGBA")
        draw = ImageDraw.Draw(img)

        if self.mask_rect is not None:
            # Convert image coords → canvas display coords (relative to image offset)
            x, y, w, h = self.mask_rect
            cx1 = int(x * self._scale)
            cy1 = int(y * self._scale)
            cx2 = int((x + w) * self._scale)
            cy2 = int((y + h) * self._scale)

            # Semi-transparent fill
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ov_draw = ImageDraw.Draw(overlay)
            ov_draw.rectangle([cx1, cy1, cx2, cy2], fill=(255, 40, 40, 90))
            img = Image.alpha_composite(img, overlay)
            draw = ImageDraw.Draw(img)

            # Outline
            draw.rectangle([cx1, cy1, cx2, cy2], outline=(255, 80, 80, 255), width=2)

            # Corner handles
            hr = HANDLE_RADIUS
            for hx, hy in [(cx1, cy1), (cx2, cy1), (cx1, cy2), (cx2, cy2)]:
                draw.ellipse([hx - hr, hy - hr, hx + hr, hy + hr],
                             fill=(255, 255, 255, 230), outline=(200, 80, 80, 255), width=1)

        self._tk_image = ImageTk.PhotoImage(img.convert("RGB"))
        self.canvas.coords(self._canvas_image_id, self._off_x, self._off_y)
        self.canvas.itemconfig(self._canvas_image_id, image=self._tk_image)

    # ── Coordinate helpers ────────────────────────────────────────────────

    def _c2i(self, cx, cy):
        """Canvas pixel → image pixel (float)."""
        return (cx - self._off_x) / self._scale, (cy - self._off_y) / self._scale

    def _i2c(self, ix, iy):
        """Image pixel → canvas pixel (float)."""
        return ix * self._scale + self._off_x, iy * self._scale + self._off_y

    def _clamp_to_image(self, ix, iy):
        if self.orig_image is None:
            return ix, iy
        iw, ih = self.orig_image.size
        return max(0.0, min(float(iw), ix)), max(0.0, min(float(ih), iy))

    def _hit_test(self, ix, iy):
        """Returns drag state string if we hit a handle or the rect interior."""
        if self.mask_rect is None:
            return "idle"
        x, y, w, h = self.mask_rect
        # handle size in image coords
        hs = HANDLE_RADIUS / self._scale

        def near(px, py): return abs(ix - px) < hs and abs(iy - py) < hs

        if near(x,     y    ): return "resize_nw"
        if near(x + w, y    ): return "resize_ne"
        if near(x,     y + h): return "resize_sw"
        if near(x + w, y + h): return "resize_se"
        if x <= ix <= x + w and y <= iy <= y + h:
            return "moving"
        return "idle"

    # ── Mouse events ──────────────────────────────────────────────────────

    def _on_mouse_down(self, event):
        if self.orig_image is None:
            return
        ix, iy = self._c2i(event.x, event.y)
        state = self._hit_test(ix, iy)

        if state in ("resize_nw", "resize_ne", "resize_sw", "resize_se", "moving"):
            self._drag_state = state
            self._drag_anchor = (ix, iy)
            self._drag_orig_rect = self.mask_rect
        else:
            # Start drawing a new rect
            self._drag_state = "drawing"
            self._drag_anchor = self._clamp_to_image(ix, iy)
            self.mask_rect = (*self._drag_anchor, 0.0, 0.0)

    def _on_mouse_drag(self, event):
        if self.orig_image is None or self._drag_state == "idle":
            return
        ix, iy = self._c2i(event.x, event.y)
        ix, iy = self._clamp_to_image(ix, iy)
        iw, ih = self.orig_image.size

        if self._drag_state == "drawing":
            ax, ay = self._drag_anchor
            x1, y1 = min(ax, ix), min(ay, iy)
            x2, y2 = max(ax, ix), max(ay, iy)
            self.mask_rect = (x1, y1, x2 - x1, y2 - y1)

        elif self._drag_state == "moving":
            ox, oy = self._drag_anchor
            rx, ry, rw, rh = self._drag_orig_rect
            nx = max(0.0, min(iw - rw, rx + (ix - ox)))
            ny = max(0.0, min(ih - rh, ry + (iy - oy)))
            self.mask_rect = (nx, ny, rw, rh)

        elif self._drag_state in ("resize_nw", "resize_ne", "resize_sw", "resize_se"):
            ox, oy = self._drag_anchor
            rx, ry, rw, rh = self._drag_orig_rect
            # corners in image coords
            x1, y1, x2, y2 = rx, ry, rx + rw, ry + rh

            if self._drag_state == "resize_nw":
                x1 = min(ix, x2 - MIN_RECT_PX)
                y1 = min(iy, y2 - MIN_RECT_PX)
            elif self._drag_state == "resize_ne":
                x2 = max(ix, x1 + MIN_RECT_PX)
                y1 = min(iy, y2 - MIN_RECT_PX)
            elif self._drag_state == "resize_sw":
                x1 = min(ix, x2 - MIN_RECT_PX)
                y2 = max(iy, y1 + MIN_RECT_PX)
            elif self._drag_state == "resize_se":
                x2 = max(ix, x1 + MIN_RECT_PX)
                y2 = max(iy, y1 + MIN_RECT_PX)

            x1 = max(0.0, min(iw, x1))
            y1 = max(0.0, min(ih, y1))
            x2 = max(0.0, min(iw, x2))
            y2 = max(0.0, min(ih, y2))
            self.mask_rect = (x1, y1, x2 - x1, y2 - y1)

        self._redraw(dragging=True)

    def _on_mouse_up(self, event):
        self._drag_state = "idle"
        self._drag_anchor = (0, 0)
        self._drag_orig_rect = None
        # Final quality redraw
        self._redraw(dragging=False)

    def _on_mouse_hover(self, event):
        if self.orig_image is None:
            return
        ix, iy = self._c2i(event.x, event.y)
        state = self._hit_test(ix, iy)
        cursors = {
            "resize_nw": "size_nw_se",
            "resize_se": "size_nw_se",
            "resize_ne": "size_ne_sw",
            "resize_sw": "size_ne_sw",
            "moving":    "fleur",
            "idle":      "crosshair",
        }
        self.canvas.configure(cursor=cursors.get(state, "crosshair"))

    # ═══════════════════════════════════════════════════════════════════════
    #  CONTROLS
    # ═══════════════════════════════════════════════════════════════════════

    def _update_size_labels(self, _=None):
        self.lbl_pw.configure(text=f"{int(self.preset_w.get())}%")
        self.lbl_ph.configure(text=f"{int(self.preset_h.get())}%")

    def _update_expand_label(self, _=None):
        self.lbl_expand.configure(text=f"{int(self.expand_var.get())} px")

    def _apply_preset(self, pos: str):
        if self.orig_image is None:
            messagebox.showwarning("No image", "Load an image first.")
            return
        iw, ih = self.orig_image.size
        wp = self.preset_w.get() / 100.0
        hp = self.preset_h.get() / 100.0
        w = iw * wp
        h = ih * hp
        pad = 6

        rects = {
            "tl": (pad,          pad,           w, h),
            "tr": (iw - w - pad, pad,           w, h),
            "bl": (pad,          ih - h - pad,  w, h),
            "br": (iw - w - pad, ih - h - pad,  w, h),
        }
        self.mask_rect = rects[pos]
        self._redraw()

    def _on_out_mode(self):
        if self.out_mode.get() == "custom":
            self.out_entry.configure(state="normal")
            self.out_browse_btn.configure(state="normal")
        else:
            self.out_entry.configure(state="disabled")
            self.out_browse_btn.configure(state="disabled")

    def _browse_out(self):
        d = filedialog.askdirectory(title="Select output folder")
        if d:
            self.out_path_var.set(d)

    def _update_status_count(self):
        n = len(self.image_paths)
        self.status_lbl.configure(
            text=f"{n} image{'s' if n != 1 else ''} loaded")

    # ═══════════════════════════════════════════════════════════════════════
    #  BATCH PROCESSING
    # ═══════════════════════════════════════════════════════════════════════

    def _start_batch(self):
        if not self.image_paths:
            messagebox.showwarning("No images", "Add images first.")
            return
        if self.mask_rect is None or self.mask_rect[2] < MIN_RECT_PX or self.mask_rect[3] < MIN_RECT_PX:
            messagebox.showwarning("No mask", "Draw a box over the logo first.")
            return

        out_dir = None
        if self.out_mode.get() == "custom":
            out_dir = self.out_path_var.get().strip()
            if not out_dir:
                messagebox.showwarning("No output folder", "Select an output folder.")
                return
            os.makedirs(out_dir, exist_ok=True)

        if not self._confirm_lama():
            return

        suffix = self.suffix_var.get() or "_clean"
        self._run_batch(out_dir=out_dir, suffix=suffix, overwrite=False)

    def _start_replace(self):
        if not self.image_paths:
            messagebox.showwarning("No images", "Add images first.")
            return
        if self.mask_rect is None or self.mask_rect[2] < MIN_RECT_PX or self.mask_rect[3] < MIN_RECT_PX:
            messagebox.showwarning("No mask", "Draw a box over the logo first.")
            return

        n = len(self.image_paths)
        if not messagebox.askyesno(
                "Replace originals?",
                f"This will overwrite {n} original file{'s' if n != 1 else ''} in place.\n"
                "Make sure you have a backup. Continue?"):
            return

        if not self._confirm_lama():
            return

        self._run_batch(out_dir=None, suffix="", overwrite=True)

    def _confirm_lama(self) -> bool:
        """Returns False if LaMa is selected but not usable."""
        if self.method_var.get() != "lama":
            return True
        try:
            import simple_lama_inpainting  # noqa: F401
        except ImportError:
            messagebox.showerror(
                "LaMa not installed",
                "Run in your terminal:\n\n  pip install simple-lama-inpainting\n\n"
                "Then restart the app. Or switch to OpenCV TELEA method.")
            return False
        return True

    def _run_batch(self, out_dir, suffix, overwrite):
        expand = int(self.expand_var.get())
        method = self.method_var.get()

        self._work_queue = queue.Queue()
        self._cancel_event.clear()
        self.progress_bar.set(0)
        self.process_btn.configure(state="disabled")
        self.replace_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.status_lbl.configure(text="Starting…")

        t = threading.Thread(
            target=processor.process_batch,
            args=(list(self.image_paths), self.mask_rect, expand,
                  method, out_dir, suffix,
                  self._work_queue, self._cancel_event),
            kwargs={"overwrite": overwrite},
            daemon=True)
        t.start()
        self.after(100, self._poll_queue)

    def _poll_queue(self):
        q = self._work_queue
        try:
            while True:
                msg = q.get_nowait()
                if msg[0] == "progress":
                    _, done, total = msg
                    self.progress_bar.set(done / total)
                    self.status_lbl.configure(text=f"Processing {done} / {total}…")
                elif msg[0] == "error":
                    _, fname, err = msg
                    print(f"[ERROR] {fname}: {err}")  # log to console
                elif msg[0] == "file_done":
                    pass
                elif msg[0] == "done":
                    self._on_batch_done()
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _cancel_batch(self):
        self._cancel_event.set()
        self.status_lbl.configure(text="Cancelling…")

    def _on_batch_done(self):
        self.process_btn.configure(state="normal")
        self.replace_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        if self._cancel_event.is_set():
            self.status_lbl.configure(text="Cancelled.")
        else:
            n = len(self.image_paths)
            self.status_lbl.configure(text=f"Done! {n} image(s) processed.")
            messagebox.showinfo("Done", f"Finished processing {n} image(s).")
