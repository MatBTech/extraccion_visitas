"""Extracción de una carpeta con actas de muchas sedes y municipios: PDFs sueltos o en carpetas de sede.

1. Cada PDF se procesa una sola vez (texto u OCR, tipo, ID, municipio, sede, fecha). El resultado se anota
   línea a línea en _estado/estado.jsonl, así se puede procesar por partes sin repetir.
2. reorganizar() agrupa todo lo procesado en <raiz>/<MUNICIPIO>/<ID>_<SEDE>/ con las actas,
   EQUIPOS_<ID>.xlsx (cambios de serial) e INFORME_<ID>.txt (cambios entre actas + errores e inconsistencias),
   y arma <raiz>/REPORTE_GENERAL.xlsx: los EQUIPOS de todas las sedes juntos, por municipio y sede,
   y los PDF sin clasificar.

El ID de la sede sale de una carpeta de sede (0155-SEDE155-…) o, si no hay, del nombre del archivo; municipio y sede
salen del contenido del PDF (o de esa carpeta si el contenido no los trae).
El municipio se compara con la lista oficial de reglas.json para no duplicarlo por tildes, paréntesis
('SAN RAFAEL (ORIENTE)') o errores pequeños del OCR.
"""
from __future__ import annotations

import collections
import datetime as dt
import difflib
import hashlib
import io
import json
import logging
import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

from .equipos import _hoja, excel_consolidado
from .fechas import extraer_fecha_pdf, fecha_desde_texto, necesita_ocr, ocr_pdf, texto_pdf
from .proceso import COLUMNAS, ResultadoSede, _err, _nombre_salida, _tablas_equipos
from .texto import fecha_desde_cadena, fecha_desde_nombre, normalizar, parsear_sede

log = logging.getLogger("actas")

TIPOS = ("ALCANCE", "ENTREGA", "VISITA")
ESTADO_DIR = "_estado"
RX_ARTICULOS = re.compile(r"\b(?:EL|LA|LOS|LAS|DE|DEL)\b")
RX_ID = re.compile(r"\bID\s*(\d{1,6})(?!\d)")
RX_ID_TIPO = re.compile(r"\b(?:ALCANCE|ENTREGA|VISITA)\s+(\d{1,6})\b(?!\s+\d)")  # 'ACTA_VISITA_155 (1)', no fechas
RX_DANE = re.compile(r"DANE\s*:?\s*(\d{12})(?!\d)", re.IGNORECASE)
RX_MUNICIPIO = re.compile(r"MUNICIPIO\s*:?\s*(.{0,80})", re.IGNORECASE | re.DOTALL)
RX_FIN_MUNICIPIO = re.compile(r"\bSE\s+REALIZ|\bNOMBRE\b|\bFECHA\b|\bSUBREGI|\(|\n", re.IGNORECASE)
# (?!NOMBRE COMPLETO): con la sede escrita a mano el OCR no la lee y saldría el rótulo siguiente como sede.
RX_SEDE = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    r"NOMBRE\s+INSTITUCI[OÓ]N\s+O\s+SEDE\s+EDUCATIVA\s*:?\s*(?!NOMBRE\s+COMPLETO)(.{1,80}?)\s*(?:NOMBRE\s+COMPLETO|\n)",
    r"NOMBRE\s+SEDE\s+EDUCATIVA\s*:?\s*(?!NOMBRE\s+COMPLETO)(.{1,80}?)\s*(?:NOMBRE\s+COMPLETO|\n)",
    r"NOMBRE\s+DEL\s+ESTABLECIMIENTO\s*:?\s*(.{1,80}?)\s*(?:ACTIVIDAD|\n)",
    r"NOMBRE\s+DE\s+LA\s+INSTITUCI[OÓ]N\s*:\s*(.{1,80}?)\s*(?:MUNICIPIO|\n)",
)]
# Sin el encabezado de página 'Acta de Alcance - Contrato ...', que la plantilla repite en las actas de visita.
RX_TIPO_CONTENIDO = re.compile(r"ACTA\s*(?:DE\s+|_)?(ALCANCE|ENTREGA|VISITA)(?!\s*[-–]\s*CONTRATO)", re.IGNORECASE)


# --- Lectura de datos del PDF ---

def clave_municipio(texto: str) -> str:
    """'San Rafael (Oriente)' / 'SAN_RAFAEL' -> 'SANRAFAEL'; 'El Santuario' / 'SANTUARIO' -> 'SANTUARIO'."""
    sin_parentesis = re.sub(r"\(.*?\)", " ", texto)
    return re.sub(r"[^A-Z]", "", RX_ARTICULOS.sub(" ", normalizar(sin_parentesis)))


