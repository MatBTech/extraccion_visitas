#!/usr/bin/env python3
"""Extracción local de actas desde carpetas del PC.

Uso:
    python local/extraer_local.py
Pide una carpeta: puede tener los PDFs sueltos de muchas sedes y municipios, carpetas de sede
(0155-SEDE155-MUNICIPIO-NOMBRE) o una sola sede; se detecta solo. Cada ejecución empieza desde cero y
escribe en una carpeta nueva Descargas/reportes/EXTRACCION_<fecha>/:
  <MUNICIPIO>/<ID>_<SEDE>/   actas renombradas, EQUIPOS_<ID>.xlsx e INFORME_<ID>.txt
  REPORTE_GENERAL.xlsx       se genera al terminar (también si se detiene antes)
Nada se escribe en las carpetas originales (temporal, por pruebas masivas desde la nube).
"""
from __future__ import annotations

import datetime as dt
import logging
import shutil
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

log = logging.getLogger("actas")
# shortcut: temporal para pruebas masivas desde la nube; los resultados (archivos gubernamentales) van a
# Descargas/reportes de este equipo y no a la carpeta original. Volver a escribir en la sede al terminar.
REPORTES = Path.home() / "Downloads" / "reportes"


def configurar_logging() -> Path:
    """Consola: INFO (lo esencial). Archivo logs/extraccion_FECHA.log: DEBUG (todo el detalle + trazas)."""
    carpeta = RAIZ / "logs"
    carpeta.mkdir(exist_ok=True)
    archivo = carpeta / f"extraccion_{dt.datetime.now():%Y%m%d_%H%M%S}.log"

    consola = logging.StreamHandler()
    consola.setLevel(logging.INFO)
    consola.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))

    en_archivo = logging.FileHandler(archivo, encoding="utf-8")
    en_archivo.setLevel(logging.DEBUG)
    en_archivo.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(module)s:%(lineno)d] %(message)s"))

    raiz = logging.getLogger()
    raiz.setLevel(logging.DEBUG)
    raiz.addHandler(consola)
    raiz.addHandler(en_archivo)
    # Librerías ruidosas en DEBUG (PIL, urllib3...) solo desde WARNING.
    for nombre in ("PIL", "urllib3", "pytesseract"):
        logging.getLogger(nombre).setLevel(logging.WARNING)

    # Cualquier error no capturado queda en el archivo con su traza completa.
    def _no_capturada(tipo, valor, traza):
        if issubclass(tipo, KeyboardInterrupt):
            sys.__excepthook__(tipo, valor, traza)
            return
        log.critical("Error no controlado", exc_info=(tipo, valor, traza))
    sys.excepthook = _no_capturada
    return archivo


def preguntar(mensaje: str) -> str:
    try:
        return input(mensaje).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelado.")
        sys.exit(1)


def elegir(titulo: str, opciones: list[str]) -> int:
    """Muestra opciones numeradas y devuelve el número elegido (1..n). Repite hasta que sea válido."""
    print(f"\n{titulo}")
    for i, op in enumerate(opciones, 1):
        print(f"  {i}. {op}")
    while True:
        r = preguntar(f"Elige una opción [1-{len(opciones)}]: ")
        if r.isdigit() and 1 <= int(r) <= len(opciones):
            return int(r)
        print("  Opción no válida.")


def pedir_carpeta() -> Path:
    while True:
        r = preguntar("Ruta de la carpeta con las actas (PDFs sueltos, carpetas de sede o una sede):\n> ").strip('"')
        ruta = Path(r).expanduser()
        if r and ruta.is_dir():
            log.info("Ruta ingresada: %s", ruta)
            return ruta
        print("  La ruta no existe o no es una carpeta. Intenta de nuevo.")


def pedir_cantidad(pendientes: int) -> int:
    if pendientes == 1:
        return 1
    op = elegir(f"Hay {pendientes} PDFs por procesar. ¿Cuántos procesar ahora?",
                [f"Todos ({pendientes})", "Solo una parte (te pregunto cuántos)"])
    if op == 1:
        return pendientes
    while not ((r := preguntar(f"¿Cuántos PDFs? [1-{pendientes}]: ")).isdigit() and 1 <= int(r) <= pendientes):
        print("  Escribe un número válido.")
    return int(r)


