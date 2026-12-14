"""参考图：提示词 + 多平台绘图接口。

三层结构
--------
build_prompt()          分镜 → 提示词（含景别/光线/场地/道具/手法/器材）
Provider                统一接口：generate(prompt, out_path, reference=None)
  ├─ OpenAICompat        /images/generations（硅基流动、302.AI、各种网关）
  ├─ ArkSeedream        火山方舟即梦 Seedream（支持 image 传参考图，data URL）
  └─ DashScopeWanx      阿里云通义万相（异步任务，base_image_url 需公网地址）

没有 key 也能用：export_prompts() 导出 CSV/HTML，拿去即梦/Midjourney 里贴。
"""

from __future__ import annotations

import base64
import csv
import json
import mimetypes
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import crew
from .models import Project, Schedule, Shot

LIGHT_TEXT = {
    "day": "自然日光，天空通透",
    "night": "夜晚，室内暖光与窗外冷光对比",
    "golden": "黄昏侧逆光，金色光线",
    "": "自然光",
}

SIZE_TEXT = {
    "远景": "大远景，环境为主，人物很小",
    "全景": "全景，人物全身与环境关系清晰",
    "中景": "中景，人物膝盖以上",
    "近景": "近景，胸部以上",
    "特写": "特写，局部细节占满画面",
}

REF_HINT = "参考这张场地照片的空间结构、材质和色调，保持建筑结构不变，只调整光线与氛围。"

NEGATIVE = "文字, 水印, 字幕, 变形手指, 多余肢体, 低清晰度, 过曝"


# ------------------------------------------------------------------ 提示词

def build_prompt(project: Project, shot: Shot, has_reference: bool = False) -> str:
    location = project.resource(shot.location)
    loc_name = location.name if location else shot.location
    light = LIGHT_TEXT.get(shot.daylight, "自然光")
    size = SIZE_TEXT.get(shot.size, shot.size)
    cast = "、".join(project.resource(x).name if project.resource(x) else x for x in shot.cast)
    props = "、".join(project.resource(x).name if project.resource(x) else x for x in shot.props)
    rigs = "、".join(crew.equipment_view(project, shot)[0]) or "无特殊器材"

    parts = [
        "电影分镜参考图，写实摄影质感，35mm 镜头，电影级布光，浅景深。",
        f"景别：{size}。",
        f"画面：{shot.desc}。",
        f"场景：{loc_name}。",
        f"光线：{light}。",
    ]
    if cast:
        parts.append(f"人物：{cast}。")
    if props:
        parts.append(f"道具：{props}。")
    parts.append(f"机位与运动：{shot.technique}{('，' + shot.movement) if shot.movement else ''}（器材：{rigs}）。")
    if has_reference:
        parts.append(REF_HINT)
    parts.append("构图干净，无文字、无水印、无边框。")
    return "".join(parts)


# ------------------------------------------------------------------ 参考图

def reference_path(refs_dir: Path, project: Project, shot: Shot) -> Path | None:
    """场地参考图：refs/locations/<资源id>.* 或 <场地名>.*"""
    folders = [Path(refs_dir) / "locations", Path(refs_dir)]
    keys = [shot.location]
    res = project.resource(shot.location)
    if res:
        keys.append(res.name)
    for folder in folders:
        if not folder.exists():
            continue
        for key in keys:
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                candidate = folder / f"{key}{ext}"
                if candidate.exists():
                    return candidate
    return None


def _data_url(path: Path) -> str:
    mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


# ------------------------------------------------------------------ 接口

@dataclass
class GenConfig:
    provider: str = "openai"          # openai | ark | dashscope
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    size: str = "1024x1024"

    @property
    def ready(self) -> bool:
        if self.provider == "openai":
            return bool(self.api_key and self.model)
        return bool(self.api_key and self.model)


