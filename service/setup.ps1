# Makes the companion service's own Python 3.12 environment (service\.venv). Safe to run again. From anywhere:
#   powershell -ExecutionPolicy Bypass -File service\setup.ps1
# Close Neuro first: files of a running service cannot be replaced.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

function Assert-Ok([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        Write-Host "FAILED: $What (exit code $LASTEXITCODE)" -ForegroundColor Red
        exit 1
    }
}

$found = $false
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.12 -c 'import sys'
    $found = $LASTEXITCODE -eq 0
}
if (-not $found) {
    Write-Host 'FAILED: Python 3.12 was not found (py -3.12). Install it, for example: winget install Python.Python.3.12' -ForegroundColor Red
    exit 1
}

Push-Location $root  # config.toml and the model folder are relative to it
try {
    & py -3.12 -m venv (Join-Path $PSScriptRoot '.venv')
    Assert-Ok 'creating service\.venv'
    & $python -m pip install --disable-pip-version-check -q -U pip
    Assert-Ok 'updating pip'
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $PSScriptRoot 'requirements.txt')
    Assert-Ok 'installing service\requirements.txt'
    # The service imports most of these only when it needs them.
    & $python -c 'import core.companion_service, core.brain, core.tts, providers.gemini, google.genai, keyring, sqlite_vec'
    Assert-Ok 'importing the service'
    # Now, and not during your first message. About 90 MB, once.
    Write-Host 'Loading the memory model...'
    & $python -c 'from core.config import load_config; from core.memory import _default_load_embedder as load; m = load_config().memory; load(m.embedding_model, m.model_cache_dir)'
    Assert-Ok 'loading the memory model'
}
finally {
    Pop-Location
}
Write-Host 'service venv ready' -ForegroundColor Green
