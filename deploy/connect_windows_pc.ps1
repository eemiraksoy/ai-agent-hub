# ==============================================================================
# Relay v1.7.0 — Windows PC'yi 7/24 Bulut Relay'e Tek Komutla Bağlama Betiği
# ==============================================================================
param(
    [Parameter(Mandatory=$true)][string]$CloudUrl,
    [Parameter(Mandatory=$true)][string]$BridgeToken,
    [string]$VpsSsh = "",
    [switch]$MigrateDb
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $RepoDir "data"
if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Path $DataDir | Out-Null }

# 1) İsteğe bağlı: Mevcut sohbet & 3-AI Ortak Hafıza veritabanını buluta kopyala
if ($MigrateDb -and $VpsSsh) {
    $LocalDb = Join-Path $DataDir "ai_hub.sqlite"
    if (Test-Path $LocalDb) {
        Write-Host "[1/4] Mevcut sohbetler ve Ortak Hafiza buluta kopyalaniyor..." -ForegroundColor Cyan
        ssh $VpsSsh "sudo systemctl stop relay-cloud || true; mkdir -p ~/relay-cloud/data"
        scp $LocalDb "${VpsSsh}:~/relay-cloud/data/ai_hub.sqlite"
        ssh $VpsSsh "sudo systemctl start relay-cloud"
        Write-Host "      Veritabani tasindi!" -ForegroundColor Green
    } else {
        Write-Host "[1/4] Yerel ai_hub.sqlite bulunamadi, atlandi." -ForegroundColor Yellow
    }
}

# 2) PC Worker yapilandirmasini kaydet
Write-Host "[2/4] PC Agent Koprusu yapilandiriliyor -> $CloudUrl" -ForegroundColor Cyan
$Cfg = @{
    cloud_url = $CloudUrl.TrimEnd("/")
    bridge_token = $BridgeToken.Trim()
} | ConvertTo-Json -Depth 2
Set-Content -Path (Join-Path $DataDir "pc_worker.json") -Value $Cfg -Encoding UTF8

# 3) Sessiz Windows Otomatik Baslatma (.vbs) olustur (siyah pencere acilmaz)
Write-Host "[3/4] Windows baslangicina sessiz PC Agent Koprusu ekleniyor..." -ForegroundColor Cyan
$Pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $Pyw) { $Pyw = (Get-Command python.exe).Source }
$WorkerPy = Join-Path $RepoDir "pc_worker.py"
$StartupDir = [Environment]::GetFolderPath("Startup")
$VbsPath = Join-Path $StartupDir "Relay-PCWorker.vbs"
$VbsBody = @"
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "$RepoDir"
WshShell.Run """$Pyw"" ""$WorkerPy""", 0, False
"@
Set-Content -Path $VbsPath -Value $VbsBody -Encoding ASCII

# 4) Eski PC Worker varsa durdur, yenisini sessizce baslat
Write-Host "[4/4] PC Agent Koprusu baslatiliyor..." -ForegroundColor Cyan
$old = Get-CimInstance Win32_Process | Where-Object { $_.Name -like "python*" -and $_.CommandLine -like "*pc_worker.py*" }
foreach ($p in $old) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = "`"$Pyw`" `"$WorkerPy`""
    CurrentDirectory = $RepoDir
}
Write-Host "TAMAM! PC Agent Koprusu calisiyor (PID: $($res.ProcessId))." -ForegroundColor Green
Write-Host "Bulut Relay adresini tarayicidan acip 'Uygulamayi Yukle' diyerek PC'de de uygulama yapabilirsin: $CloudUrl" -ForegroundColor Cyan