class Provider:
    def __init__(self, cfg: GenConfig):
        self.cfg = cfg

    def generate(self, prompt: str, out_path: Path, reference: Path | None = None) -> Path:
        raise NotImplementedError


class OpenAICompat(Provider):
    """OpenAI 兼容 /images/generations：硅基流动、302.AI、各类网关。"""

    def generate(self, prompt: str, out_path: Path, reference: Path | None = None) -> Path:
        base = self.cfg.base_url.rstrip("/") or "https://api.siliconflow.cn/v1"
        payload = {
            "model": self.cfg.model,
            "prompt": prompt,
            "n": 1,
            "size": self.cfg.size,
            "response_format": "b64_json",
        }
        data = _post_json(f"{base}/images/generations", payload, self.cfg.api_key)
        item = (data.get("data") or [{}])[0]
        if item.get("b64_json"):
            return _save_b64(item["b64_json"], out_path)
        if item.get("url"):
            return _download(item["url"], out_path)
        raise RuntimeError(f"接口没有返回图片：{str(data)[:200]}")


class ArkSeedream(Provider):
    """火山方舟 · 即梦 Seedream。支持 image 传参考图（data URL）。"""

    DEFAULT_BASE = "https://ark.cn-beijing.volces.com/api/v3"

    def generate(self, prompt: str, out_path: Path, reference: Path | None = None) -> Path:
        base = self.cfg.base_url.rstrip("/") or self.DEFAULT_BASE
        payload = {
            "model": self.cfg.model,
            "prompt": prompt,
            "size": "2K",
            "response_format": "b64_json",
            "watermark": False,
        }
        if reference and reference.exists():
            payload["image"] = _data_url(reference)
        data = _post_json(f"{base}/images/generations", payload, self.cfg.api_key)
        item = (data.get("data") or [{}])[0]
        if item.get("b64_json"):
            return _save_b64(item["b64_json"], out_path)
        if item.get("url"):
            return _download(item["url"], out_path)
        raise RuntimeError(f"方舟没有返回图片：{str(data)[:200]}")


