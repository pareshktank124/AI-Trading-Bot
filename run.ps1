<#
 Ai Bot by Ritish Labs - launcher. Creates .venv (64-bit Python) on first run, installs requirements, starts the app.
 Usage:  powershell -ExecutionPolicy Bypass -File .\run.ps1 [-AutoStart]
#>
param([switch]$AutoStart)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
New-Item -ItemType Directory -Force -Path runtime | Out-Null

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { & py -3 -m venv .venv } else { & python -m venv .venv }
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$bits = & $python -c "import struct; print(struct.calcsize('P')*8)"
if ($bits -ne '64') { throw "64-bit Python is required (found $bits-bit). The MetaTrader5 package only ships 64-bit Windows wheels." }
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env'; Write-Host 'Created .env from .env.example (preview mode). Edit it to connect MT5 and DeepSeek.' }

$stamp = Join-Path '.venv' '.requirements.stamp'
if (-not (Test-Path $stamp) -or (Get-Item 'requirements.txt').LastWriteTime -gt (Get-Item $stamp).LastWriteTime) {
    & $python -m pip install --disable-pip-version-check -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
    New-Item -ItemType File -Force -Path $stamp | Out-Null
}
$argsList = @('-m', 'aibot.app'); if ($AutoStart) { $argsList += '--autostart' }
& $python @argsList
exit $LASTEXITCODE
