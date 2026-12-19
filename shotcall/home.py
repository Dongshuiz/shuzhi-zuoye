"""首页：以 v1 EX 地图生成图为整张底图，只叠加标题、模块标签和点击区域。"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageOps, ImageTk

BG = "#efeee9"
CARD = "#fffdf6"
INK = "#1b2535"
MUTED = "#647082"
LINE = "#c9c6bc"
ACCENT = "#2e53c9"
ACCENT_SOFT = "#dce7ff"
FAMILY = "Microsoft YaHei UI"
DISPLAY = "ZCOOL KuaiLe"
SIGNATURE = "Caveat"
BG_FILE = "home-bg-ex.jpg"

# key, 编号, 中文名, 副标题, 徽章中心 x/y, 标签顶部 y
# 编号按画面上到下排列，并尽量和徽章图标语义对应。
MODULES = [
    ("agent", "01", "智能体", "拆分 · 排程 · 清单 · 提醒", 0.605, 0.280, 0.245),
    ("schedule", "02", "拍摄排程", "场次 · 档期 · 拍摄顺序", 0.720, 0.370, 0.360),
    ("workbench", "03", "个人事务协同", "自然语言 · CSP 排程 · 材料清单", 0.610, 0.530, 0.440),
    ("agenda", "04", "编导日程", "通告 · 个人事项 · 冲突", 0.730, 0.540, 0.590),
]


class HomeFrame(tk.Frame):
    def __init__(self, master: tk.Misc, app):
        super().__init__(master, bg=BG)
        self.app = app
        self.s = max(1.0, float(getattr(app, "scale", 1.0)))
        self._bg_orig: Image.Image | None = self._load_background()
        self._bg_photo: ImageTk.PhotoImage | None = None
        self._hotspots: list[tuple[str, int, int, int, int]] = []
        self._hover_key: str | None = None
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Motion>", self._on_motion)

    def _load_background(self) -> Image.Image | None:
        candidates = [
            self.app.data_dir / BG_FILE,
            Path(__file__).resolve().parent.parent / "data" / BG_FILE,
            Path(getattr(sys, "_MEIPASS", "")) / "data" / BG_FILE,
        ]
        for path in candidates:
            try:
                if path.exists():
                    return Image.open(path).convert("RGB")
            except Exception:
                continue
        return None

    def _on_resize(self, event) -> None:
        if event.width > 50 and event.height > 50:
            self._layout(event.width, event.height)

    def _layout(self, w: int, h: int) -> None:
        self.canvas.delete("bg")
        self.canvas.delete("overlay")
        self._hotspots.clear()
        if self._bg_orig is not None:
            image = ImageOps.fit(self._bg_orig, (w, h), method=Image.LANCZOS)
            self._bg_photo = ImageTk.PhotoImage(image)
            self.canvas.create_image(0, 0, anchor="nw", image=self._bg_photo, tags=("bg",))
        else:
            self.canvas.create_rectangle(0, 0, w, h, fill=BG, outline="", tags=("bg",))

        s = self.s
        hx = int(w * 0.035)
        hy = int(h * 0.02)
        self.canvas.create_text(hx, hy, text="SHOTCALL / EX MAP", anchor="nw",
                                fill=MUTED, font=("Consolas", 8), tags=("overlay",))
        title = self.canvas.create_text(
            hx, hy + int(18 * s), text="Keep Rolling,\nDon't Stop.", anchor="nw",
            fill=ACCENT, font=(SIGNATURE, 32, "bold"), tags=("overlay",))
        bbox = self.canvas.bbox(title) or (0, 0, 0, 0)
        sub_y = bbox[3] + int(4 * s)
        self.canvas.create_text(
            hx, sub_y, text="把片场和日程，放进同一张地图。", anchor="nw",
            fill=INK, font=(DISPLAY, 14), tags=("overlay",))

        # Small module labels in the clean right margin; the generated badges stay untouched.
        lx = int(w * 0.787)
        lw = int(w * 0.177)
        lh = int(h * 0.070)
        for key, code, name, desc, bxn, byn, lyn in MODULES:
            x = lx
            y = int(h * lyn)
            cx, cy = int(w * bxn), int(h * byn)
            self._hotspots.append((key, x, y, x + lw, y + lh))
            # A short route line from the label to its badge makes the pairing explicit.
            start_x = cx + int(w * 0.050)
            start_y = cy
            if key == "workbench":
                # Route around the book badge so the line does not cross another module.
                start_x = cx + int(w * 0.050)
                start_y = cy - int(h * 0.075)
            self.canvas.create_line(start_x, start_y, x - int(10 * s), y + lh // 2,
                                    fill=ACCENT, width=max(1, int(2 * s)), dash=(5, 4),
                                    tags=("overlay",))
            self.canvas.create_oval(start_x - int(4 * s), start_y - int(4 * s),
                                    start_x + int(4 * s), start_y + int(4 * s),
                                    fill=ACCENT, outline=CARD, tags=("overlay",))
            self.canvas.create_rectangle(x, y, x + lw, y + lh, fill=CARD, outline=LINE,
                                         width=1, tags=("overlay",))
            top = y + int(lh * 0.27)
            self.canvas.create_rectangle(x, y, x + lw, top, fill=INK, outline=INK,
                                         tags=("overlay",))
            self.canvas.create_text(x + int(lw * 0.045), y + int(lh * 0.135),
                                    text="OPERATION", anchor="w", fill="#fffdf6",
                                    font=("Consolas", 7), tags=("overlay",))
            self.canvas.create_text(x + int(lw * 0.045), y + int(lh * 0.43),
                                    text=code, anchor="w", fill=ACCENT,
                                    font=("Consolas", 9), tags=("overlay",))
            self.canvas.create_text(x + int(lw * 0.16), y + int(lh * 0.43),
                                    text=name, anchor="w", fill=INK,
                                    font=(DISPLAY, 14, "bold"), tags=("overlay",))
            self.canvas.create_text(x + int(lw * 0.16), y + int(lh * 0.72),
                                    text=desc, anchor="w", fill=MUTED,
                                    font=(FAMILY, 8), tags=("overlay",))

        # Badge click zones. The generated image itself is the artwork; this only adds hit areas.
        for key, code, name, desc, bxn, byn, lyn in MODULES:
            cx, cy = int(w * bxn), int(h * byn)
            rx, ry = int(w * 0.070), int(h * 0.105)
            self._hotspots.append((key, cx - rx, cy - ry, cx + rx, cy + ry))

    def _key_at(self, x: int, y: int) -> str | None:
        for key, x1, y1, x2, y2 in reversed(self._hotspots):
            if x1 <= x <= x2 and y1 <= y <= y2:
                return key
        return None

    def _on_click(self, event) -> None:
        key = self._key_at(event.x, event.y)
        if key:
            self.app.enter_workspace(key)

    def _on_motion(self, event) -> None:
        key = self._key_at(event.x, event.y)
        if key != self._hover_key:
            self._hover_key = key
            try:
                self.canvas.configure(cursor="hand2" if key else "")
            except tk.TclError:
                pass
