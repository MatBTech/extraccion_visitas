"""Extracción de una carpeta con actas de muchas sedes y municipios: PDFs sueltos o en carpetas de sede.

1. Cada PDF se procesa una sola vez (texto u OCR, tipo, ID, municipio, sede, fecha). El resultado se anota
   línea a línea en _estado/estado.jsonl, así se puede procesar por partes sin repetir.
2. reorganizar() agrupa todo lo procesado en <raiz>/<MUNICIPIO>/<ID>_<SEDE>/ con las actas,
   EQUIPOS_<ID>.xlsx (cambios de serial) e INFORME_<ID>.txt (cambios entre actas + errores e inconsistencias),
   y arma <raiz>/REPORTE_GENERAL.xlsx: los EQUIPOS de todas las sedes juntos, por municipio y sede,
   y los PDF sin clasificar.

El ID de la sede sale del nombre del archivo o de una carpeta de sede (0155-SEDE155-…); municipio y sede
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
from pathlib import Path

from .equipos import _hoja, excel_consolidado
from .fechas import extraer_fecha_pdf, texto_pdf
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
RX_SEDE = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    r"NOMBRE\s+INSTITUCI[OÓ]N\s+O\s+SEDE\s+EDUCATIVA\s*:?\s*(.{1,80}?)\s*(?:NOMBRE\s+COMPLETO|\n)",
    r"NOMBRE\s+SEDE\s+EDUCATIVA\s*:?\s*(.{1,80}?)\s*(?:NOMBRE\s+COMPLETO|\n)",
    r"NOMBRE\s+DEL\s+ESTABLECIMIENTO\s*:?\s*(.{1,80}?)\s*(?:ACTIVIDAD|\n)",
    r"NOMBRE\s+DE\s+LA\s+INSTITUCI[OÓ]N\s*:\s*(.{1,80}?)\s*(?:MUNICIPIO|\n)",
)]
RX_TIPO_CONTENIDO = re.compile(r"ACTA\s*(?:DE\s+|_)?(ALCANCE|ENTREGA|VISITA)", re.IGNORECASE)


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
        if (m := rx.search(texto)) and (nombre := " ".join(normalizar(m.group(1).strip(" :\"'“”")).split())):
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
        if self.archivo.exists():
            for linea in self.archivo.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(linea)
                except json.JSONDecodeError:
                    continue  # última línea cortada por un apagón: ese PDF se vuelve a procesar
                self.registros[r["clave"]] = r
        # Actas ya tomadas por contenido + fecha de su carpeta: lo que se repite con ambos es duplicado.
        self.por_dup = {r["dup"]: r for r in self.registros.values() if r.get("dup") and r["estado"] == "ACTA"}

    def guardar(self, rec: dict) -> None:
        self.registros[rec["clave"]] = rec
        if rec.get("dup") and rec["estado"] == "ACTA":
            self.por_dup.setdefault(rec["dup"], rec)
        with open(self.archivo, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def texto(self, sha: str) -> str:
        return (self.dir / "textos" / f"{sha}.txt").read_text(encoding="utf-8")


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


def procesar_pdf(ruta: Path, base: Path, estado: Estado, municipios: Municipios) -> dict:
    """Extrae los datos de un PDF y los anota en el estado. Un error de lectura no se anota: se reintenta."""
    rec: dict[str, object] = {"clave": clave_pdf(ruta), "ruta": str(ruta), "archivo": ruta.name}
    datos = ruta.read_bytes()
    rec["sha"] = sha = hashlib.sha256(datos).hexdigest()
    # Carpetas desde la elegida hasta el PDF: si alguna es de sede (0155-SEDE155-MUNICIPIO-NOMBRE), aporta
    # ID, municipio y sede cuando el nombre del archivo o el contenido no los traen.
    carpetas = ruta.resolve().relative_to(Path(base).resolve().parent).parts[:-1]
    de_carpeta = next((i for p in reversed(carpetas) if (i := parsear_sede(p))), None) or {}
    fecha_carpeta = fecha_desde_cadena(carpetas)
    # El mismo PDF bajo otra fecha de carpeta (p. ej. el alcance copiado a SOPORTE TECNICO/06_02_2026) es
    # otra acta de la sede; con la misma fecha (o sin ella) es una copia.
    rec["dup"] = f"{sha}|{fecha_carpeta.isoformat() if fecha_carpeta else ''}"
    if (orig := estado.por_dup.get(rec["dup"])) and orig["clave"] != rec["clave"]:
        rec.update(estado="DUPLICADO", motivo=f"idéntico a {orig['ruta']}")
        estado.guardar(rec)
        return rec

    tipo = tipo_desde_nombre(ruta.name)
    if not tipo:  # nombre sin 'ACTA <tipo>': se mira el título del contenido (sin OCR, para no tardar)
        try:
            m = RX_TIPO_CONTENIDO.search(texto_pdf(datos, usar_ocr=False)[:1500])
        except Exception:  # noqa: BLE001
            m = None
        # Escaneado sin texto cuyo nombre trae el tipo sin la palabra ACTA ('VISITA 155.pdf').
        tipo = m.group(1).upper() if m else tipo_desde_nombre(ruta.name, exigir_acta=False)
        if not tipo:
            rec.update(estado="NO_ES_ACTA", motivo="el nombre y el título no indican acta de alcance/entrega/visita")
            estado.guardar(rec)
            return rec

    try:
        texto = texto_pdf(datos)
        fecha = None
        if f := fecha_carpeta or fecha_desde_nombre(ruta.name):
            fecha, fuente_f = f, "CARPETA/NOMBRE"
        elif pdf := extraer_fecha_pdf(datos):
            fecha, fuente_f = pdf["fecha"], pdf["fuente"]
        else:
            fuente_f = ""
    except Exception as e:  # noqa: BLE001
        rec.update(estado="PDF_NO_ABRE", tipo=tipo, motivo=f"no se pudo leer el PDF: {_err(e)}")
        estado.guardar(rec)
        return rec

    municipio, reconocido = municipios.desde_texto(texto)
    if not reconocido and de_carpeta.get("municipio"):
        oficial = municipios.reconocer(de_carpeta["municipio"])
        municipio, reconocido = (oficial, True) if oficial else (municipio or de_carpeta["municipio"], False)
    dane = m.group(1) if (m := RX_DANE.search(texto)) else ""
    (estado.dir / "textos" / f"{sha}.txt").write_text(texto, encoding="utf-8")
    (estado.dir / "pdfs" / f"{sha}.pdf").write_bytes(datos)  # se mueve a su sede en reorganizar()
    rec.update(estado="ACTA", tipo=tipo, id=id_desde_nombre(ruta.name) or de_carpeta.get("id", ""), dane=dane,
               municipio=municipio, municipio_oficial=reconocido,
               sede=sede_desde_texto(texto) or de_carpeta.get("nombre", ""),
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
    """Agrupa por sede. Sin ID en el nombre del archivo se usa el ID de otra acta con el mismo DANE,
    o con el mismo municipio y nombre de sede (solo si ese nombre apunta a un único ID)."""
    por_dane, por_nombre = {}, collections.defaultdict(set)
    for r in actas:
        if r["id"]:
            if r["dane"]:
                por_dane[r["dane"]] = r["id"]
            por_nombre[(clave_municipio(r["municipio"]), r["sede"])].add(r["id"])
    grupos = collections.defaultdict(list)
    for r in actas:
        ids = por_nombre.get((clave_municipio(r["municipio"]), r["sede"]), set())
        r["id_final"] = r["id"] or por_dane.get(r["dane"]) or (next(iter(ids)) if len(ids) == 1 else "")
        grupos[r["id_final"] or f"SINID|{clave_municipio(r['municipio'])}|{r['sede']}"].append(r)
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


def _mover(estado: Estado, r: dict, carpeta: Path, info: dict, fecha) -> None:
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
    destino = carpeta / _nombre_salida(r["tipo"], sede, fecha, usados)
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
    sedes, libros = 0, []  # libros: EQUIPOS_<ID>.xlsx de cada sede, ordenados por municipio y sede
    for clave, grupo in sorted(_agrupar(actas).items(), key=lambda kv: (
            normalizar(_mas_comun([r["municipio"] for r in kv[1]])), _mas_comun([r["sede"] for r in kv[1]]), kv[0])):
        oficiales = [r["municipio"] for r in grupo if r["municipio_oficial"]]
        municipio = _mas_comun(oficiales) or _mas_comun([r["municipio"] for r in grupo])
        sede_id = grupo[0]["id_final"]
        nombre = _mas_comun([r["sede"] for r in grupo])
        revisar = []
        if not sede_id:
            revisar.append("sin ID en el nombre de los archivos")
        if not municipio:
            revisar.append("municipio no encontrado en las actas")
        elif not oficiales:
            revisar.append(f"municipio '{municipio}' no está en la lista oficial")
        if len(distintos := {r["municipio"] for r in grupo if r["municipio"]}) > 1:
            revisar.append("las actas indican municipios distintos: " + ", ".join(sorted(distintos)))
        if len(nombres := {r["sede"] for r in grupo if r["sede"]}) > 1:
            revisar.append("las actas indican nombres de sede distintos: " + ", ".join(sorted(nombres)))
        revisar += [f"{r['archivo']}: sin fecha" for r in grupo if not r["fecha"]]

        mun_carpeta = _seguro(normalizar(municipio).replace(" ", "_")) if municipio else "SIN_MUNICIPIO"
        sede_carpeta = _seguro(f"{sede_id or 'SIN_ID'}_{nombre or 'SIN_NOMBRE'}")
        carpeta = estado.raiz / mun_carpeta / sede_carpeta
        # 'carpeta' es la columna Carpeta del Excel: con el municipio, el consolidado se lee agrupado.
        info = {"id": sede_id or "SIN_ID", "nombre": nombre, "municipio": municipio,
                "carpeta": f"{mun_carpeta}\\{sede_carpeta}"}

        res = ResultadoSede(info=info)
        textos = {}
        for r in sorted(grupo, key=lambda r: (r["fecha"] or "9999", r["ruta"])):
            fecha = dt.date.fromisoformat(r["fecha"]) if r["fecha"] else None
            _mover(estado, r, carpeta, info, fecha)
            if not r["ubicacion"]:
                continue
            archivo = Path(r["ubicacion"]).name
            textos[archivo] = estado.texto(r["sha"])
            fila = {c: "" for c in COLUMNAS}
            # Sin carpetas de origen: las visitas y los alcances se leen como soportes (sus observaciones
            # describen cambios de serial); la entrega es la instalación original.
            fila.update(ID_SEDE=info["id"], NOMBRE_SEDE=nombre, MUNICIPIO=municipio, TIPO_ACTA=r["tipo"],
                        TIPO_SOPORTE="DESPUES_DOCUMENTOS" if r["tipo"] == "ENTREGA" else "SOPORTE_TECNICO",
                        NOMBRE_ORIGINAL=r["archivo"], NOMBRE_NORMALIZADO=archivo, RUTA_ORIGEN=r["ruta"],
                        FECHA_ACTA=fecha.strftime("%d-%m-%Y") if fecha else "FECHA_PENDIENTE",
                        HASH_SHA256=r["sha"], ESTADO="OK")
            res.filas.append(fila)

        archivos = dict(_tablas_equipos(res, reglas, textos)) if reglas.get("equipos") else {}
        revisar += [f"cambio de serial: {f[-1]}" for f in res.final if f[-1] != "OK"]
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
        sedes += 1

    sin_clasificar = [[r["ruta"], r["estado"], r.get("motivo", "")] for r in estado.registros.values()
                      if r["estado"] in ("NO_ES_ACTA", "PDF_NO_ABRE", "DUPLICADO")]
    reporte = escribir_reporte_general(estado.raiz, libros, sin_clasificar)
    return {"sedes": sedes, "reporte": reporte}


def reporte_general_bytes(libros: list[bytes], sin_clasificar: list[list]) -> bytes:
    """El consolidado de siempre (Final, Equipos, Cambios de serial, Observaciones: todas las sedes una debajo
    de otra, en el orden recibido) y al final los PDF sin clasificar."""
    from openpyxl import Workbook, load_workbook

    libro = load_workbook(io.BytesIO(excel_consolidado(libros))) if libros else Workbook()
    _hoja(libro, "Sin clasificar", ["Archivo", "Estado", "Motivo"], sin_clasificar, primera=not libros)
    for hoja in libro.worksheets:
        if hoja.max_row > 1:
            hoja.auto_filter.ref = hoja.dimensions  # filtros en cada columna
    buf = io.BytesIO()
    libro.save(buf)
    return buf.getvalue()


def escribir_reporte_general(raiz: Path, libros: list[bytes], sin_clasificar: list[list]) -> Path:
    datos = reporte_general_bytes(libros, sin_clasificar)
    destino = Path(raiz) / "REPORTE_GENERAL.xlsx"
    destino.parent.mkdir(parents=True, exist_ok=True)  # la carpeta pudo borrarse o moverse mientras se analizaba
    try:
        destino.write_bytes(datos)
    except PermissionError:  # el usuario lo tiene abierto en Excel: se escribe una copia con fecha
        destino = destino.with_name(f"REPORTE_GENERAL_{dt.datetime.now():%d-%m-%Y_%H-%M-%S}.xlsx")
        destino.write_bytes(datos)
        log.warning("REPORTE_GENERAL.xlsx está abierto; se escribió %s", destino.name)
    return destino
