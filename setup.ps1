# setup.ps1
# seekr installer - prereq checks, install to ~/seekr, desktop shortcut

# --- phase 1: prereq checks -----------------------------------------

Write-Host "=== seekr setup ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "checking prerequisites..."

# 1a. PowerShell version
$psVer = $PSVersionTable.PSVersion
if ($psVer.Major -ge 5) {
    Write-Host "  PowerShell $psVer" -NoNewline; Write-Host "      [ok]" -ForegroundColor Green
} else {
    Write-Host "  PowerShell $psVer" -NoNewline; Write-Host "      [x]" -ForegroundColor Red
    Write-Host "  upgrade: winget install Microsoft.PowerShell" -ForegroundColor Yellow
    exit 1
}

# 1b. Python 3 (catches Windows Store stub)
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
$pythonOk = $false
if ($pythonCmd) {
    $pyOut = (python --version 2>&1) | Out-String
    if ($pyOut -match 'Python 3\.(\d+)') {
        $pythonOk = $true
        Write-Host "  $($pyOut.Trim())" -NoNewline; Write-Host "      [ok]" -ForegroundColor Green
    }
}
if (-not $pythonOk) {
    Write-Host "  Python 3" -NoNewline; Write-Host "              [x]" -ForegroundColor Red
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "  install: winget install Python.Python.3.12" -ForegroundColor Yellow
    } else {
        Write-Host "  install from https://python.org/downloads" -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "  close and re-open PowerShell after installing, then run setup again." -ForegroundColor Yellow
    exit 1
}

# 1c. pip
$pipOut = (python -m pip --version 2>&1) | Out-String
if ($pipOut -match 'pip (\d+\.\d+)') {
    Write-Host "  pip $($Matches[1])" -NoNewline; Write-Host "              [ok]" -ForegroundColor Green
} else {
    Write-Host "  pip" -NoNewline; Write-Host "                    [x]" -ForegroundColor Red
    Write-Host "  fix: python -m ensurepip --default-pip" -ForegroundColor Yellow
    exit 1
}

Write-Host ""

# --- phase 2: install directory --------------------------------------

$defaultDir = Join-Path $HOME "seekr"
Write-Host "install to: $defaultDir"
$choice = Read-Host "[Y/path]"

if ($choice -and $choice -ne 'Y' -and $choice -ne 'y') {
    $installDir = $choice
} else {
    $installDir = $defaultDir
}

# check for existing install
if ((Test-Path (Join-Path $installDir "seekr.py")) -and ($installDir -ne $PSScriptRoot)) {
    Write-Host "  existing install found at $installDir" -ForegroundColor Yellow
    $overwrite = Read-Host "  overwrite? [Y/n]"
    if ($overwrite -eq 'n' -or $overwrite -eq 'N') {
        Write-Host "  cancelled."
        exit 0
    }
}

New-Item $installDir -ItemType Directory -Force | Out-Null

# --- phase 3: copy files --------------------------------------------

if ($PSScriptRoot -ne $installDir) {
    Write-Host "copying files..." -NoNewline
    $files = @('seekr.py', 'setup.ps1', 'README.md', 'LICENSE')
    foreach ($f in $files) {
        $src = Join-Path $PSScriptRoot $f
        if (Test-Path $src) {
            Copy-Item $src -Destination $installDir -Force
        }
    }
    $docSrc = Join-Path $PSScriptRoot 'documentation'
    if (Test-Path $docSrc) {
        Copy-Item $docSrc -Destination $installDir -Recurse -Force
    }
    Write-Host "              [ok]" -ForegroundColor Green
} else {
    Write-Host "running from install dir - skipping copy"
}

# --- phase 4: venv + dependencies -----------------------------------

$venvPath = Join-Path $installDir ".venv"

# handle stale venv (baked paths don't match install dir)
if (Test-Path $venvPath) {
    $cfg = Join-Path $venvPath "pyvenv.cfg"
    if (Test-Path $cfg) {
        $content = Get-Content $cfg -Raw
        if ($content -notmatch [regex]::Escape($installDir)) {
            Write-Host "recreating venv (location changed)..." -NoNewline
            Remove-Item $venvPath -Recurse -Force
            python -m venv $venvPath
            Write-Host "  [ok]" -ForegroundColor Green
        } else {
            Write-Host "virtual environment OK"
        }
    }
} else {
    Write-Host "creating virtual environment..." -NoNewline
    python -m venv $venvPath
    Write-Host " [ok]" -ForegroundColor Green
}

