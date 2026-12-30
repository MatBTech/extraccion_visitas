#!/usr/bin/env python3
"""Extracción local de actas desde carpetas del PC.

Uso:
    python local/extraer_local.py
Pide una carpeta: puede tener los PDFs sueltos de muchas sedes y municipios, carpetas de sede
(0155-SEDE155-MUNICIPIO-NOMBRE) o una sola sede; se detecta solo. Cada ejecución empieza desde cero y
escribe en una carpeta nueva Descargas/reportes/EXTRACCION_<fecha>/:
  <MUNICIPIO>/<ID>_<SEDE>/   actas renombradas
  REPORTE_GENERAL.xlsx       Resumen, Todos y Sin clasificar; se genera al terminar (también con Ctrl+C)
Al terminar una carpeta (o al no continuar con sus tandas) se puede agregar otra carpeta o terminar.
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
CORRECCIONES = REPORTES / "CORRECCIONES.xlsx"  # fuera de EXTRACCION_*: se conserva entre ejecuciones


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
    except EOFError:  # sin teclado (entrada cerrada): como Ctrl+C
        raise KeyboardInterrupt from None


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


TERMINAR = "Terminar el análisis y generar el reporte con lo analizado hasta ahora"


def pedir_cantidad(pendientes: int) -> int:
    """Cuántos PDFs procesar ahora; 0 = terminar el análisis."""
    opciones = [f"Todos ({pendientes})"] + (["Solo una parte (te pregunto cuántos)"] if pendientes > 1 else [])
    op = elegir(f"Hay {pendientes} PDFs por procesar. ¿Cuántos procesar ahora?", opciones + [TERMINAR])
    if op > len(opciones):
        return 0
    if op == 1:
        return pendientes
    while not ((r := preguntar(f"¿Cuántos PDFs? [1-{pendientes}]: ")).isdigit() and 1 <= int(r) <= pendientes):
        print("  Escribe un número válido.")
    return int(r)


def procesar_carpeta(carpeta: Path, estado, municipios) -> bool:
    """Procesa los PDF de una carpeta por tandas. Devuelve False si el usuario terminó el análisis
    (opción Terminar o Ctrl+C): el reporte se genera con lo procesado."""
    from core.masivo import buscar_pdfs, procesar_pdf

    todos, pendientes = buscar_pdfs(carpeta, estado, excluir=REPORTES)
    log.info("PDFs encontrados: %d (por procesar: %d)", len(todos), len(pendientes))
    if not pendientes:
        print("  No hay PDFs nuevos en esa carpeta.")
    while pendientes:
        if not (n := pedir_cantidad(len(pendientes))):
            return False
        tanda, pendientes = pendientes[:n], pendientes[n:]
        t0 = time.perf_counter()
        for i, ruta in enumerate(tanda, 1):
            try:
                procesar_pdf(ruta, carpeta, estado, municipios)
            except KeyboardInterrupt:
                log.warning("Detenido por el usuario: se genera el reporte con lo procesado.")
                return False
            except OSError as e:  # archivo bloqueado o sin descargar de la nube: se sigue con los demás
                log.error("No se pudo leer %s: %s", ruta, e)
            if i % 10 == 0 or i == len(tanda):
                resta = (time.perf_counter() - t0) / i * (len(tanda) - i)
                log.info("Tanda: %d/%d (faltan ~%d min)", i, len(tanda), round(resta / 60))
        if not pendientes:
            break
        op = elegir(f"Quedan {len(pendientes)} PDFs de esta carpeta.",
                    ["Continuar con los siguientes", "No continuar con esta carpeta", TERMINAR])
        if op == 2:
            break
        if op == 3:
            return False
    return True


def guardar_correcciones(nuevas: list[dict], vistos: set[str], equipos: list[str]) -> None:
    """Actualiza CORRECCIONES.xlsx sin perder lo escrito a mano, aunque se haya editado durante el análisis."""
    from core.masivo import cargar_correcciones, escribir_correcciones

    try:
        existentes = cargar_correcciones(CORRECCIONES)  # se relee: pudo editarse mientras se procesaba
        if not (nuevas or existentes):
            return
        ruta = escribir_correcciones(CORRECCIONES, existentes, nuevas, vistos, equipos)
    except Exception as e:  # noqa: BLE001 - los resultados ya están escritos; solo falta esta lista
        log.error("No se pudo actualizar %s: %s. Ciérralo si está abierto y vuelve a ejecutar.", CORRECCIONES, e)
        return
    if nuevas:
        print(f"PDFs por corregir: {len(nuevas)}. Llena {ruta} y vuelve a ejecutar.")
    else:
        print("No hay PDFs por corregir en este análisis.")


def main() -> None:
    archivo_log = configurar_logging()
    inicio = time.perf_counter()
    log.info("Inicio. Log detallado en: %s", archivo_log)
    log.debug("Python %s | ejecutable %s", sys.version.split()[0], sys.executable)
    # Se importan aquí para que una dependencia faltante quede registrada en el log.
    from core.masivo import Estado, Municipios, cargar_correcciones, reorganizar
    from core.fechas import tesseract_listo
    from core.proceso import cargar_reglas

    try:
        reglas = cargar_reglas(RAIZ / "reglas.json")
    except ValueError as e:
        log.error("Error en las reglas: %s", e)
        sys.exit(1)
    municipios = Municipios(reglas.get("municipios", []), reglas.get("alias_municipios"))
    if falta := tesseract_listo():  # avisar ahora, no tras procesar cientos de PDFs
        log.warning("OCR no disponible: %s. Las actas escaneadas no se podrán leer; vuelve a abrir file.bat "
                    "para instalarlo.", falta)
        if elegir("¿Qué quieres hacer?", ["Continuar sin OCR (las escaneadas se reintentan la próxima vez)",
                                          "Salir"]) == 2:
            sys.exit(1)

    hubo_ilegibles = False
    while True:
        # Cada análisis empieza de cero en una carpeta nueva: los anteriores quedan como historial.
        salida = base = REPORTES / f"EXTRACCION_{dt.datetime.now():%d-%m-%Y_%H-%M-%S}"
        n = 2
        while salida.exists():  # dos análisis en el mismo segundo: no se mezclan ni se pisan
            salida, n = base.with_name(f"{base.name}_{n}"), n + 1
        estado = Estado(salida)
        try:  # se relee en cada análisis: pudo editarse mientras tanto
            correcciones = cargar_correcciones(CORRECCIONES)
            log.info("Correcciones a mano: %d filas en %s", len(correcciones), CORRECCIONES)
        except Exception as e:  # noqa: BLE001 - sin poder leerlo, no se reescribe (se perdería lo escrito)
            log.error("No se pudo leer %s (%s): no se aplican correcciones ni se actualiza.", CORRECCIONES, e)
            correcciones = None
        estado.correcciones = correcciones or {}
        detenido = False
        try:
            while procesar_carpeta(pedir_carpeta(), estado, municipios) and elegir(
                    "¿Qué quieres hacer ahora?",
                    ["Agregar otra carpeta (tanda manual o carpeta dividida a mano)", TERMINAR]) == 1:
                pass
        except KeyboardInterrupt:  # Ctrl+C en un menú: lo procesado (quizá horas de OCR) no se pierde
            if not estado.registros:  # la carpeta es de este análisis y solo tiene _estado vacío
                shutil.rmtree(estado.dir, ignore_errors=True)
                if not any(salida.iterdir()):
                    salida.rmdir()
                print("\nCancelado.")
                sys.exit(1)
            log.warning("Detenido por el usuario: se genera el reporte con lo procesado.")
            detenido = True

        log.info("Organizando por municipio y sede y generando el reporte...")
        try:
            resultado = reorganizar(estado, reglas)
        except OSError as e:
            # _estado se conserva: lo procesado no se pierde aunque el reporte no se haya podido escribir.
            log.error("No se pudo escribir en %s: %s. Revisa que la carpeta exista y que el antivirus o el "
                    "'Acceso controlado a carpetas' de Windows no bloqueen Python.", salida, e)
            hubo_ilegibles = True
        else:
            shutil.rmtree(estado.dir, ignore_errors=True)  # copias de trabajo; las actas ya están en su sede
            conteo = {}
            for r in estado.registros.values():
                conteo[r["estado"]] = conteo.get(r["estado"], 0) + 1
            print(f"\nActas: {conteo.get('ACTA', 0)} en {resultado['sedes']} sedes | no son acta: "
                  f"{conteo.get('NO_ES_ACTA', 0)} | duplicados: {conteo.get('DUPLICADO', 0)} | "
                  f"no se pudieron leer: {conteo.get('PDF_NO_ABRE', 0)}")
            print(f"Resultados en {salida}\nReporte general: {resultado['reporte']}")
            if correcciones is not None:
                guardar_correcciones(resultado["correcciones"], {r["sha"] for r in estado.registros.values()
                                                                 if r["estado"] != "PDF_NO_ABRE"},  # no analizado
                                     resultado["equipos"])
            hubo_ilegibles |= bool(conteo.get("PDF_NO_ABRE"))
        if detenido or elegir("Análisis terminado. ¿Qué quieres hacer ahora?",
                  ["Iniciar un nuevo análisis", "Salir"]) == 2:
            break

    log.info("Fin en %.1f s. Log: %s", time.perf_counter() - inicio, archivo_log)
    if hubo_ilegibles:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:  # en un menú sin análisis pendiente (inicio o 'Análisis terminado')
        print("\nCancelado.")
        sys.exit(1)
