<#
Builds PhotoVault for Windows 11 x64:
  dist\PhotoVault\                     portable folder (PhotoVault.exe, photovault-cli.exe, engine\icloudpd.exe)
  dist\iPhotoVault-<ver>-portable.zip
  dist\iPhotoVault-Setup-<ver>.exe     installer (needs Inno Setup 6: winget install JRSoftware.InnoSetup)

Usage:  powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1 [-SkipTests]
#>
param([switch]$SkipTests)
$ErrorActionPreference = "Stop"
$Root = Split-Path $PSScriptRoot -Parent
Set-Location $Root

# icloudpd engine, pinned and verified (sha256 of the win_amd64 wheel from PyPI)
$IcloudpdVersion = "1.36.2"
$IcloudpdWheelSha256 = "f2046d1586c8283d7a4cbeafa028f48b348542e4bc5465ca0212b022a3aa1eec"

$Version = (& py -3.12 -c "import sys; sys.path.insert(0, '.'); import app; print(app.__version__)").Trim()
Write-Host "Building PhotoVault $Version" -ForegroundColor Cyan

if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
$Py = ".\.venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip -q
& $Py -m pip install -q -r requirements-dev.txt

if (-not $SkipTests) {
    & $Py -m pytest -q -rs --timeout 300
    if ($LASTEXITCODE -ne 0) { throw "Tests failed - not building." }
}

# fetch and verify the engine
$EngineDir = "build\engine"
New-Item -ItemType Directory -Force -Path $EngineDir, "build\wheel" | Out-Null
& $Py -m pip download "icloudpd==$IcloudpdVersion" --platform win_amd64 --only-binary=:all: --no-deps -d build\wheel -q
$Wheel = Get-ChildItem build\wheel -Filter "icloudpd-$IcloudpdVersion-*win_amd64.whl" | Select-Object -First 1
$Hash = (Get-FileHash $Wheel.FullName -Algorithm SHA256).Hash.ToLower()
if ($Hash -ne $IcloudpdWheelSha256) { throw "icloudpd wheel checksum mismatch: $Hash" }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$Zip = [IO.Compression.ZipFile]::OpenRead($Wheel.FullName)
$Entry = $Zip.Entries | Where-Object { $_.FullName -eq "icloudpd/icloudpd" }
[IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, "$EngineDir\icloudpd.exe", $true)
$Zip.Dispose()
$Ver = & "$EngineDir\icloudpd.exe" --version
Write-Host "Engine: $Ver"

# freeze
& $Py -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller installer\photovault.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed (exit $LASTEXITCODE). If it says 'Access is denied' on dist\PhotoVault, close PhotoVault (tray icon too) and any Explorer window or terminal open in that folder, then build again."
}
if (-not (Test-Path dist\PhotoVault\_internal\engine\icloudpd.exe)) { throw "engine missing from build" }
& dist\PhotoVault\photovault-cli.exe --version

# portable zip
$Portable = "dist\iPhotoVault-$Version-portable.zip"
if (Test-Path $Portable) { Remove-Item $Portable }
# Antivirus often holds the freshly built files for a moment: retry briefly when a file is locked.
for ($Attempt = 1; ; $Attempt++) {
    try { Compress-Archive -Path dist\PhotoVault -DestinationPath $Portable -ErrorAction Stop; break }
    catch {   # Compress-Archive reports a locked file as a non-typed error (PermissionDenied / IOException)
        if ($Attempt -ge 5) { throw }
        Write-Warning "A file is in use (attempt $Attempt of 5); retrying in 3 s..."
        if (Test-Path $Portable) { Remove-Item $Portable }
        Start-Sleep -Seconds 3
    }
}

# installer
$Iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($Iscc) {
    & $Iscc "/DAppVersion=$Version" installer\PhotoVault.iss
    Write-Host "Installer: dist\iPhotoVault-Setup-$Version.exe" -ForegroundColor Green
} else {
    Write-Warning "Inno Setup 6 not found - skipped the installer. Install it with: winget install JRSoftware.InnoSetup"
}
Write-Host "Portable build: $Portable" -ForegroundColor Green
