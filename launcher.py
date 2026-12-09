#!/usr/bin/env python3
"""Punto de entrada: aplica la última actualización publicada y luego inicia la aplicación."""
import runpy
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent


def main() -> None:
    try:
        import updater
        updater.actualizar(RAIZ)
    except Exception as e:  # noqa: BLE001 — el actualizador nunca impide abrir la aplicación
        print(f"[AVISO] No se pudo comprobar actualizaciones: {e}")
    print("Iniciando aplicación...")
    # La app se carga después de actualizar, así usa los archivos nuevos y nada se reemplaza mientras corre.
    sys.argv[0] = str(RAIZ / "local" / "extraer_local.py")
    runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    main()
