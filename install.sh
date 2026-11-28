#!/usr/bin/env bash
# ============================================================================
# Instalador automático sin Docker (Linux / macOS) — Pelitos WhatsApp Bot
# Uso: chmod +x install.sh && ./install.sh
# ============================================================================
set -euo pipefail

echo "============================================================"
echo "  Instalador Automático — Bot de WhatsApp Pelitos (v2.0.0)"
echo "============================================================"

PYTHON_BIN=""
for candidate in python3.12 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "ERROR: Necesitas Python 3.11 o superior instalado." >&2
  exit 1
fi

echo "[1/4] Usando $($PYTHON_BIN --version)"

if [ ! -d ".venv" ]; then
  echo "[2/4] Creando entorno virtual aislado (.venv)..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "[3/4] Instalando dependencias fijadas..."
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt --quiet

if [ ! -f ".env" ]; then
  echo "[4/4] Creando archivo .env local para primer uso..."
  cp .env.example .env
  .venv/bin/python - <<'PY'
from pathlib import Path
text = Path(".env").read_text(encoding="utf-8")
text = text.replace("APP_ENV=production", "APP_ENV=development")
text = text.replace("PUBLIC_BASE_URL=https://bot.tudominio.pe", "PUBLIC_BASE_URL=http://localhost:8000")
text = text.replace("TRUST_PROXY=true", "TRUST_PROXY=false")
text = text.replace(
    "DATABASE_URL=postgresql://whatsapp:whatsapp_secret@db:5432/whatsapp_bot",
    "DATABASE_URL=sqlite:///./data/whatsapp_bot.db",
)
Path(".env").write_text(text, encoding="utf-8")
PY
fi

PORT_VAL=$(grep -E '^PORT=' .env | cut -d'=' -f2 | tr -dc '0-9')
PORT_VAL=${PORT_VAL:-8000}

echo ""
echo "¡Listo! Abre en tu navegador: http://localhost:${PORT_VAL}/panel"
echo "Presiona Ctrl+C para detener el servidor."
echo ""

exec .venv/bin/uvicorn app.asgi:app --host 0.0.0.0 --port "$PORT_VAL"
