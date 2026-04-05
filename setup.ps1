# setup.ps1
# Bootstraps the environment for seekr.py, run it once before you use seekr

$venvPath = Join-Path $PSScriptRoot ".venv"

Write-Host "=== Setting up Python virtual environment ==="

# 1. Create venv if missing or stale (baked paths don't match current location)
$needsCreate = $false
if (-not (Test-Path $venvPath)) {
    $needsCreate = $true
} else {
    $cfg = Join-Path $venvPath "pyvenv.cfg"
    if (Test-Path $cfg) {
        $content = Get-Content $cfg -Raw
        if ($content -notmatch [regex]::Escape($PSScriptRoot)) {
            Write-Host "Existing venv was created for a different location. Recreating..."
            Remove-Item $venvPath -Recurse -Force
            $needsCreate = $true
        }
    }
}

if ($needsCreate) {
    Write-Host "Creating virtual environment..."
    python -m venv $venvPath
} else {
    Write-Host "Virtual environment OK."
}

# 2. Activate venv
$activate = Join-Path $venvPath "Scripts\Activate.ps1"
if (Test-Path $activate) {
    Write-Host "Activating virtual environment..."
    & $activate
} else {
    Write-Error "Could not find activation script at $activate"
    exit 1
}

# 3. Install dependencies
Write-Host "Installing dependencies..."
$deps = @(
    "rapidfuzz",
    "pyrekordbox",
    "rich",
    "tinytag",
    "sqlcipher3-wheels",
    "numpy"
)
pip install $deps -q

# 4. Create INPUT/OUTPUT folders
$inputDir = Join-Path $PSScriptRoot "INPUT"
$outputDir = Join-Path $PSScriptRoot "OUTPUT"
if (-not (Test-Path $inputDir))  { New-Item $inputDir  -ItemType Directory | Out-Null }
if (-not (Test-Path $outputDir)) { New-Item $outputDir -ItemType Directory | Out-Null }

# 5. Confirm
Write-Host ""
Write-Host "Installed: $($deps -join ', ')"
Write-Host "=== Environment ready. You can now run seekr.py ==="