class Municipios:
    """Reconoce el municipio en el texto del acta usando la lista oficial (y alias) de reglas.json."""

    def __init__(self, oficiales: list[str], alias: dict[str, str] | None = None):
        self.por_clave = {clave_municipio(m): m for m in oficiales}
        for a, m in (alias or {}).items():
            self.por_clave[clave_municipio(a)] = m

    def reconocer(self, valor: str) -> str | None:
        """Nombre oficial si el valor empieza por un municipio conocido (exacto o con errores pequeños)."""
        k = clave_municipio(valor)
        if not k:
            return None
        exactos = [c for c in self.por_clave if k.startswith(c)]
        if exactos:
            return self.por_clave[max(exactos, key=len)]
        # Errores de OCR ('SAN RAFAFL'): se compara cada municipio con el mismo largo del texto leído.
        mejor, puntaje = None, 0.0
        for c in self.por_clave:
            if len(c) >= 5:
                p = difflib.SequenceMatcher(None, c, k[:len(c)]).ratio()
                if p > puntaje or (p == puntaje and mejor and len(c) > len(mejor)):
                    mejor, puntaje = c, p
        return self.por_clave[mejor] if mejor and puntaje >= 0.85 else None

    def sugerir(self, valor: str) -> str:
        """El municipio oficial más parecido (menos estricto que reconocer), para proponerlo al corregir."""
        c = difflib.get_close_matches(clave_municipio(valor), self.por_clave, n=1, cutoff=0.6)
        return self.por_clave[c[0]] if c else ""

    def desde_texto(self, texto: str) -> tuple[str, bool]:
        """(municipio, reconocido). Sin reconocer devuelve lo leído, normalizado, para revisarlo."""
        m = RX_MUNICIPIO.search(texto)
        if not m:
            return "", False
        ventana = m.group(1).lstrip()
        if oficial := self.reconocer(ventana):
            return oficial, True
        leido = RX_FIN_MUNICIPIO.split(ventana, 1)[0]
        return " ".join(normalizar(leido).split()), False


def sede_desde_texto(texto: str) -> str:
    for rx in RX_SEDE:
        if (m := rx.search(texto)) and (nombre := " ".join(normalizar(m.group(1).strip(" :\"'“”|")).split())):
            return nombre
    return ""


def id_desde_nombre(nombre_archivo: str) -> str:
    n = normalizar(nombre_archivo)
    m = RX_ID.search(n) or RX_ID_TIPO.search(n)
    return str(int(m.group(1))) if m else ""


def tipo_desde_nombre(nombre_archivo: str, exigir_acta: bool = True) -> str:
    n = normalizar(nombre_archivo)
    if exigir_acta and not re.search(r"\bACTA\b", n):
        return ""
    return next((t for t in TIPOS if re.search(rf"\b{t}\b", n)), "")


# --- Estado persistente (para continuar tras un corte) ---

