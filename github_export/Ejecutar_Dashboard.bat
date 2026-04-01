@echo off
title MyApuesta - Motor Híbrido (Pinnacle + Wplay)
color 0A

echo =======================================================
echo          INICIANDO SERVIDOR DE MYAPUESTA...
echo =======================================================
echo.

:: 1. Limpiar procesos antiguos congelados en el puerto 8000
echo Limpiando puertos antiguos...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8000 ^| findstr LISTENING') do taskkill /F /PID %%a >nul 2>&1

:: 2. Asegurar que estamos en el directorio correcto
cd /d "%~dp0"

echo.
echo Levantando el Dashboard Interactivo...
echo.
echo * Wplay Scraper Hibrido: ACTIVADO
echo * El navegador se abrira automaticamente en unos segundos...
:: 3. Mensaje
echo * Manten esta ventana abierta mientras uses la app.
echo =======================================================

:: 4. Ejecutar el main loop final
python main.py dashboard

pause
