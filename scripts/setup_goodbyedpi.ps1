# scripts/setup_goodbyedpi.ps1
# GoodbyeDPI 0.2.2'yi tools/goodbyedpi altina indirir. Tek seferlik.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root "tools\goodbyedpi"
if (Test-Path (Join-Path $dest "x86_64\goodbyedpi.exe")) {
    Write-Host "Zaten kurulu: $dest"; exit 0
}
New-Item -ItemType Directory -Force -Path $dest | Out-Null
$zip = Join-Path $env:TEMP "gdpi.zip"
$url = "https://github.com/ValdikSS/GoodbyeDPI/releases/download/0.2.2/goodbyedpi-0.2.2.zip"
Write-Host "Indiriliyor: $url"
Invoke-WebRequest -Uri $url -OutFile $zip
Expand-Archive -Path $zip -DestinationPath $env:TEMP -Force
Copy-Item -Path (Join-Path $env:TEMP "goodbyedpi-0.2.2\*") -Destination $dest -Recurse -Force
Remove-Item $zip -Force
Write-Host "Kuruldu: $dest"
Write-Host "NOT: goodbyedpi.exe yonetici yetkisi gerektirir (WinDivert kernel surucusu)."