class Estado:
    """Registro de PDFs procesados: una línea JSON por PDF en _estado/estado.jsonl (la última gana)."""

    def __init__(self, raiz: Path):
        self.raiz = Path(raiz)
        self.dir = self.raiz / ESTADO_DIR
        (self.dir / "pdfs").mkdir(parents=True, exist_ok=True)
        (self.dir / "textos").mkdir(exist_ok=True)
        self.archivo = self.dir / "estado.jsonl"
        self.registros: dict[str, dict] = {}
        self.correcciones: dict[str, dict] = {}  # filas de CORRECCIONES.xlsx por hash del PDF
        if self.archivo.exists():
            for linea in self.archivo.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(linea)
                except json.JSONDecodeError:
                    continue  # última línea cortada por un apagón: ese PDF se vuelve a procesar
                self.registros[r["clave"]] = r
        # Actas ya tomadas por contenido + fecha de su carpeta: si ambos se repiten en la misma sede, es duplicado.
        self.por_dup: dict[str, dict[str, dict]] = collections.defaultdict(dict)
        for r in self.registros.values():
            if r.get("dup") and r["estado"] == "ACTA":
                self.por_dup[r["dup"]][r["clave"]] = r

    def guardar(self, rec: dict) -> None:
        self.registros[rec["clave"]] = rec
        if rec.get("dup") and rec["estado"] == "ACTA":
            self.por_dup[rec["dup"]][rec["clave"]] = rec
        with open(self.archivo, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def texto(self, sha: str) -> str:
        return (self.dir / "textos" / f"{sha}.txt").read_text(encoding="utf-8")


# --- Correcciones a mano (CORRECCIONES.xlsx) ---
# Una fila por PDF con problemas. Las columnas editables empiezan vacías: lo que se escriba en ellas
# reemplaza, en la siguiente ejecución, lo leído del PDF. La fila se reconoce por el hash del contenido.

COLUMNAS_CORRECCION = ["Archivo", "Problema", "Leído del PDF", "ID", "Fecha", "Municipio", "Municipio sugerido",
                       "Sede", "Tipo", "Ruta", "Hash"]
EDITABLES = ("ID", "Fecha", "Municipio", "Sede", "Tipo")
# Además, una columna por equipo de reglas.json (después de Tipo) con su serial; varios separados por coma.


def cargar_correcciones(ruta: Path) -> dict[str, dict]:
    """Filas de CORRECCIONES.xlsx por hash ({} si no existe). Lanza excepción si no se puede leer."""
    if not Path(ruta).exists():
        return {}
    from openpyxl import load_workbook

    libro = load_workbook(ruta, read_only=True)
    try:
        filas = libro.worksheets[0].iter_rows(values_only=True)
        cabecera = [str(c or "") for c in next(filas, ())]
        salida = {}
        for valores in filas:
            fila = {k: "" if v is None else v for k, v in zip(cabecera, valores)}
            if fila.get("Hash"):
                salida[str(fila["Hash"])] = fila
        return salida
    finally:
        libro.close()


def _correccion(estado: Estado, sha: str, archivo: str) -> dict:
    """Valores escritos a mano para este PDF, ya validados: id, fecha, municipio, sede, tipo."""
    fila = estado.correcciones.get(sha) or {}
    salida = {}
    if v := str(fila.get("ID", "")).strip().removesuffix(".0"):  # Excel puede guardar 155 como 155.0
        if v.isdigit():
            salida["id"] = str(int(v))
        else:
            log.warning("CORRECCIONES: ID no válido para %s: %r (se ignora)", archivo, v)
    if v := fila.get("Fecha"):
        if isinstance(v, dt.datetime):  # Excel convierte lo que parece fecha
            salida["fecha"] = v.date()
        elif isinstance(v, dt.date):
            salida["fecha"] = v
        elif f := fecha_desde_texto(str(v)):
            salida["fecha"] = f["fecha"]
        else:
            log.warning("CORRECCIONES: fecha no válida para %s: %r (use DD-MM-YYYY)", archivo, v)
    if v := str(fila.get("Tipo", "")).strip().upper():
        if v in TIPOS:
            salida["tipo"] = v
        else:
            log.warning("CORRECCIONES: tipo no válido para %s: %r (ALCANCE, ENTREGA o VISITA)", archivo, v)
    for campo in ("Municipio", "Sede"):
        if v := " ".join(normalizar(str(fila.get(campo, ""))).split()):
            salida[campo.lower()] = v
    if salida:
        log.info("%s: se aplica la corrección a mano %s", archivo, salida)
    return salida


def _equipos_corregidos(estado: Estado, sha: str, equipos: list[str]) -> dict[str, list[str]]:
    """{equipo: [seriales]} escritos a mano para este PDF en las columnas de equipos."""
    fila = estado.correcciones.get(sha) or {}
    salida = {}
    for nombre in equipos:
        texto = str(fila.get(nombre, "")).strip().removesuffix(".0")  # Excel guarda 240422511003 como número
        if seriales := [s.upper() for s in re.split(r"[,;\s]+", texto) if s]:
            salida[nombre] = seriales
    return salida


def escribir_correcciones(ruta: Path, existentes: dict[str, dict], nuevas: list[dict], vistos: set[str],
                          equipos: Sequence[str] = ()) -> Path:
    """Une las filas nuevas con las del archivo (conservando lo escrito a mano) y lo guarda.
    vistos: hashes analizados en esta ejecución; los que ya no tienen problemas quedan como 'sin problemas'.
    equipos: nombres de los equipos de reglas.json, una columna editable por cada uno."""
    editables = EDITABLES + tuple(equipos)
    columnas = COLUMNAS_CORRECCION[:-2] + list(equipos) + COLUMNAS_CORRECCION[-2:]  # Ruta y Hash al final
    filas = {h: dict(f) for h, f in existentes.items()}
    for h in vistos & filas.keys():
        filas[h]["Problema"] = "sin problemas en la última ejecución"
    for nueva in nuevas:
        previa = filas.get(nueva["Hash"], {})
        filas[nueva["Hash"]] = {**nueva, **{k: previa[k] for k in editables if previa.get(k) not in (None, "")}}
    from openpyxl import Workbook

    libro = Workbook()
    _hoja(libro, "Correcciones", columnas, [[f.get(c, "") for c in columnas] for f in filas.values()], primera=True)
    libro.worksheets[0].auto_filter.ref = libro.worksheets[0].dimensions
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    try:
        libro.save(ruta)
    except PermissionError:  # abierto en Excel: se guarda una copia para no perder las filas nuevas
        ruta = ruta.with_name(f"{ruta.stem}_{dt.datetime.now():%d-%m-%Y_%H-%M-%S}.xlsx")
        libro.save(ruta)
        log.warning("CORRECCIONES.xlsx está abierto; las filas nuevas quedaron en %s (cópielas al original)", ruta.name)
    return ruta


def clave_pdf(ruta: Path) -> str:
    # Ruta + tamaño: identifica el archivo sin leerlo (leerlo desde la nube lo descargaría).
    return f"{ruta.resolve()}|{ruta.stat().st_size}"


def buscar_pdfs(carpeta: Path, estado: Estado, excluir: Path | None = None) -> tuple[list[Path], list[Path]]:
    """(todos los PDF de la carpeta y subcarpetas, los que aún no se procesaron).
    Excluye la carpeta 'excluir' (por defecto la de salida) para no leer resultados de otras ejecuciones."""
    salida = Path(excluir or estado.raiz).resolve()
    # EXTRACCION_*: resultados de ejecuciones anteriores guardados dentro de las sedes (copias renombradas).
    todos = sorted(p for p in Path(carpeta).rglob("*") if p.suffix.lower() == ".pdf" and p.is_file()
                   and salida not in p.resolve().parents
                   and not any(d.upper().startswith("EXTRACCION_") for d in p.relative_to(carpeta).parts[:-1]))
    # Un PDF que no se pudo leer (p. ej. faltaba Tesseract para el OCR) se reintenta en cada ejecución.
    pendientes = [p for p in todos if (r := estado.registros.get(clave_pdf(p))) is None or r["estado"] == "PDF_NO_ABRE"]
    return todos, pendientes


def _municipio(leido: str, reconocido: bool, de_carpeta: dict, municipios: Municipios) -> tuple[str, bool]:
    """Municipio leído del acta o, si no es uno oficial, el de la carpeta de sede."""
    if not reconocido and de_carpeta.get("municipio"):
        oficial = municipios.reconocer(de_carpeta["municipio"])
        return (oficial, True) if oficial else (leido or de_carpeta["municipio"], False)
    return leido, reconocido


def _tipo_contenido(texto: str, datos: bytes = b"", ocr: bool = False) -> str:
    """Tipo según el título del PDF ('ACTA DE VISITA') en su texto. Con ocr, lee la primera página de un escaneado."""
    if ocr:
        if len(texto.strip()) >= 40:  # tiene texto y ya se revisó sin OCR
            return ""
        try:
            texto = ocr_pdf(datos, 1)
        except Exception as e:  # noqa: BLE001 - sin Tesseract: no es acta reconocible
            log.debug("sin título legible por OCR: %s", _err(e))
            return ""
    m = RX_TIPO_CONTENIDO.search(texto[:1500])
    return m.group(1).upper() if m else ""


def procesar_pdf(ruta: Path, base: Path, estado: Estado, municipios: Municipios) -> dict:
    """Extrae los datos de un PDF y los anota en el estado. Un error de lectura no se anota: se reintenta."""
    rec: dict[str, object] = {"clave": clave_pdf(ruta), "ruta": str(ruta), "archivo": ruta.name}
    datos = ruta.read_bytes()
    rec["sha"] = sha = hashlib.sha256(datos).hexdigest()
    # Carpetas desde la elegida hasta el PDF: si alguna es de sede (0155-SEDE155-MUNICIPIO-NOMBRE), aporta
    # el ID (manda sobre el nombre del archivo: 'ACTA_VISITA_2.pdf' suele ser el número de copia) y, si el
    # contenido no los trae, el municipio y la sede.
    carpetas = ruta.resolve().relative_to(Path(base).resolve().parent).parts[:-1]
    de_carpeta = next((i for p in reversed(carpetas) if (i := parsear_sede(p))), None) or {}
    id_nombre = id_desde_nombre(ruta.name)
    corr = _correccion(estado, sha, ruta.name)  # lo escrito a mano en CORRECCIONES.xlsx manda
    sede_id = corr.get("id") or de_carpeta.get("id") or id_nombre
    fecha_carpeta = fecha_desde_cadena(carpetas)
    # El mismo PDF bajo otra fecha de carpeta (p. ej. el alcance copiado a SOPORTE TECNICO/06_02_2026) es
    # otra acta de la sede; con la misma fecha (o sin ella) es una copia, salvo que sea de otra sede.
    rec["dup"] = f"{sha}|{fecha_carpeta.isoformat() if fecha_carpeta else ''}"
    iguales = [r for r in estado.por_dup[rec["dup"]].values() if r["clave"] != rec["clave"]]
    orig = next((r for r in iguales if not sede_id or r["id"] == sede_id), None)
    if not orig and (orig := next((r for r in iguales if not r["id"]), None)):
        # La copia ya tomada no tenía ID y esta sí: se completa con los datos de esta.
        municipio, oficial = _municipio(orig["municipio"], orig["municipio_oficial"], de_carpeta, municipios)
        orig.update(id=sede_id, municipio=municipio, municipio_oficial=oficial,
                    sede=orig["sede"] or de_carpeta.get("nombre", ""))
        estado.guardar(orig)
    if orig:
        rec.update(estado="DUPLICADO", motivo=f"idéntico a {orig['ruta']}")
        estado.guardar(rec)
        return rec

    try:  # antes del tipo: un PDF dañado o sin descargar de la nube no es 'no es acta', se reintenta
        nativo = texto_pdf(datos, usar_ocr=False)
    except Exception as e:  # noqa: BLE001
        rec.update(estado="PDF_NO_ABRE", motivo=f"no se pudo leer el PDF: {_err(e)}")
        estado.guardar(rec)
        return rec
    # Nombre sin 'ACTA <tipo>': título del contenido; si no, el nombre sin la palabra ACTA ('VISITA 155.pdf');
    # si es un escaneado ('scan001.pdf'), OCR solo de la primera página (el OCR es lo lento).
    tipo = (corr.get("tipo") or tipo_desde_nombre(ruta.name) or _tipo_contenido(nativo)
            or tipo_desde_nombre(ruta.name, exigir_acta=False) or _tipo_contenido(nativo, datos, ocr=True))
    if not tipo:
        rec.update(estado="NO_ES_ACTA", motivo="el nombre y el título no indican acta de alcance/entrega/visita")
        estado.guardar(rec)
        return rec

    try:
        texto = texto_pdf(datos)
        fecha = None
        if f := corr.get("fecha"):
            fecha, fuente_f = f, "CORRECCION"
        elif f := fecha_carpeta or fecha_desde_nombre(ruta.name):
            fecha, fuente_f = f, "CARPETA/NOMBRE"
        elif pdf := extraer_fecha_pdf(datos):
            fecha, fuente_f = pdf["fecha"], pdf["fuente"]
        else:
            fuente_f = ""
    except Exception as e:  # noqa: BLE001
        rec.update(estado="PDF_NO_ABRE", tipo=tipo, motivo=f"no se pudo leer el PDF: {_err(e)}")
        estado.guardar(rec)
        return rec

    if m := corr.get("municipio"):
        oficial = municipios.reconocer(m)
        municipio, reconocido = (oficial, True) if oficial else (m, False)
    else:
        municipio, reconocido = _municipio(*municipios.desde_texto(texto), de_carpeta, municipios)
    dane = m.group(1) if (m := RX_DANE.search(texto)) else ""
    (estado.dir / "textos" / f"{sha}.txt").write_text(texto, encoding="utf-8")
    (estado.dir / "pdfs" / f"{sha}.pdf").write_bytes(datos)  # se mueve a su sede en reorganizar()
    if id_nombre and id_nombre != sede_id and not corr.get("id"):
        rec["aviso"] = f"el nombre indica la sede {id_nombre} y la carpeta la {sede_id}: se usó la carpeta"
    rec.update(estado="ACTA", tipo=tipo, id=sede_id, dane=dane, ocr=necesita_ocr(nativo),
               municipio=municipio, municipio_oficial=reconocido,
               sede=corr.get("sede") or sede_desde_texto(texto) or de_carpeta.get("nombre", ""),
               fecha=fecha.isoformat() if fecha else "", fuente_fecha=fuente_f, ubicacion="")
    estado.guardar(rec)  # al final: si se corta antes, el PDF se procesa de nuevo
    log.info("%s -> %s ID=%s municipio=%s%s sede=%s fecha=%s", ruta.name, tipo, rec["id"] or "?",
             municipio or "?", "" if reconocido else " (no reconocido)", rec["sede"] or "?", rec["fecha"] or "?")
    return rec


# --- Reorganización y reportes ---

def _seguro(texto: str, largo: int = 60) -> str:
    """Nombre válido para carpeta/archivo de Windows."""
    limpio = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", texto).strip(" .")
    return "_".join(limpio.split())[:largo] or "SIN_NOMBRE"


def _agrupar(actas: list[dict]) -> dict[str, list[dict]]:
    """Agrupa por sede. Un acta sin ID toma el de otra con el mismo DANE y/o el mismo municipio y nombre de
    sede, solo si apuntan a un único ID: con varias candidatas queda sin ID y se anotan en 'candidatas'."""
    por_dane, por_nombre = collections.defaultdict(set), collections.defaultdict(set)

    def nombre(r):  # con el municipio o la sede sin leer no se puede comparar
        return (clave_municipio(r["municipio"]), _clave_sede(r["sede"])) if r["municipio"] and r["sede"] else None

    for r in actas:
        if r["id"]:
            por_dane[r["dane"]].add(r["id"])
            por_nombre[nombre(r)].add(r["id"])
    grupos = collections.defaultdict(list)
    for r in actas:
        ids_dane = por_dane.get(r["dane"], set()) if r["dane"] else set()
        ids_nombre = por_nombre.get(nombre(r), set()) if nombre(r) else set()
        comunes = ids_dane & ids_nombre
        ids = comunes or ids_dane | ids_nombre
        r["id_final"] = r["id"] or (next(iter(ids)) if len(ids) == 1 else "")
        r["candidatas"] = [] if r["id_final"] else sorted(ids, key=int)
        # Sin ID ni nombre legible, cada PDF va aparte: juntarlos mezclaría equipos de sedes distintas.
        grupos[r["id_final"] or f"SINID|{nombre(r) or r['sha']}"].append(r)
    return grupos


def _unificar_no_reconocidos(actas: list[dict]) -> None:
    """Municipios fuera de la lista oficial: los parecidos ('SN RAFAEL', 'SAN RAFEL') se unen en uno."""
    canon: list[str] = []
    for r in actas:
        if r["municipio_oficial"] or not r["municipio"]:
            continue
        k = clave_municipio(r["municipio"])
        igual = next((c for c in canon if difflib.SequenceMatcher(None, clave_municipio(c), k).ratio() >= 0.85), None)
        if igual:
            r["municipio"] = igual
        else:
            canon.append(r["municipio"])


def _mas_comun(valores: list[str]) -> str:
    valores = [v for v in valores if v]
    return collections.Counter(valores).most_common(1)[0][0] if valores else ""


_ARTICULOS = {"EL", "LA", "LOS", "LAS", "DE", "DEL"}


def _clave_sede(nombre: str) -> str:
    """'C. E. R CHOCO' = 'C.E.R. EL CHOCO': sin tildes, puntuación, espacios ni artículos."""
    return "".join(p for p in re.findall(r"[A-Z0-9]+", normalizar(nombre)) if p not in _ARTICULOS)


def _nombre_sede(grupo: list[dict]) -> tuple[str, set[str]]:
    """Nombre de la sede y, si de verdad difieren, una versión de cada nombre distinto. Los leídos de un PDF
    digital mandan: los del OCR traen letras cambiadas ('CENTRO ENVCAAR VO DUYEN')."""
    leidos = [r["sede"] for r in grupo if r["sede"]]
    confiables = [r["sede"] for r in grupo if r["sede"] and not r.get("ocr")] or leidos
    if not confiables:
        return "", set()
    clave = _mas_comun([_clave_sede(n) for n in confiables])
    variantes = {_clave_sede(n): n for n in confiables}
    return _mas_comun([n for n in leidos if _clave_sede(n) == clave]), set(variantes.values())


def _mover(estado: Estado, r: dict, carpeta: Path, info: dict) -> None:
    """Pone el PDF del acta en la carpeta de su sede, sin pisar nunca otro archivo."""
    candidatos = ([estado.raiz / r["ubicacion"]] if r["ubicacion"] else []) + [estado.dir / "pdfs" / f"{r['sha']}.pdf"]
    actual = next((p for p in candidatos if p.exists()), None)
    if actual is None:
        log.warning("No se encontró el PDF de %s (%s): se omite", r["archivo"], candidatos[0])
        r["ubicacion"] = ""
        return
    if actual.parent == carpeta:
        return
    carpeta.mkdir(parents=True, exist_ok=True)
    usados = {p.name for p in carpeta.iterdir()}  # incluye archivos que aún no se han movido de aquí
    # La sede viene del texto/OCR del acta: puede traer comillas, ':' o '?', que Windows no admite en un archivo.
    sede = {**info, "nombre": _seguro(info["nombre"]) if info["nombre"] else ""}
    destino = carpeta / _nombre_salida(r["tipo"], sede, usados)
    if actual.parent == estado.dir / "pdfs":  # copia: dos actas con otra fecha de carpeta comparten el PDF
        shutil.copy2(actual, destino)
    else:
        shutil.move(str(actual), str(destino))
    anterior = actual.parent
    r["ubicacion"] = str(destino.relative_to(estado.raiz))
    estado.guardar(r)
    # La sede cambió de carpeta (p. ej. se conoció su municipio): se borran las carpetas que quedaron vacías.
    for d in (anterior, anterior.parent):
        if d != estado.dir / "pdfs" and estado.raiz in d.parents and d.exists() and not any(d.iterdir()):
            d.rmdir()


def reorganizar(estado: Estado, reglas: dict) -> dict:
    """Arma la estructura MUNICIPIO/ID_SEDE con todo lo procesado y escribe el reporte general.
    Devuelve {'sedes': n, 'reporte': ruta del Excel general}."""
    actas = [r for r in estado.registros.values() if r["estado"] == "ACTA"]
    _unificar_no_reconocidos(actas)
    grupos = _agrupar(actas)
    ids_por_pdf = collections.defaultdict(set)
    for r in actas:
        if r["id_final"]:
            ids_por_pdf[r["sha"]].add(r["id_final"])
    municipios = Municipios(reglas.get("municipios", []), reglas.get("alias_municipios"))
    correcciones: dict[str, dict] = {}  # filas para CORRECCIONES.xlsx, por hash
    nombres_equipos = [e["nombre"] for e in reglas.get("equipos", [])]
    for r in estado.registros.values():
        if r["estado"] == "NO_ES_ACTA":
            _por_corregir(correcciones, r, ["no parece un acta: si lo es, escribe el Tipo (ALCANCE, ENTREGA o VISITA)"])
    sedes, libros = 0, []  # libros: EQUIPOS_<ID>.xlsx de cada sede, ordenados por municipio y sede
    pendientes = []  # hoja 'Revisar' del reporte general: lo mismo que el INFORME de cada sede
    for _, grupo in sorted(grupos.items(), key=lambda kv: (
            normalizar(_mas_comun([r["municipio"] for r in kv[1]])), _mas_comun([r["sede"] for r in kv[1]]), kv[0])):
        oficiales = [r["municipio"] for r in grupo if r["municipio_oficial"]]
        municipio = _mas_comun(oficiales) or _mas_comun([r["municipio"] for r in grupo])
        sede_id = grupo[0]["id_final"]
        nombre, nombres = _nombre_sede(grupo)
        revisar = []
        if not sede_id:
            revisar.append("sin ID en el nombre de los archivos")
        if candidatas := sorted({c for r in grupo for c in r["candidatas"]}, key=int):
            revisar.append(f"puede ser de las sedes {', '.join(candidatas)}: no se asignó a ninguna")
        if not municipio:
            revisar.append("municipio no encontrado en las actas")
        elif not oficiales:
            revisar.append(f"municipio '{municipio}' no está en la lista oficial")
        # Con un municipio oficial, uno ilegible del OCR ('A8E PP EH') no se usa ni es un conflicto.
        if len(distintos := set(oficiales) or {r["municipio"] for r in grupo if r["municipio"]}) > 1:
            revisar.append("las actas indican municipios distintos: " + ", ".join(sorted(distintos)))
        if len(nombres) > 1:
            revisar.append("las actas indican nombres de sede distintos: " + ", ".join(sorted(nombres)))
        revisar += [f"{r['archivo']}: sin fecha" for r in grupo if not r["fecha"]]
        revisar += [f"{r['archivo']}: {r['aviso']}" for r in grupo if r.get("aviso")]
        revisar += [f"{r['archivo']}: el mismo PDF también está en la sede {', '.join(sorted(otras, key=int))}"
                    for r in grupo if sede_id and (otras := ids_por_pdf[r["sha"]] - {sede_id})]
        for r in grupo:  # los mismos problemas, por PDF y con qué escribir en CORRECCIONES.xlsx
            p = []
            if not sede_id:
                p.append("sin ID: escribe el ID" + (f" (puede ser de las sedes {', '.join(r['candidatas'])})"
                                                     if r["candidatas"] else ""))
            if not municipio:
                p.append("municipio no encontrado: escribe el Municipio")
            elif not oficiales:
                p.append(f"municipio '{municipio}' no está en la lista oficial: revisa el Municipio sugerido")
            elif r["municipio_oficial"] and r["municipio"] != municipio:
                p.append(f"municipio distinto al de las otras actas de la sede ({municipio}): corrige el Municipio")
            if len(nombres) > 1 and r["sede"]:  # todas: en un empate el elegido puede ser el mal leído por OCR
                p.append(f"las actas de la sede traen nombres distintos ({' / '.join(sorted(nombres))}): "
                         "escribe la Sede correcta")
            if not r["fecha"]:
                p.append("sin fecha: escribe la Fecha (DD-MM-YYYY)")
            if r.get("aviso"):
                p.append(f"{r['aviso']}; si no es la correcta, escribe el ID")
            if sede_id and (otras := ids_por_pdf[r["sha"]] - {sede_id}):
                p.append(f"el mismo PDF también está en la sede {', '.join(sorted(otras, key=int))}: "
                         "escribe el ID de la sede correcta")
            if p:
                _por_corregir(correcciones, r, p, municipios.sugerir(r["municipio"] or municipio)
                              if not r["municipio_oficial"] else "")

        mun_carpeta = _seguro(normalizar(municipio).replace(" ", "_")) if municipio else "SIN_MUNICIPIO"
        sede_carpeta = _seguro(f"{sede_id or 'SIN_ID'}_{nombre or 'SIN_NOMBRE'}")
        if not sede_id and not (municipio and nombre):  # un PDF por carpeta: el nombre del archivo ayuda a ubicarlo
            sede_carpeta = _seguro(f"SIN_ID_{Path(grupo[0]['archivo']).stem}", 45) + f"_{grupo[0]['sha'][:8]}"
        carpeta = estado.raiz / mun_carpeta / sede_carpeta
        # 'carpeta' es la columna Carpeta del Excel: con el municipio, el consolidado se lee agrupado.
        info = {"id": sede_id or "SIN_ID", "nombre": nombre, "municipio": municipio,
                "carpeta": f"{mun_carpeta}\\{sede_carpeta}"}

        res = ResultadoSede(info=info)
        textos, corregidos, por_archivo = {}, {}, {}
        for r in sorted(grupo, key=lambda r: (r["fecha"] or "9999", r["ruta"])):
            fecha = dt.date.fromisoformat(r["fecha"]) if r["fecha"] else None
            _mover(estado, r, carpeta, info)
            if not r["ubicacion"]:
                continue
            archivo = Path(r["ubicacion"]).name
            textos[archivo] = estado.texto(r["sha"])
            por_archivo[archivo] = r
            if manual := _equipos_corregidos(estado, r["sha"], nombres_equipos):
                corregidos[archivo] = manual
            fila = {c: "" for c in COLUMNAS}
            # Sin carpetas de origen: las visitas y los alcances se leen como soportes (sus observaciones
            # describen cambios de serial); la entrega es la instalación original.
            fila.update(ID_SEDE=info["id"], NOMBRE_SEDE=nombre, MUNICIPIO=municipio, TIPO_ACTA=r["tipo"],
                        TIPO_SOPORTE="DESPUES_DOCUMENTOS" if r["tipo"] == "ENTREGA" else "SOPORTE_TECNICO",
                        NOMBRE_ORIGINAL=r["archivo"], NOMBRE_NORMALIZADO=archivo, RUTA_ORIGEN=r["ruta"],
                        FECHA_ACTA=fecha.strftime("%d-%m-%Y") if fecha else "FECHA_PENDIENTE",
                        HASH_SHA256=r["sha"], ESTADO="OK")
            res.filas.append(fila)

        ocr = {a for a, r in por_archivo.items() if r.get("ocr")}
        archivos = dict(_tablas_equipos(res, reglas, textos, corregidos, ocr)) if nombres_equipos else {}
        for archivo, problemas in res.por_corregir.items():  # seriales que faltan: columnas de equipos
            _por_corregir(correcciones, por_archivo[archivo], problemas)
        revisar += res.avisos  # equipos sin serial legible, cambios de serial dudosos, actas ilegibles
        pendientes += [[info["id"], info["carpeta"], x] for x in revisar]
        # INFORME_<ID>.txt de siempre (cambios entre actas) + los errores e inconsistencias de los PDF de la sede.
        nombre_informe = f"INFORME_{info['id']}.txt"
        informe = archivos.get(nombre_informe) or \
            f"INFORME DE EQUIPOS - SEDE {info['id']}\r\nSin acta de alcance/entrega con equipos.\r\n".encode("utf-8-sig")
        informe += ("\r\nERRORES E INCONSISTENCIAS A REVISAR\r\n"
                    + "".join(f"  - {x}\r\n" for x in revisar or ["ninguna"])).encode("utf-8")
        archivos[nombre_informe] = informe
        carpeta.mkdir(parents=True, exist_ok=True)
        for nombre_archivo, datos in archivos.items():
            try:
                (carpeta / nombre_archivo).write_bytes(datos)
            except OSError as e:  # p. ej. el Excel está abierto
                log.warning("No se pudo escribir %s: %s", carpeta / nombre_archivo, _err(e))
        if libro := archivos.get(f"EQUIPOS_{info['id']}.xlsx"):
            libros.append(libro)
        sedes += bool(sede_id or (municipio and nombre))  # un PDF sin identificar no es una sede

    sin_clasificar = [[r["ruta"], r["estado"], r.get("motivo", "")] for r in estado.registros.values()
                      if r["estado"] in ("NO_ES_ACTA", "PDF_NO_ABRE", "DUPLICADO")]
    reporte = escribir_reporte_general(estado.raiz, libros, sin_clasificar, pendientes)
    return {"sedes": sedes, "reporte": reporte, "correcciones": list(correcciones.values()),
            "equipos": nombres_equipos}


def _por_corregir(correcciones: dict[str, dict], r: dict, problemas: list[str], sugerido: str = "") -> None:
    """Anota un PDF con problemas; si el mismo PDF está en varias rutas, junta sus problemas en una fila."""
    leido = " | ".join(x for x in (
        f"ID {r['id']}" if r.get("id") else "",
        dt.date.fromisoformat(r["fecha"]).strftime("%d-%m-%Y") if r.get("fecha") else "",
        r.get("municipio", ""), r.get("sede", ""), r.get("tipo", "")) if x)
    if fila := correcciones.get(r["sha"]):
        fila["Problema"] = "; ".join(dict.fromkeys(fila["Problema"].split("; ") + problemas))
        fila["Ruta"] += f"\n{r['ruta']}"
        return
    correcciones[r["sha"]] = {"Archivo": r["archivo"], "Problema": "; ".join(problemas), "Leído del PDF": leido,
                              "Municipio sugerido": sugerido, "Ruta": r["ruta"], "Hash": r["sha"]}


def reporte_general_bytes(libros: list[bytes], sin_clasificar: list[list], revisar: Sequence[list] = ()) -> bytes:
    """El consolidado de siempre (Final, Equipos, Cambios de serial, Observaciones: todas las sedes una debajo
    de otra, en el orden recibido), los PDF sin clasificar y lo que hay que revisar de cada sede."""
    from openpyxl import Workbook, load_workbook

    libro = load_workbook(io.BytesIO(excel_consolidado(libros))) if libros else Workbook()
    _hoja(libro, "Sin clasificar", ["Archivo", "Estado", "Motivo"], sin_clasificar, primera=not libros)
    _hoja(libro, "Revisar", ["ID", "Carpeta", "Nota"], list(revisar))
    for hoja in libro.worksheets:
        if hoja.max_row > 1:
            hoja.auto_filter.ref = hoja.dimensions  # filtros en cada columna
    buf = io.BytesIO()
    libro.save(buf)
    return buf.getvalue()


def escribir_reporte_general(raiz: Path, libros: list[bytes], sin_clasificar: list[list],
                             revisar: Sequence[list] = ()) -> Path:
    datos = reporte_general_bytes(libros, sin_clasificar, revisar)
    destino = Path(raiz) / "REPORTE_GENERAL.xlsx"
    destino.parent.mkdir(parents=True, exist_ok=True)  # la carpeta pudo borrarse o moverse mientras se analizaba
    try:
        destino.write_bytes(datos)
    except PermissionError:  # el usuario lo tiene abierto en Excel: se escribe una copia con fecha
        destino = destino.with_name(f"REPORTE_GENERAL_{dt.datetime.now():%d-%m-%Y_%H-%M-%S}.xlsx")
        destino.write_bytes(datos)
        log.warning("REPORTE_GENERAL.xlsx está abierto; se escribió %s", destino.name)
    return destino