def escribir_consolidado(salida: Path) -> Path | None:
    """Une los EQUIPOS_<id>.xlsx de todas las sedes (mismas hojas, una sede debajo de otra)."""
    from core.equipos import excel_consolidado

    libros = sorted(salida.rglob("EQUIPOS_*.xlsx"))
    if not libros:
        return None
    destino = salida / "CONSOLIDADO_EQUIPOS.xlsx"
    try:
        destino.write_bytes(excel_consolidado([p.read_bytes() for p in libros]))
    except Exception:  # noqa: BLE001 — los Excel por sede y el reporte general ya quedaron escritos
        log.exception("No se pudo escribir el consolidado %s", destino)
        return None
    log.info("Consolidado de %d sedes en %s", len(libros), destino)
    return destino


def main() -> None:
    archivo_log = configurar_logging()
    inicio = time.perf_counter()
    log.info("Inicio. Log detallado en: %s", archivo_log)
    log.debug("Python %s | ejecutable %s", sys.version.split()[0], sys.executable)
    # Se importan aquí para que una dependencia faltante quede registrada en el log.
    from core.masivo import Estado, Municipios, buscar_pdfs, procesar_pdf, reorganizar
    from core.proceso import cargar_reglas

    try:
        reglas = cargar_reglas(RAIZ / "reglas.json")
    except ValueError as e:
        log.error("Error en las reglas: %s", e)
        sys.exit(1)

    print("\n==========================================")
    print("   EXTRACCIÓN DE ACTAS")
    print("==========================================")
    carpeta = pedir_carpeta()
    # Cada ejecución empieza desde cero en una carpeta nueva: las anteriores quedan como historial.
    salida = REPORTES / f"EXTRACCION_{dt.datetime.now():%d-%m-%Y_%H-%M-%S}"
    estado = Estado(salida)
    print("\nBuscando PDFs...")
    todos, pendientes = buscar_pdfs(carpeta, estado, excluir=REPORTES)
    print(f"  PDFs encontrados: {len(todos)}")
    if not todos:
        print("  No hay PDFs en esa carpeta.")
        shutil.rmtree(salida, ignore_errors=True)
        sys.exit(1)

    municipios = Municipios(reglas.get("municipios", []), reglas.get("alias_municipios"))
    errores, hechos, t0 = 0, 0, time.perf_counter()
    detenido = False
    # Por tandas dentro de la misma ejecución: se procesa una parte y se decide si seguir o terminar.
    while pendientes and not detenido:
        cantidad = pedir_cantidad(len(pendientes))
        lote, pendientes = pendientes[:cantidad], pendientes[cantidad:]
        print(f"\nProcesando {len(lote)} PDFs (Ctrl+C para detener y generar el reporte con lo ya hecho)...")
        for i, pdf in enumerate(lote, 1):
            try:
                procesar_pdf(pdf, carpeta, estado, municipios)
            except KeyboardInterrupt:
                print(f"\nDetenido por el usuario en el PDF {i} de {len(lote)}.")
                pendientes = lote[i - 1:] + pendientes
                detenido = True
                break
            except Exception as e:  # noqa: BLE001 - un PDF con problemas no detiene los demás
                errores += 1
                log.exception("No se pudo procesar %s", pdf)
                print(f"  [ERROR] {pdf.name}: {e}")
            hechos += 1
            prom = (time.perf_counter() - t0) / hechos
            log.info("[%d/%d] %s (%.1f s por PDF, faltan ~%.0f min en esta tanda)", i, len(lote), pdf.name,
                     prom, prom * (len(lote) - i) / 60)
        if pendientes and not detenido:
            op = elegir(f"Procesados {len(todos) - len(pendientes)} de {len(todos)}. Quedan {len(pendientes)}.",
                        ["Continuar con los siguientes", "Terminar y generar el reporte con lo procesado"])
            detenido = op == 2

    print("\nOrganizando carpetas por municipio y sede y generando el reporte general...")
    res = reorganizar(estado, reglas)
    shutil.rmtree(estado.dir, ignore_errors=True)  # registro interno de esta ejecución: ya no hace falta
    consolidado = escribir_consolidado(salida)
    print(f"\nListo. Sedes: {res['sedes']} | PDFs procesados: {len(todos) - len(pendientes)} de {len(todos)}")
    print(f"  Carpeta de resultados: {salida}")
    print(f"  Reporte general:       {res['reporte']}")
    if consolidado:
        print(f"  Consolidado de equipos: {consolidado}")
    if pendientes:
        print(f"  Quedaron {len(pendientes)} PDFs sin procesar (no están en el reporte).")
    log.info("Fin en %.1f s. Errores: %d. Log: %s", time.perf_counter() - inicio, errores, archivo_log)
    if errores:
        sys.exit(1)


if __name__ == "__main__":
    main()
