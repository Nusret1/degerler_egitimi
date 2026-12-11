@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
echo ===================================================
echo DEGERLER EGITIMI: CINARALTI HATIRALARI VR SUNUCUSU
echo Lutfen bu siyah pencereyi kapatmayin! Kapatirsaniz 3D yayin durur.
echo ===================================================

python -c "import sys" >nul 2>&1
if not errorlevel 1 goto :run_python

py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 goto :run_pylauncher

echo.
echo [HATA] Bilgisayarda calisir durumda Python bulunamadi!
echo Lutfen Python kurun veya yayindaki adresi kullanin.
goto :end

:run_python
python "%~dp0server.py"
goto :end

:run_pylauncher
py -3 "%~dp0server.py"
goto :end

:end
pause
