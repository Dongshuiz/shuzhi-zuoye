"""用 GitHub REST API 提交仓库内容（不依赖 git）。

用法（token 从环境变量读，不写进文件）：
    set GITHUB_TOKEN=github_pat_xxx
    python deploy_github.py --repo 数智作业 --message "v1 ..." [--dry-run]

流程：列出文件 → 逐个建 blob → 建 tree → 建 commit → 更新/创建分支引用。
空仓库（没有 commit）时自动创建 refs/heads/main。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

API = "https://api.github.com"

SKIP_DIRS = {
    ".git", "__pycache__", "out", "dist", "projects", "node_modules",
    ".pytest_cache", ".vscode", ".idea", "build/work", "build/tools", "agent",
    "docs/art",
}
SKIP_NAMES = {"config.json", ".env", "Thumbs.db", ".DS_Store", "成果审查报告.md"}
SKIP_SUFFIX = {".pyc", ".bak", ".log", ".exe"}
SKIP_PREFIX = ("_MEI", "browser-data")


def should_skip(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    parts = rel.parts
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return True
    if rel.as_posix() in SKIP_DIRS:
        return True
    if path.name in SKIP_NAMES:
        return True
    if path.suffix.lower() in SKIP_SUFFIX:
        return True
    if any(part.startswith(SKIP_PREFIX) for part in parts):
        return True
    return False


def collect(root: Path) -> list[Path]:
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_dir() or should_skip(path, root):
            continue
        files.append(path)
    return files


def request(method: str, url: str, token: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "shotcall-deploy",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"{method} {url} -> {exc.code}: {detail}") from exc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, help="仓库名")
    parser.add_argument("--owner", default="", help="默认取当前登录用户")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--message", default="v1 初始提交")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--description", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--create", action="store_true", help="仓库不存在时自动创建（需要 token 有建仓权限）")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token and not args.dry_run:
        print("缺少环境变量 GITHUB_TOKEN", file=sys.stderr)
        return 2

    root = Path(args.root)
    files = collect(root)
    total = sum(f.stat().st_size for f in files)
    print(f"待提交 {len(files)} 个文件，{total / 1024:.1f} KB")
    for f in files[:200]:
        print("  ", f.relative_to(root).as_posix())
    if len(files) > 200:
        print(f"  …… 其余 {len(files) - 200} 个")
    if args.dry_run:
        return 0

    me = request("GET", f"{API}/user", token)
    owner = args.owner or me["login"]
    print(f"账号：{me['login']}")

    repo_url = f"{API}/repos/{quote(owner)}/{quote(args.repo)}"
    try:
        repo = request("GET", repo_url, token)
    except RuntimeError as exc:
        if "404" in str(exc) and args.create:
            repo = request("POST", f"{API}/user/repos", token, {
                "name": args.repo,
                "description": args.description or "ShotCall 拍摄排程工作台",
                "private": False,
                "auto_init": False,
            })
            print(f"已创建仓库：{repo['html_url']}")
        else:
            raise
    print(f"仓库：{repo['html_url']}（默认分支 {repo.get('default_branch')}）")

    # 1) blobs
    tree_items = []
    for i, path in enumerate(files, start=1):
        content = base64.b64encode(path.read_bytes()).decode("ascii")
        blob = request("POST", f"{repo_url}/git/blobs", token, {"content": content, "encoding": "base64"})
        tree_items.append({
            "path": path.relative_to(root).as_posix(),
            "mode": "100644",
            "type": "blob",
            "sha": blob["sha"],
        })
        if i % 10 == 0 or i == len(files):
            print(f"  上传 {i}/{len(files)}")

    # 2) tree
    tree = request("POST", f"{repo_url}/git/trees", token, {"tree": tree_items})
    print(f"tree: {tree['sha'][:8]}")

    # 3) parent（非空仓库时接在最新提交后）
    parents = []
    parent_sha = ""
    try:
        ref = request("GET", f"{repo_url}/git/ref/heads/{args.branch}", token)
        parent_sha = ref["object"]["sha"]
        parents = [parent_sha]
    except RuntimeError:
        pass

    # 4) commit
    commit = request("POST", f"{repo_url}/git/commits", token, {
        "message": args.message,
        "tree": tree["sha"],
        "parents": parents,
    })
    print(f"commit: {commit['sha'][:8]}  {args.message}")

    # 5) 更新或创建分支
    if parent_sha:
        request("PATCH", f"{repo_url}/git/refs/heads/{args.branch}", token, {"sha": commit["sha"], "force": False})
    else:
        request("POST", f"{repo_url}/git/refs", token, {"ref": f"refs/heads/{args.branch}", "sha": commit["sha"]})

    print(f"完成：{repo['html_url']}/commit/{commit['sha']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
