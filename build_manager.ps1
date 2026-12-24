# 在项目根目录生成 Windows 图形控制台。
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "请先安装项目依赖并创建 .venv。"
}
& $python -m pip install pyinstaller
if ($LASTEXITCODE -ne 0) { throw "安装打包工具失败。" }
& $python -m PyInstaller --noconfirm --onefile --windowed --name SupplyOpsManager --distpath . --workpath tmp/manager_build --specpath tmp/manager_build manage_system.py
if ($LASTEXITCODE -ne 0) { throw "控制台打包失败。" }
Write-Host "已生成 SupplyOpsManager.exe，请与项目文件放在同一目录。"
