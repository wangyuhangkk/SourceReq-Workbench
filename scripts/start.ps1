$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$py = $env:REQ_PYTHON
if (-not $py) {
  $candidates = @(
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "C:\Program Files\Python311\python.exe"
  )
  foreach ($c in $candidates) { if (Test-Path $c) { $py = $c; break } }
}
if (-not $py) { throw "未找到 Python 3.11，请先安装后再启动。" }

if (-not $env:REQ_LAUNCH_TOOL) { $env:REQ_LAUNCH_TOOL = "cursor" }
if (-not $env:REQ_LAUNCH_MODEL) { $env:REQ_LAUNCH_MODEL = "Grok 4.7" }

if (-not (Test-Path "$Root\backend\.venv\Scripts\python.exe")) {
  & $py -m venv "$Root\backend\.venv"
  & "$Root\backend\.venv\Scripts\python.exe" -m pip install -r "$Root\backend\requirements.txt"
}

$env:PYTHONPATH = "$Root\backend"
Start-Process -FilePath "$Root\backend\.venv\Scripts\python.exe" -ArgumentList "-m","uvicorn","app.main:app","--host","127.0.0.1","--port","8000" -WorkingDirectory "$Root\backend" -WindowStyle Hidden
Start-Process -FilePath "$Root\backend\.venv\Scripts\python.exe" -ArgumentList "-m","app.worker" -WorkingDirectory "$Root\backend" -WindowStyle Hidden

if (-not (Test-Path "$Root\frontend\node_modules")) {
  Set-Location "$Root\frontend"
  npm install
  Set-Location $Root
}
Start-Process -FilePath "npm" -ArgumentList "run","dev" -WorkingDirectory "$Root\frontend" -WindowStyle Hidden
Write-Output "工作台已启动：http://127.0.0.1:5173"
Write-Output "当前启动模型：$env:REQ_LAUNCH_TOOL / $env:REQ_LAUNCH_MODEL"
