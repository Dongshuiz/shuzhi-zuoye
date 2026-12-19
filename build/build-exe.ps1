# 打包成单文件 exe：powershell -ExecutionPolicy Bypass -File build\build-exe.ps1
# 产物：dist\ShotCall.exe（约 40 MB，不需要目标机器装 Python）
param(
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) {
        $Python = $cmd.Source
    } else {
        $Python = Join-Path $env:USERPROFILE ".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
    }
}
if (-not (Test-Path $Python)) {
    throw "找不到 Python，请安装 Python 3.10+ 或 DSH 桌面版，或用 -Python 指定路径"
}

$tools = Join-Path $root "build\tools"
if (-not (Test-Path (Join-Path $tools "PyInstaller"))) {
    Write-Host "==> 安装 PyInstaller 到 build\tools（只需一次）"
    & $Python -m pip install --target $tools --no-cache-dir --disable-pip-version-check pyinstaller openpyxl
}

$env:PYTHONPATH = $tools
Write-Host "==> 开始打包"
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name ShotCall `
    --runtime-tmpdir "." `
    --paths $root `
    --add-data "$root\data;data" `
    --collect-submodules openpyxl --collect-submodules docx --collect-submodules lxml `
    --collect-submodules pystray `
    --hidden-import PIL.Image --hidden-import PIL.ImageDraw --hidden-import PIL.ImageFont `
    --hidden-import PIL.ImageTk --hidden-import PIL.ImageOps `
    --hidden-import tkinter --hidden-import tkinter.ttk --hidden-import tkinter.filedialog `
    --hidden-import tkinter.messagebox --hidden-import tkinter.simpledialog --hidden-import tkinter.font `
    --hidden-import sqlite3 `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build\work") `
    --specpath (Join-Path $root "build") `
    (Join-Path $root "build\entry.py")

Write-Host ""
Write-Host "完成：$root\dist\ShotCall.exe"
Write-Host "把 exe 单独拷走就能用（首次运行会在旁边生成 data\ 和 out\）"
