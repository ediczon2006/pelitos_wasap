@echo off
setlocal enabledelayedexpansion
title Instalador Automatico - Bot WhatsApp Pelitos v2.0.0

echo ============================================================
echo   Instalador Automatico - Bot de WhatsApp Pelitos (v2.0.0)
echo ============================================================

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>nul
if errorlevel 1 (
    echo ERROR: Se requiere Python 3.11 o superior instalado y en el PATH.
    pause
    exit /b 1
)

for /f "delims=" %%v in ('python --version') do echo [1/4] Usando %%v

if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Creando entorno virtual aislado ^(.venv^)...
    python -m venv .venv
)

echo [3/4] Instalando dependencias fijadas...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo ERROR al instalar dependencias. Verifica tu conexion a internet.
    pause
    exit /b 1
)

if not exist ".env" (
    echo [4/4] Creando archivo .env local para primer uso...
    copy /Y ".env.example" ".env" >nul
    ".venv\Scripts\python.exe" -c "from pathlib import Path; p=Path('.env'); t=p.read_text(encoding='utf-8').replace('APP_ENV=production','APP_ENV=development').replace('PUBLIC_BASE_URL=https://bot.tudominio.pe','PUBLIC_BASE_URL=http://localhost:8000').replace('TRUST_PROXY=true','TRUST_PROXY=false').replace('DATABASE_URL=postgresql://whatsapp:whatsapp_secret@db:5432/whatsapp_bot','DATABASE_URL=sqlite:///./data/whatsapp_bot.db'); p.write_text(t, encoding='utf-8')"
)

echo.
echo Listo! Abre en tu navegador: http://localhost:8000/panel
echo Sigue el Asistente de 4 pasos en pantalla para terminar.
echo ^(Presiona Ctrl + C para detener el servidor^)
echo.

".venv\Scripts\uvicorn.exe" app.asgi:app --host 0.0.0.0 --port 8000
