@echo off
chcp 65001 >nul
cd /d "%~dp0"

where pythonw.exe >nul 2>nul
if errorlevel 1 (
    where python.exe >nul 2>nul
    if errorlevel 1 (
        echo [HATA] Python bulunamadi! Lutfen once Python 3.11+ kurup "Add Python to PATH" secenegini isaretleyin.
        pause
        exit /b 1
    )
)

powershell -NoProfile -Command "$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source); if (-not $py) { $py = (Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source) }; if (-not (Get-NetTCPConnection -LocalPort 3090 -State Listen -ErrorAction SilentlyContinue)) { Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = ('\"' + $py + '\" run.py'); CurrentDirectory = '%~dp0' } | Out-Null; Start-Sleep -Seconds 2 }"
start "" "http://localhost:3090"
