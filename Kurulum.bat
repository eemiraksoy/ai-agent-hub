@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================
echo   AI Agent Hub - Tek Tik Kurulum (Gemini / Claude / GPT)
echo ========================================================
echo.

where python.exe >nul 2>nul
if errorlevel 1 (
    echo [HATA] Python bulunamadi!
    echo Lutfen https://www.python.org/downloads/ adresinden Python 3.11+ kurun
    echo ve kurulum ekraninda "Add Python to PATH" kutusunu isaretleyin.
    echo.
    pause
    exit /b 1
)

echo [1/2] Temel sunucu paketi (aiohttp) kuruluyor...
python -m pip install --upgrade aiohttp
if errorlevel 1 (
    echo [HATA] aiohttp kurulumu basarisiz oldu. Internet baglantinizi kontrol edin.
    pause
    exit /b 1
)

echo.
set /p INSTALL_DOCS="MarkItDown ve Docling (PDF/PPTX/Word -> .md donusturme) eklentileri de kurulsun mu? [E/h]: "
if /I "%INSTALL_DOCS%"=="h" goto :done

echo.
echo [2/2] MarkItDown, Docling ve Ofis paketleri kuruluyor (ilk seferde 1-2 dakika surebilir)...
python -m pip install markitdown docling python-pptx python-docx openpyxl

:done
echo.
echo ========================================================
echo   Kurulum tamamlandi!
echo   Artik "Baslat.bat" dosyasina cift tiklayarak
echo   uygulamayi http://localhost:3090 adresinde acabilirsiniz.
echo ========================================================
pause
