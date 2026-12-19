"""Shared window placement helpers."""

from __future__ import annotations

import tkinter as tk


def dialog_brand(
    win: tk.Toplevel,
    section: str,
    *,
    bg: str = "#fffdf6",
    accent: str = "#2e53c9",
    muted: str = "#647082",
    family: str = "Microsoft YaHei UI",
) -> None:
    """Small consistent brand strip for editor/dialog windows."""
    tk.Frame(win, bg=accent, height=3).pack(fill="x")
    row = tk.Frame(win, bg=bg)
    row.pack(fill="x", padx=18, pady=(8, 0))
    tk.Label(row, text="SHOTCALL", bg=bg, fg=accent, font=(family, 8, "bold")).pack(side="left")
    tk.Label(row, text="/ " + section, bg=bg, fg=muted, font=(family, 8)).pack(side="left", padx=(6, 0))


def center_window(win: tk.Toplevel, width: int | None = None, height: int | None = None) -> None:
    """Place a dialog in the middle of the screen once.

    The window remains a normal Toplevel, so the user can drag it freely
    afterwards. Call this after the dialog's widgets have been created.
    """
    win.update_idletasks()
    if width is None:
        width = win.winfo_reqwidth()
    if height is None:
        height = win.winfo_reqheight()
    width = int(width)
    height = int(height)
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    x = max(0, (sw - width) // 2)
    y = max(0, (sh - height) // 2)
    win.geometry(f"{width}x{height}+{x}+{y}")