# activate venv (Scripts\ on Windows, bin/ on Linux/macOS)
$activate = Join-Path $venvPath "Scripts\Activate.ps1"
if (-not (Test-Path $activate)) {
    $activate = Join-Path $venvPath "bin/Activate.ps1"
}
if (Test-Path $activate) {
    & $activate
} else {
    Write-Host "  could not find activation script" -ForegroundColor Red
    exit 1
}

Write-Host "installing dependencies..." -NoNewline
$deps = @("rapidfuzz", "pyrekordbox", "rich", "tinytag", "sqlcipher3-wheels", "numpy")
pip install $deps -q 2>&1 | Out-Null
Write-Host "    [ok]" -ForegroundColor Green

# --- phase 5: create INPUT/OUTPUT dirs -------------------------------

New-Item (Join-Path $installDir "INPUT")  -ItemType Directory -Force | Out-Null
New-Item (Join-Path $installDir "OUTPUT") -ItemType Directory -Force | Out-Null

# --- phase 6: desktop shortcut (Windows only) -----------------------

Write-Host "creating desktop shortcut..." -NoNewline
$seekrPy = Join-Path $installDir "seekr.py"
if ($IsWindows -or $env:OS -eq 'Windows_NT') {
    $pythonExe = Join-Path $installDir ".venv\Scripts\python.exe"
    try {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $WshShell = New-Object -ComObject WScript.Shell
        $shortcut = $WshShell.CreateShortcut("$desktop\seekr.lnk")
        $shortcut.TargetPath = "cmd.exe"
        $shortcut.Arguments = "/c `"`"$pythonExe`" `"$seekrPy`"`""
        $shortcut.WorkingDirectory = $installDir
        $shortcut.Description = "seekr - playlist-to-collection matching"
        $shortcut.Save()
        Write-Host "  [ok]" -ForegroundColor Green
    } catch {
        Write-Host "  skipped (COM not available)" -ForegroundColor Yellow
    }
} else {
    $pythonExe = Join-Path $installDir ".venv/bin/python3"
    Write-Host "  skipped (not supported on this platform)" -ForegroundColor Yellow
}

# --- phase 7: verify install ----------------------------------------

# $pythonExe and $seekrPy set in phase 6
$ok = (Test-Path $pythonExe) -and (Test-Path $seekrPy)

Write-Host ""
if ($ok) {
    Write-Host "=== seekr installed ===" -ForegroundColor Green
    Write-Host "  location:  $installDir"
    Write-Host "  shortcut:  Desktop\seekr.lnk"
} else {
    Write-Host "=== install may be incomplete ===" -ForegroundColor Red
    if (-not (Test-Path $pythonExe)) { Write-Host "  missing: $pythonExe" -ForegroundColor Red }
    if (-not (Test-Path $seekrPy))   { Write-Host "  missing: $seekrPy" -ForegroundColor Red }
}

# --- phase 8: self-cleanup offer ------------------------------------

if ($ok -and ($PSScriptRoot -ne $installDir) -and (Test-Path (Join-Path $PSScriptRoot "seekr.py"))) {
    Write-Host ""
    Write-Host "delete download folder?" -ForegroundColor Yellow
    Write-Host "  $PSScriptRoot"
    $cleanup = Read-Host "[Y/n]"
    if ($cleanup -ne 'n' -and $cleanup -ne 'N') {
        Set-Location $installDir
        Remove-Item $PSScriptRoot -Recurse -Force
        Write-Host "  deleted." -ForegroundColor Green
    }
}

# --- phase 9: launch prompt -----------------------------------------

if ($ok) {
    Write-Host ""
    $launch = Read-Host "launch seekr now? [Y/n]"
    if ($launch -ne 'n' -and $launch -ne 'N') {
        & $pythonExe $seekrPy
    } else {
        Write-Host "run from desktop shortcut or: & '$seekrPy'"
    }
}
