"""ShotCall 网页版：本地起一个服务，浏览器里点着用。

零依赖（Python 标准库 + openpyxl 可选），不联网也能跑。
启动：python -m shotcall.webapp   或双击 start-web.cmd
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import agent_loop, call_sheet, importer, reflow
from .scheduler import explain, schedule
from .store import load_project
from .weather import load_weather

# 打包成 exe 后：静态资源在临时解包目录，data/out 放在 exe 旁边（可写、可改）
if getattr(sys, "frozen", False):
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    APP_DIR = Path(sys.executable).resolve().parent
    WEB = BUNDLE / "web"
    DATA = APP_DIR / "data"
    OUT = APP_DIR / "out"
    if not DATA.exists() and (BUNDLE / "data").exists():
        shutil.copytree(BUNDLE / "data", DATA)
else:
    ROOT = Path(__file__).resolve().parent.parent
    WEB = ROOT / "web"
    OUT = ROOT / "out"
    DATA = ROOT / "data"

WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
CONFIG = (APP_DIR if getattr(sys, "frozen", False) else ROOT) / "config.json"
DEFAULT_CFG = {
    "mode": "demo",          # demo | model
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "api_key": "",
}
KIND_NAME = {"location": "场地", "cast": "演员", "prop": "道具", "equipment": "器材"}


# ------------------------------------------------------------------ 数据

def _weather(project):
    return load_weather(
        project.lat,
        project.lon,
        project.start_date,
        project.start_date + timedelta(days=9),
        DATA / "weather_cache.json",
        offline=True,
    )


def _res_name(project, rid):
    r = project.resource(rid)
    return r.name if r else rid


def _resources(project):
    groups = {}
    for res in project.resources.values():
        if res.windows:
            parts = []
            for w in res.windows:
                if w.start.date() == w.end.date():
                    parts.append(f"{w.start:%m-%d} {w.start:%H:%M}–{w.end:%H:%M}")
                else:
                    parts.append(f"{w.start:%m-%d} {w.start:%H:%M}–{w.end:%m-%d} {w.end:%H:%M}")
            spans = "、".join(parts)
        else:
            spans = "全程"
        groups.setdefault(res.kind, []).append({"id": res.id, "name": res.name, "spans": spans, "note": res.note})
    order = ["location", "cast", "prop", "equipment"]
    return [
        {"kind": k, "label": KIND_NAME[k], "items": sorted(groups.get(k, []), key=lambda x: x["id"])}
        for k in order
        if groups.get(k)
    ]


def _payload(project, sched, weather):
    days = []
    for d in sched.days:
        if not d.slots:
            continue
        w = weather.get(d.date.isoformat())
        locs = []
        for s in d.slots:
            name = _res_name(project, s.location)
            if name not in locs:
                locs.append(name)
        days.append(
            {
                "date": d.date.isoformat(),
                "weekday": WEEKDAY[d.date.weekday()],
                "short": f"{d.date:%m-%d}",
                "minutes": d.total_min,
                "notes": d.notes,
                "weather": w.brief() if w else "",
                "rain": bool(w and w.is_bad),
                "locations": locs,
                "slots": [
                    {
                        "order": s.order,
                        "id": s.shot.id,
                        "scene": s.shot.scene,
                        "size": s.shot.size,
                        "technique": s.shot.technique,
                        "desc": s.shot.desc,
                        "start": s.start.strftime("%H:%M"),
                        "end": s.end.strftime("%H:%M"),
                        "dur": s.shot.duration_min,
                        "cast": [_res_name(project, x) for x in s.shot.cast],
                        "props": [_res_name(project, x) for x in s.shot.props],
                        "equip": [_res_name(project, x) for x in s.shot.equipment],
                    }
                    for s in d.slots
                ],
            }
        )
    return {
        "title": project.title,
        "summary": project.summary(),
        "days": days,
        "unscheduled": [
            {"id": s.id, "size": s.size, "technique": s.technique, "desc": s.desc, "why": why}
            for s, why in sched.unscheduled
        ],
        "objective": sched.objective,
        "resources": _resources(project),
        "prefs": {
            "day": f"{project.prefs.day_start}–{project.prefs.day_end}",
            "lunch": f"{project.prefs.lunch_start}–{project.prefs.lunch_end}",
            "max_shots": project.prefs.max_shots_per_day,
            "buffer": project.prefs.buffer_min,
        },
        "weather": {
            k: {"text": w.text, "rain": w.rain_prob, "bad": w.is_bad}
            for k, w in sorted(weather.items())
        },
    }


def load_cfg() -> dict:
    cfg = dict(DEFAULT_CFG)
    if CONFIG.exists():
        try:
            cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


def save_cfg(cfg: dict) -> None:
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


# 待确认的导入：token → 解析结果
_PENDING: dict = {}


# 进程内状态：改期后的结果要能延续到下一次请求（重新排程才回到初始方案）
_STATE: dict = {}


def _reset(strategy: str = "csp"):
    project = load_project(DATA)
    weather = _weather(project)
    _STATE.clear()
    _STATE.update(
        project=project,
        weather=weather,
        schedule=schedule(project, strategy=strategy, weather=weather),
        strategy=strategy,
    )


def _current(strategy: str | None = None):
    if not _STATE:
        _reset(strategy or "csp")
    elif strategy and strategy != _STATE["strategy"]:
        _reset(strategy)
    return _STATE["project"], _STATE["weather"], _STATE["schedule"]


def _set_schedule(sched) -> None:
    _STATE["schedule"] = sched


# ------------------------------------------------------------------ HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "ShotCall/1.0"

    def log_message(self, fmt, *args):  # 安静一点
        pass

    # ---- 工具 ----
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload, code: int = 200):
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _static(self, rel: str):
        path = (WEB / rel).resolve()
        if not str(path).startswith(str(WEB.resolve())) or not path.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        if path.suffix in (".js", ".css"):
            ctype += "; charset=utf-8"
        self._send(200, path.read_bytes(), ctype)

    def _file(self, name: str):
        path = (OUT / name).resolve()
        if not str(path).startswith(str(OUT.resolve())) or not path.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self._send(200, path.read_bytes(), ctype)

    # ---- 路由 ----
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(unquote(path[len("/static/"):]))
        if path == "/api/state":
            project, weather, sched = _current()
            return self._json({"ok": True, "data": _payload(project, sched, weather)})
        if path == "/api/settings":
            cfg = load_cfg()
            return self._json({"ok": True, "settings": {**cfg, "api_key": "", "has_key": bool(cfg.get("api_key"))}})
        if path == "/api/template":
            data = importer.build_template()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%E5%88%86%E9%95%9C%E8%A1%A8-%E6%A8%A1%E6%9D%BF.xlsx")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/files/"):
            return self._file(unquote(path[len("/files/"):]))
        if path == "/api/explain":
            project, weather, sched = _current()
            return self._json({"ok": True, "text": explain(project, sched)})
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception:
            return self._json({"ok": False, "error": "请求格式错误"}, 400)

        try:
            if path == "/api/schedule":
                _reset(body.get("strategy", "csp"))
                project, weather, sched = _current()
                return self._json({"ok": True, "data": _payload(project, sched, weather), "diff": []})

            if path == "/api/rain":
                project, weather, sched = _current()
                target = date.fromisoformat(body["date"])
                new, changes = reflow.rain_day(project, sched, target)
                _set_schedule(new)
                return self._json(
                    {"ok": True, "data": _payload(project, new, weather), "diff": changes, "message": f"{target:%m-%d} 雨天改期"}
                )

            if path == "/api/delay":
                project, weather, sched = _current()
                target = date.fromisoformat(body["date"])
                minutes = int(body.get("minutes", 120))
                new, changes = reflow.delay_day(project, sched, target, minutes)
                _set_schedule(new)
                return self._json(
                    {"ok": True, "data": _payload(project, new, weather), "diff": changes, "message": f"{target:%m-%d} 推迟 {minutes} 分钟"}
                )

            if path == "/api/settings":
                cfg = load_cfg()
                for key in ("mode", "base_url", "model"):
                    if key in body:
                        cfg[key] = str(body[key])
                if body.get("api_key"):
                    cfg["api_key"] = str(body["api_key"])
                if body.get("clear_key"):
                    cfg["api_key"] = ""
                save_cfg(cfg)
                return self._json({"ok": True, "settings": {**cfg, "api_key": "", "has_key": bool(cfg.get("api_key"))}})

            if path == "/api/import/preview":
                name = str(body.get("name", "upload.xlsx"))
                kind = str(body.get("kind", "shots"))
                raw = base64.b64decode(body.get("data", ""))
                parsed = (
                    importer.parse_resource_upload(name, raw)
                    if kind == "resources"
                    else importer.parse_upload(name, raw)
                )
                token = f"imp-{len(_PENDING) + 1}-{abs(hash(name)) % 10000}"
                _PENDING[token] = {"parsed": parsed, "name": name, "kind": kind}
                preview = parsed.rows[:5]
                return self._json({
                    "ok": True,
                    "token": token,
                    "kind": parsed.kind,
                    "summary": parsed.summary(),
                    "mapping": parsed.mapping,
                    "rows": preview,
                    "total": len(parsed.rows),
                    "warnings": parsed.warnings,
                })

            if path == "/api/import/apply":
                token = str(body.get("token", ""))
                item = _PENDING.get(token)
                if not item:
                    return self._json({"ok": False, "error": "预览已过期，请重新选择文件"}, 400)
                if item["kind"] == "resources":
                    info = importer.apply_resources(item["parsed"], DATA)
                    msg = f"已更新 {info['updated']} 条档期"
                else:
                    info = importer.apply_shots(item["parsed"], DATA, title=str(body.get("title", "")).strip())
                    msg = f"已导入 {info['scenes']} 场 / {info['shots']} 镜"
                _PENDING.pop(token, None)
                _reset()
                project, weather, sched = _current()
                return self._json({"ok": True, "message": msg, "data": _payload(project, sched, weather)})

            if path == "/api/chat":
                message = str(body.get("message", "")).strip()
                if not message:
                    return self._json({"ok": False, "error": "说点什么"}, 400)
                cfg = load_cfg()
                if cfg.get("mode") == "model":
                    if not cfg.get("api_key"):
                        return self._json({"ok": False, "error": "模型模式需要先在设置里填 API key"}, 400)
                    provider = agent_loop.OpenAICompat(cfg["base_url"], cfg["api_key"], cfg["model"])
                else:
                    provider = agent_loop.DemoProvider(message)
                result = agent_loop.run(message, DATA, provider)
                session = result["session"]
                _STATE.clear()
                _STATE.update(project=session.project, weather=session.weather,
                              schedule=session.schedule, strategy="csp")
                payload = _payload(session.project, session.schedule, session.weather)
                return self._json({
                    "ok": True,
                    "events": result["events"],
                    "final": result["final"],
                    "data": payload,
                    "mode": cfg.get("mode"),
                })

            if path == "/api/export":
                project, weather, sched = _current()
                OUT.mkdir(parents=True, exist_ok=True)
                files = []
                try:
                    files.append(call_sheet.to_excel(project, sched, OUT / "拍摄通告.xlsx"))
                except ImportError:
                    files.append(call_sheet.to_csv(project, sched, OUT / "拍摄通告.csv"))
                files.append(call_sheet.to_html(project, sched, OUT / "拍摄通告.html"))
                return self._json(
                    {"ok": True, "files": [{"name": f.name, "url": "/files/" + f.name} for f in files]}
                )
        except KeyError as exc:
            return self._json({"ok": False, "error": f"缺少参数：{exc}"}, 400)
        except Exception as exc:  # 别把界面搞挂
            return self._json({"ok": False, "error": str(exc)}, 500)

        self._send(404, b"not found", "text/plain; charset=utf-8")


BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _log_launch(msg: str) -> None:
    try:
        base = APP_DIR if getattr(sys, "frozen", False) else ROOT
        with (base / "launch.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def open_app_window(url: str) -> bool:
    """打开界面窗口。逐级回退，任何一步成功就返回 True。

    1. Edge/Chrome 的应用窗口（独立 profile，避开"用户已开浏览器"导致的静默退出）
    2. 系统默认浏览器（ShellExecute）
    3. cmd start
    """
    base = APP_DIR if getattr(sys, "frozen", False) else ROOT
    profile = base / "browser-data"
    for exe in BROWSER_CANDIDATES:
        if not os.path.exists(exe):
            continue
        try:
            proc = subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run"])
            _log_launch(f"app-mode pid={proc.pid} exe={exe}")
            return True
        except Exception as exc:
            _log_launch(f"app-mode failed: {exe}: {exc}")

    try:
        os.startfile(url)  # type: ignore[attr-defined]
        _log_launch("os.startfile ok")
        return True
    except Exception as exc:
        _log_launch(f"os.startfile failed: {exc}")

    try:
        if webbrowser.open(url):
            _log_launch("webbrowser ok")
            return True
    except Exception as exc:
        _log_launch(f"webbrowser failed: {exc}")

    try:
        subprocess.Popen(f'start "" "{url}"', shell=True)
        _log_launch("cmd start ok")
        return True
    except Exception as exc:
        _log_launch(f"cmd start failed: {exc}")
        return False

def serve(port: int = 8765, open_browser: bool = True) -> None:
    url = f"http://127.0.0.1:{port}/"
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        # 端口已被占用：多半是已经开着一个，直接开窗口，不再报错
        print(f"端口 {port} 已被占用，直接用现有窗口：{url}")
        if open_browser and not open_app_window(url):
            print(f"没找到可用浏览器，请手动打开：{url}")
        return
    print(f"ShotCall 已启动：{url}")
    print(f"数据目录：{DATA}")
    print(f"如果没有自动弹出窗口，请手动在浏览器打开：{url}")
    print("按 Ctrl+C 停止。")
    if open_browser:
        def _launch():
            try:
                ok = open_app_window(url)
                _log_launch(f"open result={ok} url={url}")
            except Exception as exc:
                _log_launch(f"open crashed: {exc!r}")

        threading.Timer(0.6, _launch).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="ShotCall 网页版")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data", default="", help="项目数据目录（默认用同目录的 data）")
    parser.add_argument("--out", default="", help="导出目录（默认用同目录的 out）")
    args = parser.parse_args(argv)
    if args.data:
        globals()["DATA"] = Path(args.data)
    if args.out:
        globals()["OUT"] = Path(args.out)
    serve(args.port, not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
