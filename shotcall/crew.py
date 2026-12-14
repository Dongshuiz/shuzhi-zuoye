"""剧组常识：拍摄手法对应的器材、缺项检查。

「滑轨/轨道」「稳定器」「威亚」这些不是可选项，是拍法本身的一部分。
镜头里写了手法，就该自动带出器材；没带出来的，标成缺项。
"""

from __future__ import annotations

from .models import Project, Shot

# 手法关键词 → 需要的器材关键词（按资源名称匹配）
TECHNIQUE_RIGS: list[tuple[tuple[str, ...], str]] = [
    (("滑轨", "轨道", "推轨", "dolly"), "滑轨"),
    (("稳定器", "斯坦尼康", "云台"), "稳定器"),
    (("威亚", "吊威亚", "wire"), "威亚"),
    (("摇臂", "伸缩炮"), "摇臂"),
    (("航拍", "无人机", "drone"), "航拍"),
    (("手持",), ""),  # 手持不需要额外器材
]


def needed_rigs(shot: Shot) -> list[str]:
    """根据拍摄手法推断必须用到的器材（返回器材名称关键词）。"""
    text = f"{shot.technique} {shot.movement}".lower()
    out: list[str] = []
    for words, rig in TECHNIQUE_RIGS:
        if not rig:
            continue
        if any(w in text for w in words) and rig not in out:
            out.append(rig)
    return out


def equipment_view(project: Project, shot: Shot) -> tuple[list[str], list[str]]:
    """返回 (实际器材名, 缺项说明)。

    - 已填的器材原样保留；
    - 手法需要但没填的，补进去并算作"推断"；
    - 资源库里根本没有这件器材的，标成缺项（比如写了威亚但没建威亚资源）。
    """
    names: list[str] = []
    for rid in shot.equipment:
        r = project.resource(rid)
        names.append(r.name if r else rid)

    missing: list[str] = []
    library = {r.name: r for r in project.resources.values() if r.kind == "equipment"}
    for rig in needed_rigs(shot):
        matched = next((name for name in library if rig in name), None)
        if matched is None:
            missing.append(f"缺「{rig}」（手法：{shot.technique}）")
        elif matched not in names:
            names.append(matched)
    return names, missing


def missing_items(project: Project) -> list[tuple[Shot, str]]:
    """全片缺项扫描：哪些镜头的手法缺器材。"""
    out: list[tuple[Shot, str]] = []
    for shot in project.shots:
        _names, missing = equipment_view(project, shot)
        for item in missing:
            out.append((shot, item))
    return out
