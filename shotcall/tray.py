"""Windows 系统托盘：关闭主窗口后继续运行，托盘菜单可恢复/检查提醒/退出。"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont


def _icon_image():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(46, 83, 201, 255))
    try:
        font = ImageFont.truetype("segoeui.ttf", 38)
    except Exception:
        font = ImageFont.load_default()
    text = "S"
    try:
        box = d.textbbox((0, 0), text, font=font)
        d.text((32 - (box[2] - box[0]) / 2, 28 - (box[3] - box[1]) / 2), text,
               font=font, fill=(255, 255, 255, 255))
    except Exception:
        d.text((22, 14), text, fill=(255, 255, 255, 255))
    return img


def start(app) -> bool:
    """创建托盘图标。回调只往 app._tray_queue 放动作，由 Tk 主线程处理。"""
    try:
        import pystray
    except Exception:
        return False
    try:
        menu = pystray.Menu(
            pystray.MenuItem("打开 ShotCall", lambda icon, item: app._tray_queue.put("show"), default=True),
            pystray.MenuItem("检查提醒", lambda icon, item: app._tray_queue.put("check")),
            pystray.MenuItem("提醒位置 / 设置", lambda icon, item: app._tray_queue.put("settings")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 ShotCall", lambda icon, item: app._tray_queue.put("quit")),
        )
        icon = pystray.Icon("shotcall", _icon_image(), "ShotCall · 提醒继续运行", menu)
        icon.run_detached()
        app.tray_icon = icon
        app.tray_available = True
        return True
    except Exception:
        app.tray_available = False
        return False
