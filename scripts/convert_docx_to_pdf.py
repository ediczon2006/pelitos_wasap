#!/usr/bin/env python3
"""
Script opcional multiplataforma para convertir archivos .docx de la carpeta de catálogos a .pdf.

Recomendamos PDF para WhatsApp porque abre al instante con vista previa integrada en Android,
iPhone y WhatsApp Web sin depender de aplicaciones ofimáticas externas.

Uso:
    python scripts/convert_docx_to_pdf.py
    python scripts/convert_docx_to_pdf.py --update-json
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import Settings  # noqa: E402


def _convert_with_libreoffice(docx_path: Path, output_dir: Path) -> Path | None:
    for binary in ("soffice", "libreoffice"):
        exe = shutil.which(binary)
        if exe:
            cmd = [
                exe,
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(output_dir),
                str(docx_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            pdf_path = output_dir / f"{docx_path.stem}.pdf"
            if res.returncode == 0 and pdf_path.exists():
                return pdf_path
    return None


def _convert_with_docx2pdf(docx_path: Path, output_dir: Path) -> Path | None:
    try:
        from docx2pdf import convert  # type: ignore[import-not-found]

        pdf_path = output_dir / f"{docx_path.stem}.pdf"
        convert(str(docx_path), str(pdf_path))
        if pdf_path.exists():
            return pdf_path
    except Exception:
        return None
    return None


def convert_directory_docx_to_pdf(catalogs_dir: Path, update_json: bool = False) -> list[tuple[str, str]]:
    converted: list[tuple[str, str]] = []
    for docx_file in sorted(catalogs_dir.glob("*.docx")):
        pdf_file = _convert_with_libreoffice(docx_file, catalogs_dir) or _convert_with_docx2pdf(
            docx_file, catalogs_dir
        )
        if pdf_file is None:
            raise RuntimeError(
                f"No se pudo convertir '{docx_file.name}'. Instala LibreOffice ('soffice') "
                "para conversión multiplataforma sin interfaz gráfica."
            )
        converted.append((docx_file.name, pdf_file.name))

    if update_json and converted:
        manifest_path = catalogs_dir / "catalogs.json"
        if manifest_path.exists():
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            mapping = dict(converted)
            items = data.get("catalogs", []) if isinstance(data, dict) else data
            for entry in items:
                fname = entry.get("filename")
                if fname in mapping:
                    entry["filename"] = mapping[fname]
            manifest_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            for old_docx, _ in converted:
                (catalogs_dir / old_docx).unlink(missing_ok=True)

    return converted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convierte archivos .docx en CATALOGS_DIR a formato .pdf.")
    parser.add_argument(
        "--update-json",
        action="store_true",
        help="Actualiza automáticamente catalogs.json para apuntar al nuevo .pdf y elimina el .docx anterior.",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    catalogs_dir = settings.catalogs_dir
    if not catalogs_dir.exists():
        print(f"La carpeta {catalogs_dir} no existe.", file=sys.stderr)
        return 1

    docx_files = list(catalogs_dir.glob("*.docx"))
    if not docx_files:
        print("No se encontraron archivos .docx pendientes de convertir en la carpeta de catálogos.")
        return 0

    try:
        pairs = convert_directory_docx_to_pdf(catalogs_dir, update_json=args.update_json)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    for src, dst in pairs:
        print(f"Convertido: {src} -> {dst}")
    if args.update_json:
        print("Archivo catalogs.json actualizado. Ejecuta ahora: python sync.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
