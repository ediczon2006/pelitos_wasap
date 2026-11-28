# Informe de Auditoría Técnica y Corrección de Conflictos — Fase 1

**Proyecto:** Pelitos — Bot Multicuenta WhatsApp Business Cloud API + IA (`v2.0.0`)  
**Stack inspeccionado y respetado:** Python (`pip`), Starlette ASGI, Uvicorn, adaptador SQL relacional dual (`psycopg` PostgreSQL 16 / `sqlite3`), `cryptography` (AES-256-GCM) y `pytest`.

---

## 1. Verificación de Integridad del Stack

- **Librerías no oficiales de WhatsApp:** **Ninguna detectada** (`whatsapp-web.js`, `Baileys`, `Selenium` o `Playwright` ausentes). El 100 % de la comunicación con WhatsApp se realiza mediante llamadas HTTPS REST oficiales a `https://graph.facebook.com/{API_VERSION}/...`.
- **Gestor de paquetes:** Unificado exclusivamente en **`pip` + `requirements.txt`** con versiones exactas fijadas (`pyproject.toml` carga dinámicamente `requirements.txt` mediante `[tool.setuptools.dynamic]` para eliminar duplicación).
- **Auditoría de dependencias (`python -m pip check`):** `No broken requirements found` (0 conflictos de dependencias transitivas).
- **Formato de módulos:** 100 % paquetes y módulos nativos Python 3 con `from __future__ import annotations` e imports ordenados según PEP 8 / Ruff (`I001`).

---

## 2. Tabla de Hallazgos y Soluciones Aplicadas

| # | Problema detectado | Archivo(s) afectado(s) | Causa raíz | Solución aplicada |
|---|---|---|---|---|
| 1 | Versión del runtime sin fijar en el repositorio | `.python-version`, `Dockerfile`, `pyproject.toml` | No existía `.python-version` y `Dockerfile` usaba etiqueta flotante `python:3.12-slim` de una sola etapa. | Se creó `.python-version` (`3.12`), se configuró `target-version = "py312"` en Ruff y se migró `Dockerfile` a multi-etapa con `python:3.12.8-slim`. |
| 2 | Lista duplicada de paquetes con rangos abiertos (`>=`) y mezcla de paquetes dev/prod | `requirements.txt`, `pyproject.toml` | Las dependencias estaban repetidas en ambos archivos usando `>=` e incluían `pytest` en producción. | `requirements.txt` fijó versiones exactas de producción; `pytest` y `ruff` pasaron a `[project.optional-dependencies].dev`; `pyproject.toml` referencia `requirements.txt` dinámicamente. |
| 3 | Código específico de plataforma Windows (`win32com.client`) | `scripts/convert_docx_to_pdf.py` | Existía un bloque fallback acoplado a COM de Windows (`Word.Application`). | Se eliminó el bloque `win32com.client`, dejando únicamente conversores multiplataforma portables (`soffice` headless / `docx2pdf`). |
| 4 | Script CLI duplicado para rotación de claves | `scripts/rotate_key.py` vs `rotate_key.py` | Se mantenía un wrapper redundante en `scripts/rotate_key.py` que reimportaba `rotate_key.py`. | Se eliminó `scripts/rotate_key.py`, dejando `rotate_key.py` como único punto de entrada canónico. |
| 5 | Estado global mutable de logs y falta de historial de errores recientes para diagnóstico | `app/logging_config.py` | El filtro redactor estaba suelto como variable global sin buffer acotado de errores operativos para el panel. | Se encapsuló el registro de secretos y un `deque(maxlen=25)` seguro (ya redactado) para alimentar el semáforo de salud de `/panel`. |
| 6 | 59 advertencias de linting y modernización de sintaxis Python 3.12 | `app/**/*.py`, `tests/**/*.py`, `sync.py`, `rotate_key.py` | Imports desordenados (`I001`), `typing.Callable` heredado en vez de `collections.abc.Callable` (`UP035`), variables desempaquetadas sin uso (`RUF059`). | Se corrigieron todos los módulos y se validó `python -m ruff check .` (0 errores) y `python -m ruff format --check .`. |
| 7 | `.gitignore` no excluía binarios de catálogos reales ni logs | `.gitignore`, `LICENSE` | Archivos `.pdf`/`.docx` de clientes o `*.log` podían subirse accidentalmente a un repositorio público, y faltaba licencia explícita. | Se actualizó `.gitignore` excluyendo `.env*`, `catalogos/*.pdf`, `catalogos/*.doc*`, `data/*.db*`, `data/.runtime_secrets.json` y `logs/`, y se añadió `LICENSE` (MIT). |

---

## 3. Comparativa de Paquetes (Antes vs. Después)

| Paquete | Antes (`requirements.txt`) | Después (`requirements.txt` prod / `pyproject.toml` dev) | Rol |
|---|---|---|---|
| `starlette` | `>=0.38.0,<2.0.0` | `starlette==1.7.0` | Framework ASGI ligero y middleware de seguridad |
| `uvicorn` | `>=0.30.0` | `uvicorn==0.53.0` | Servidor ASGI de producción |
| `requests` | `>=2.31.0` | `requests==2.34.2` | Cliente HTTPS oficial hacia Meta Graph API y proveedor IA |
| `jsonschema` | `>=4.20.0` | `jsonschema==4.26.0` | Validación estricta de salidas JSON del LLM y exportación/importación |
| `cryptography` | `>=42.0.0` | `cryptography==50.0.2` | Cifrado autenticado AES-256-GCM de credenciales por cuenta |
| `psycopg[binary]` | `>=3.1.18` | `psycopg[binary]==3.2.4` | Driver nativo PostgreSQL 16 en producción |
| `python-multipart` | *(no declarado)* | `python-multipart==0.0.32` | Subida drag-and-drop de catálogos desde `/panel` |
| `tzdata` | `>=2024.1` | `tzdata==2026.4` | Zona horaria IANA multiplataforma (`America/Lima`) |
| `pytest` | `>=8.0.0` *(mezclado en prod)* | `pytest==9.1.1` *(movido a `dev`)* | Suite de pruebas unitarias e integración |
| `ruff` | *(ausente)* | `ruff==0.17.6` *(añadido en `dev`)* | Linter y formateador unificado (equivalente a Ruff + Black) |
