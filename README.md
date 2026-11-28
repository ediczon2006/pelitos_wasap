# Pelitos Veterinaria — Bot Multicuenta de WhatsApp + Panel Clínico (`v2.0.0`)

Aplicación completa, segura y lista para compartir que conecta uno o varios números oficiales de **WhatsApp Business Platform Cloud API (Meta)** con atención automática en español peruano, envío de catálogos PDF y un **panel administrativo clínico en `/panel`** pensado para usarse sin saber programar.

---

## 1. Instalación en 5 Minutos

### Opción A: Con Docker (Recomendada · Un solo comando)
En cualquier servidor o computadora con Docker instalado:

```bash
cp .env.example .env
docker compose up -d
```

1. En el primer arranque, el contenedor genera automáticamente `ADMIN_TOKEN` (>= 32 caracteres) y `ENCRYPTION_KEY` (AES-256-GCM de 32 bytes) dentro del volumen persistente `./data/.runtime_secrets.json` (fuera de Git).
2. Abre `https://tu-dominio/panel` (o en pruebas locales con `APP_ENV=development`: `http://localhost:8000/panel`).
3. Completa el **Asistente de Primer Uso de 4 pasos** en pantalla:
   - **Paso 1:** Crea y guarda tu clave de administrador.
   - **Paso 2:** Conecta tu número de WhatsApp (validado en vivo contra Meta Graph API y guardado cifrado).
   - **Paso 3:** Arrastra tus catálogos PDF y sincronízalos.
   - **Paso 4:** Copia la URL `/webhook` para Meta y envía un mensaje de prueba.

### Opción B: Sin Docker (Windows, Linux o macOS)
1. **En Windows:** haz doble clic en `install.bat` (o ejecuta `.\install.bat` en terminal).
2. **En Linux / macOS:**
   ```bash
   chmod +x install.sh
   ./install.sh
   ```
El instalador comprueba Python `>= 3.11`, crea el entorno `.venv`, instala las dependencias fijadas de `requirements.txt`, prepara `.env` con SQLite local y levanta el panel en `http://localhost:8000/panel`.

---

## 2. Descripción del Panel (`/panel`) e Identidad Visual

El panel administrativo funciona 100 % sin CDNs ni internet externo, respetando una política `Content-Security-Policy` estricta (`default-src 'self'; connect-src 'self'`) con archivos locales (`/panel/styles.css`, `/panel/app.js` y `/public/logo.png`):

- **Identidad institucional clínica**:
  - ⚪ **Blanco (`#FFFFFF` / `#F7F8FC`)**: superficie principal limpia y equilibrada, evitando saturar la pantalla con fondos morados.
  - 🟣 **Morado (`#6A2C91`)**: color institucional principal en cabecera, navegación activa, títulos y acciones primarias.
  - 🟠 **Naranja (`#D9530F` / `#FB923C`)**: insignias destacadas, contadores y avisos relevantes.
  - 🟡 **Amarillo (`#FBBF24`)**: llamadas a la acción principales (sincronización y cierre del asistente) con texto oscuro de alto contraste AA.
  - Incluye **modo claro clínico, modo oscuro y modo automático** según el sistema.
- **5 Pestañas organizadas para celular y escritorio**:
  1. **Inicio:** estado del bot (activo/en espera), semáforo de salud del webhook, mensajes recibidos y respondidos hoy (`America/Lima`), última sincronización, avisos recientes y botones para **descargar/cargar configuración sin secretos (`.json`)**.
  2. **Cuentas:** registro multicuenta validado contra Meta Graph API, campos secretos con botón mostrar/ocultar que se limpian tras guardar, y baja inmediata con borrado criptográfico.
  3. **Catálogos:** zona de **arrastrar y soltar (`PDF`, `DOC`, `DOCX` hasta 100 MB)**, tabla con tamaño, fecha y estado, y sincronización con confirmación previa y barra de progreso.
  4. **Pruebas:** envío de mensaje real (`POST /admin/test-message`, máx. 5/min) y simulador conversacional tolerante a errores ortográficos.
  5. **Ayuda:** guías claras en español peruano sin tecnicismos.

---

## 3. Guía para Quien Reciba o Reutilice la App en Otro Negocio

Para adaptar esta aplicación a otra clínica o empresa sin tocar código:
1. Reemplaza el archivo `public/logo.png` por el logo del nuevo negocio.
2. En `.env`, ajusta:
   ```env
   BUSINESS_NAME="Nombre de tu Negocio"
   BRAND_COLOR="#6A2C91"
   BUSINESS_TIMEZONE=America/Lima
   PORT=8000
   PUBLIC_BASE_URL=https://whatsapp.tunegocio.pe
   ```
