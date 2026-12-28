# One-time setup (Windows PowerShell 5.1).
$ErrorActionPreference = "Stop"
$Python = "$PSScriptRoot\venv\Scripts\python.exe"
$Works = $false
if (Test-Path $Python) {
    try { & $Python -c "import sys"; $Works = ($LASTEXITCODE -eq 0) } catch { }
}
if (-not $Works) {
    $Base = Get-Command py, python -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $Base) { throw "Python not found. Install it from python.org, then run this again." }
    & $Base.Source -m venv --clear "$PSScriptRoot\venv"
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}
& $Python -m pip install -r "$PSScriptRoot\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. Check your internet connection." }

$Bin = "$PSScriptRoot\bin"
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($UserPath -split ";") -notcontains $Bin) {
    [Environment]::SetEnvironmentVariable("Path", ("$UserPath;$Bin").TrimStart(";"), "User")
}

$Found = (Get-Command cloudflared -ErrorAction SilentlyContinue) -or
    (Test-Path "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe") -or
    (Test-Path "$env:ProgramFiles\cloudflared\cloudflared.exe")
if (-not $Found) { Write-Host "cloudflared missing. Run: winget install --id Cloudflare.cloudflared" -ForegroundColor Yellow }
Write-Host "Setup finished. Open a NEW PowerShell window and type: startfacking" -ForegroundColor Green