class DashScopeWanx(Provider):
    """通义万相：提交异步任务 → 轮询。base_image_url 需要公网地址，
    本地参考图无法直接上传，这里会给出明确提示。"""

    DEFAULT_BASE = "https://dashscope.aliyuncs.com/api/v1"

    def generate(self, prompt: str, out_path: Path, reference: Path | None = None) -> Path:
        base = self.cfg.base_url.rstrip("/") or self.DEFAULT_BASE
        inp = {"prompt": prompt}
        if reference:
            raise RuntimeError(
                "通义万相的参考图需要公网可访问的 URL；本地照片请先用即梦 Seedream 接口，"
                "或把照片传到图床后把地址填进提示词。"
            )
        payload = {"model": self.cfg.model, "input": inp, "parameters": {"size": "1024*1024", "n": 1}}
        req = urllib.request.Request(
            f"{base}/services/aigc/text2image/image-synthesis",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg.api_key}",
                "X-DashScope-Async": "enable",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            created = json.loads(resp.read().decode("utf-8"))
        task_id = (created.get("output") or {}).get("task_id")
        if not task_id:
            raise RuntimeError(f"没拿到 task_id：{str(created)[:200]}")

        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(3)
            req = urllib.request.Request(
                f"{base}/tasks/{task_id}", headers={"Authorization": f"Bearer {self.cfg.api_key}"}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            out = state.get("output") or {}
            status = out.get("task_status")
            if status == "SUCCEEDED":
                results = out.get("results") or []
                if not results or not results[0].get("url"):
                    raise RuntimeError("任务成功但没有图片地址")
                return _download(results[0]["url"], out_path)
            if status in ("FAILED", "CANCELED", "UNKNOWN"):
                raise RuntimeError(f"任务失败：{out.get('message') or status}")
        raise RuntimeError("等待出图超时（180 秒）")


def make_provider(cfg: GenConfig) -> Provider:
    return {
        "ark": ArkSeedream,
        "dashscope": DashScopeWanx,
        "openai": OpenAICompat,
    }.get(cfg.provider, OpenAICompat)(cfg)


# ------------------------------------------------------------------ 工具

def _post_json(url: str, payload: dict, api_key: str) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _save_b64(b64: str, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(base64.b64decode(b64))
    return out_path


def _download(url: str, out_path: Path) -> Path:
    with urllib.request.urlopen(url, timeout=180) as resp:
        data = resp.read()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    return out_path


# ------------------------------------------------------------------ 导出

def export_prompts(project: Project, schedule: Schedule, out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    refs = out_dir / "refs"

    rows = []
    for day in schedule.days:
        for slot in day.slots:
            shot = slot.shot
            ref = reference_path(refs, project, shot)
            rows.append({
                "序号": len(rows) + 1,
                "日期": day.date.isoformat(),
                "时间": f"{slot.start:%H:%M}",
                "镜号": shot.id,
                "场次": shot.scene,
                "景别": shot.size,
                "手法": shot.technique,
                "画面": shot.desc,
                "场地": project.resource(shot.location).name if project.resource(shot.location) else shot.location,
                "器材": "、".join(crew.equipment_view(project, shot)[0]),
                "场地参考图": str(ref) if ref else "",
                "提示词": build_prompt(project, shot, has_reference=bool(ref)),
                "出图": str(refs / f"{shot.id}.png"),
            })

    csv_path = out_dir / "分镜提示词.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["镜号"])
        writer.writeheader()
        writer.writerows(rows)

    html_path = out_dir / "分镜提示词.html"
    cards = []
    for row in rows:
        img = refs / f"{row['镜号']}.png"
        img_tag = (f"<img src='refs/{row['镜号']}.png' alt='{row['镜号']}'>"
                   if img.exists() else "<div class='ph'>未出图</div>")
        ref_tag = (f"<p class='kv'>场地参考图：{Path(row['场地参考图']).name}</p>"
                   if row["场地参考图"] else "")
        cards.append(f"""
        <article class="card">
          <div class="pic">{img_tag}</div>
          <div class="meta">
            <h3>#{row['序号']}　{row['镜号']}　{row['景别']} / {row['手法']}</h3>
            <p class="desc">{row['画面']}</p>
            <p class="kv">场地：{row['场地']}　器材：{row['器材']}</p>
            {ref_tag}
            <p class="prompt">{row['提示词']}</p>
          </div>
        </article>""")

    html_path.write_text(
        f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>分镜参考图 · {project.title}</title>
<style>
 body{{font-family:-apple-system,"Microsoft YaHei",sans-serif;margin:26px;background:#f7f4ee;color:#1c1a17}}
 h1{{font-size:20px}} .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(430px,1fr));gap:16px;margin-top:16px}}
 .card{{background:#fff;border:1px solid #e5dfd3;border-radius:12px;overflow:hidden;display:flex;flex-direction:column}}
 .pic{{aspect-ratio:16/10;background:#efe9dd;display:grid;place-items:center}}
 .pic img{{width:100%;height:100%;object-fit:cover}}
 .ph{{color:#9a9184;font-size:12px}}
 .meta{{padding:10px 12px}} h3{{margin:0 0 4px;font-size:14px}}
 .desc{{margin:2px 0;font-size:13px}} .kv{{margin:2px 0;font-size:12px;color:#7c7469}}
 .prompt{{margin:8px 0 0;font-size:11.5px;color:#5c554c;background:#fbf8f2;padding:8px;border-radius:8px;line-height:1.5}}
</style></head><body>
<h1>{project.title} · 分镜参考图</h1>
<p style="color:#7c7469;font-size:12px">共 {len(rows)} 镜；负向提示：{NEGATIVE}</p>
<div class="grid">{''.join(cards)}</div>
</body></html>""",
        encoding="utf-8",
    )
    return csv_path, html_path
