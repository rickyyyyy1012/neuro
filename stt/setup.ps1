# Creates stt/.venv with Python 3.12 and installs the STT sidecar's dependencies.
# The main app (Python 3.15) is never touched. Run from anywhere:
#   powershell -ExecutionPolicy Bypass -File stt\setup.ps1
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $here ".venv"
$py = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "Creating $venv with Python 3.12 ..."
    & py -3.12 -m venv $venv
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Python 3.12 not found. Install it (winget install Python.Python.3.12) and re-run."
    }
}

& $py -m pip install --upgrade pip
& $py -m pip install -r (Join-Path $here "requirements.txt")
if ($LASTEXITCODE -ne 0) { Write-Error "pip install failed." }

# Protocol self-check: no model, no microphone.
$out = "QUIT" | & $py (Join-Path $here "stt_service.py") --fake 2>$null
if ($out -notmatch '"type": "ready"') { Write-Error "Sidecar self-check failed: $out" }

Write-Host ""
Write-Host "STT sidecar ready: $py"
Write-Host "The first real run downloads the faster-whisper model (base.en, ~150 MB) once."
