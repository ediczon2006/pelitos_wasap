# Guía Práctica: Cómo Actualizar los Catálogos de Pelitos (Sin Saber Programar)

Esta guía está pensada para el equipo de **Pelitos** (Recepción, Consultorio o Estética) cuando cambien precios, temporadas o diseños de catálogos.

> **Recomendación importante sobre el formato:**
> Guarda siempre tus catálogos en formato **PDF** (máximo 100 MB por archivo). Aunque el sistema también acepta archivos Word (`.doc` y `.docx`), el formato **PDF** abre al instante dentro de WhatsApp en cualquier celular sin desordenar letras ni imágenes.

---

## Paso 1: Copia los archivos nuevos a la carpeta `catalogos`

1. Abre la carpeta `catalogos` del proyecto.
2. Copia allí tus archivos nuevos (por ejemplo: `Catalogo_Petshop_2027.pdf`).
   - Procura usar nombres simples, sin barras `/` ni caracteres raros.
   - No te preocupes por borrar los PDFs antiguos a mano: el paso de sincronización limpiará automáticamente los archivos viejos que ya no uses.

*(Opcional)* Si tienes un catálogo en Word (`.docx`) y quieres pasarlo a `.pdf` automáticamente antes de subirlo, abre una terminal en la carpeta del bot y escribe:
```bash
python scripts/convert_docx_to_pdf.py --update-json
```

---

## Paso 2: Actualiza la lista en `catalogos/catalogs.json`

1. Haz clic derecho sobre el archivo `catalogos/catalogs.json` y ábrelo con el **Bloc de notas** (o cualquier editor de texto).
2. Verás los 4 bloques correspondientes a los catálogos de Pelitos:
   - `servicios_medicos` -> **Catálogo de Servicios Médicos**
   - `petshop` -> **Catálogo Petshop**
   - `estetica` -> **Catálogo Estética**
   - `qr_generales` -> **Documento QR y catálogos generales**
3. Cambia únicamente el texto que está **dentro de las comillas `""`** en:
   - `"filename"`: escribe el nombre exacto del archivo nuevo (incluyendo `.pdf` o `.docx`).
   - `"caption"`: el mensaje corto y amable que verá el cliente junto al documento.
   - `"keywords"`: palabras con las que los clientes suelen pedir ese catálogo.

Ejemplo de cómo debe verse un bloque bien escrito:
```json
{
  "id": "estetica",
  "visible_name": "Catálogo Estética",
  "keywords": ["estetica", "spa", "bano", "corte", "peluqueria"],
  "filename": "Catalogo_Estetica_Pelitos_2026_corregido.pdf",
  "caption": "¡Aquí tienes nuestro Catálogo de Estética y Spa Pelitos!"
}
```

4. **Guarda el archivo** (`Ctrl + S` o `Cmd + S`).
   - **Cuidado rápido**: no borres las comillas `""`, los corchetes `[]` ni las llaves `{}`.

---

## Paso 3: Ejecuta la sincronización para publicar los cambios en WhatsApp

Este paso borra la memoria de los catálogos anteriores, elimina archivos sueltos que ya no estén en `catalogs.json` y sube los catálogos nuevos a WhatsApp:

- **Si el bot corre en tu computadora:**
  Abre la terminal dentro de la carpeta del proyecto y escribe:
  ```bash
  python sync.py
  ```
- **Si el bot corre con Docker:**
  ```bash
  docker compose exec bot python sync.py
  ```
- **Si el bot está publicado en internet (Railway / Render / Servidor):**
  Tu encargado o herramienta puede actualizarlo con un clic o ejecutando:
  ```bash
  curl -X POST "https://URL-DE-TU-BOT/admin/sync-catalogs" \
    -H "Authorization: Bearer TU_ADMIN_TOKEN"
  ```

Al terminar verás en pantalla el resumen de **archivos agregados, modificados, eliminados y huérfanos limpiados**. ¡Listo! El bot ya enviará los catálogos nuevos.