3. Edita `knowledge/business.md` con los servicios, horarios, dirección y preguntas frecuentes reales (o impórtalos desde **Inicio -> Cargar configuración (.json)**).
4. Arranca con `docker compose up -d` y sigue el asistente en `/panel`.

---

## 4. Despliegue en VPS con HTTPS y Enlace del Webhook en Meta

1. En un VPS Ubuntu/Debian con Docker y un dominio apuntando a la IP del servidor, clona el proyecto, copia `.env.example` a `.env`, define `PUBLIC_BASE_URL=https://bot.tudominio.pe` y `TRUST_PROXY=true`, y ejecuta:
   ```bash
   docker compose up -d --build
   ```
2. Configura **Caddy** para HTTPS automático con certificado Let's Encrypt (`/etc/caddy/Caddyfile`):
   ```caddyfile
   bot.tudominio.pe {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   Recarga con `sudo systemctl reload caddy`.
3. Entra a `https://bot.tudominio.pe/panel`, registra cada número de WhatsApp en **Cuentas** y luego en **Meta for Developers -> WhatsApp -> Configuración -> Webhook**:
   - **URL de devolución de llamada:** `https://bot.tudominio.pe/webhook`
   - **Token de verificación:** la frase de verificación de esa cuenta.
   - Suscríbete al campo **`messages`**.

---

## 5. Rotación de Claves y Comandos de Mantenimiento

```bash
# Ejecutar toda la suite de tests (unitarios, integración, seguridad y setup wizard)
python -m pytest -v

# Verificar dependencias y formato/linting (Ruff)
python -m pip check
python -m ruff check .
python -m ruff format --check .

# Sincronizar catálogos por consola en todas las cuentas activas
python sync.py

# Rotar la clave maestra AES-256-GCM de la base de datos (incrementa key_version)
OLD_ENCRYPTION_KEY="<CLAVE_ANTERIOR>" NEW_ENCRYPTION_KEY="<CLAVE_NUEVA>" python rotate_key.py
```

---

## 6. Solución de Problemas Comunes

| Síntoma | Causa probable | Cómo resolverlo |
|---|---|---|
| `/panel` redirige o devuelve `403` en producción | Estás entrando por `http://` sin TLS o falta `TRUST_PROXY=true` detrás de tu proxy HTTPS. | Ingresa siempre con `https://` y asegúrate de tener `TRUST_PROXY=true` en `.env` si usas Caddy/Nginx/Railway/Render. |
| Error `429` al conectar en `/panel` | Se superaron 5 intentos fallidos de clave en 15 minutos desde esa IP. | Espera los minutos indicados en la cabecera `Retry-After` e ingresa el `ADMIN_TOKEN` correcto. |
| Meta rechaza guardar el número en **Cuentas** | El `access_token` expiró (era temporal de 24h) o el `Phone Number ID` no corresponde. | Genera un token permanente desde *Meta Business Settings -> Usuarios del sistema* con permisos `whatsapp_business_messaging` y `whatsapp_business_management`. |
| El cliente recibe disculpa al pedir un catálogo | El archivo PDF fue borrado manualmente o aún no se sincronizó. | Sube el PDF en la pestaña **Catálogos** y pulsa **Sincronizar con WhatsApp**. |

---

## 7. Checklist de Seguridad Antes de Salir a Producción

- [ ] `APP_ENV=production` y acceso exclusivo mediante **HTTPS** válido.
- [ ] `TRUST_PROXY=true` únicamente detrás de un proxy inverso bajo tu control que sobrescriba `X-Forwarded-Proto` y `X-Forwarded-For`.
- [ ] Verificar con `git status` que `.env`, `data/.runtime_secrets.json`, bases `.db` y catálogos privados **no** estén en Git.
- [ ] Respaldar en un gestor de contraseñas seguro tanto tu `ADMIN_TOKEN` como la `ENCRYPTION_KEY` (si usaste auto-generación, respalda `./data/.runtime_secrets.json` fuera del servidor).
- [ ] Configurar copias de seguridad cifradas periódicas del volumen `postgres_data`.

---

## Licencia

Distribuido bajo licencia [MIT](LICENSE). Consulta el detalle de auditoría técnica en [`CAMBIOS_AUDITORIA.md`](CAMBIOS_AUDITORIA.md).
