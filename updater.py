"""Actualizador sin Git: descarga la última Release publicada en GitHub y la aplica con respaldo y rollback.

Solo usa la biblioteca estándar, así funciona aunque falte alguna librería de la aplicación.
Flujo: releases/latest -> tag -> commit SHA -> zip de ese SHA -> validar -> aplicar solo lo que cambió.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlparse

RAIZ = Path(__file__).resolve().parent
REPO = "MatBTech/extraccion_visitas"  # único origen permitido
API = f"https://api.github.com/repos/{REPO}"
HOSTS = {"api.github.com", "codeload.github.com"}  # el zip redirige a codeload
MAX_ZIP = 50 * 1024 * 1024
# Nunca se escriben ni se borran: entorno, datos, configuración local y estado del actualizador.
CONSERVAR = {".git", ".venv", ".update", "logs", "tessdata", "EXTRACCION_ACTAS", ".env", "config.json", "version.json"}
OBLIGATORIOS = ("launcher.py", "updater.py", "core/__init__.py", "local/extraer_local.py")


class ErrorActualizacion(Exception):
    pass


def _abrir(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "extraccion-visitas-updater"})
    resp = urllib.request.urlopen(req, timeout=timeout)  # HTTPS con verificación de certificado por defecto
    final = urlparse(resp.geturl())
    if final.scheme != "https" or final.hostname not in HOSTS:
        resp.close()
        raise ErrorActualizacion(f"origen no permitido: {final.hostname}")
    return resp


def _json(url: str) -> dict:
    with _abrir(url, 10) as r:
        return json.load(r)


def _descargar(url: str, destino: Path) -> None:
    total = 0
    with _abrir(url, 60) as r, open(destino, "wb") as f:
        esperado = r.headers.get("Content-Length")
        while bloque := r.read(65536):
            total += len(bloque)
            if total > MAX_ZIP:
                raise ErrorActualizacion("la descarga supera el tamaño máximo")
            f.write(bloque)
    if esperado and int(esperado) != total:
        raise ErrorActualizacion("descarga incompleta")


def _leer_release(zip_path: Path, sha: str) -> dict[str, bytes]:
    """Valida el zip y devuelve {ruta relativa: contenido}, sin las rutas a conservar. No ejecuta nada."""
    archivos = {}
    with zipfile.ZipFile(zip_path) as z:
        if z.testzip() is not None:
            raise ErrorActualizacion("zip dañado")
        for info in z.infolist():
            if info.is_dir():
                continue
            if "\\" in info.filename or ":" in info.filename:
                raise ErrorActualizacion(f"ruta no válida en el zip: {info.filename}")
            partes = PurePosixPath(info.filename).parts
            # GitHub nombra la carpeta raíz <owner>-<repo>-<sha corto>: prueba de que es el commit pedido.
            corto = partes[0].rsplit("-", 1)[-1]
            if len(corto) < 7 or not sha.startswith(corto):
                raise ErrorActualizacion("el zip no corresponde a la versión esperada")
            rel = PurePosixPath(*partes[1:])
            if info.filename.startswith("/") or ".." in rel.parts or not rel.parts:
                raise ErrorActualizacion(f"ruta no válida en el zip: {info.filename}")
            if rel.parts[0] in CONSERVAR:
                continue
            datos = z.read(info)
            if rel.suffix.lower() in (".bat", ".cmd"):
                # El repo guarda LF; cmd.exe con LF falla al buscar etiquetas (goto/call).
                datos = datos.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            archivos[str(rel)] = datos
    if faltan := [f for f in OBLIGATORIOS if f not in archivos]:
        raise ErrorActualizacion(f"faltan archivos en la versión: {', '.join(faltan)}")
    for rel, datos in archivos.items():
        if rel.endswith(".py"):
            try:
                compile(datos, rel, "exec")  # solo compila: detecta un archivo roto sin ejecutarlo
            except SyntaxError as e:
                raise ErrorActualizacion(f"{rel} no es Python válido: {e}") from e
    return archivos


def _escribir(destino: Path, datos: bytes) -> None:
    """Escritura atómica: el archivo queda viejo o nuevo, nunca a medias."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".nuevo")
    tmp.write_bytes(datos)
    for intento in range(5):
        try:
            os.replace(tmp, destino)
            return
        except PermissionError:  # OneDrive o el antivirus pueden tenerlo abierto un instante
            if intento == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(1)


def _leer_json(ruta: Path) -> dict:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _aplicar(raiz: Path, archivos: dict[str, bytes], version: dict) -> list[str]:
    upd = raiz / ".update"
    respaldo = upd / "respaldo"
    cambiados = [r for r, d in archivos.items() if not ((raiz / r).is_file() and (raiz / r).read_bytes() == d)]
    tocados = cambiados + ["version.json"]
    shutil.rmtree(respaldo, ignore_errors=True)
    nuevos = []
    for rel in tocados:
        if (raiz / rel).exists():
            (respaldo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(raiz / rel, respaldo / rel)
        else:
            nuevos.append(rel)
    # El diario se escribe antes de tocar nada: si el proceso muere, el próximo arranque restaura.
    _escribir(upd / "pendiente.json", json.dumps(
        {"respaldo": [r for r in tocados if r not in nuevos], "nuevos": nuevos}).encode())
    for rel in cambiados:
        _escribir(raiz / rel, archivos[rel])
    if "requirements.txt" in cambiados:
        # file.bat solo instala librerías la primera vez: las nuevas se instalan aquí.
        print("Instalando librerías nuevas...")
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                        "-r", str(raiz / "requirements.txt")], check=True)
    _escribir(raiz / "version.json", json.dumps(version, indent=2).encode())
    (upd / "pendiente.json").unlink()
    return cambiados


def _restaurar(raiz: Path) -> bool:
    """Deshace una actualización a medias usando el diario. True si había algo que deshacer."""
    diario = raiz / ".update" / "pendiente.json"
    if not diario.exists():
        return False
    datos = json.loads(diario.read_text(encoding="utf-8"))
    for rel in datos["respaldo"]:
        _escribir(raiz / rel, (raiz / ".update" / "respaldo" / rel).read_bytes())
    for rel in datos["nuevos"]:
        (raiz / rel).unlink(missing_ok=True)
    diario.unlink()
    return True


@contextmanager
def _bloqueo(raiz: Path):
    """Evita dos actualizadores a la vez. El sistema libera el bloqueo si el proceso muere."""
    (raiz / ".update").mkdir(exist_ok=True)
    f = open(raiz / ".update" / "actualizador.lock", "a+")
    f.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        yield False
        return
    try:
        yield True
    finally:
        f.close()  # cerrar el archivo libera el bloqueo


def actualizar(raiz: Path = RAIZ) -> bool:
    """Busca y aplica la última Release. True si se actualizó. Sin red o con errores, deja la versión instalada."""
    if (raiz / ".git").exists():
        return False  # copia de desarrollo: se actualiza con git, no aquí
    if _leer_json(raiz / "config.json").get("actualizar_automaticamente", True) is False:
        return False
    with _bloqueo(raiz) as libre:
        if not libre:
            print("Otra actualización está en curso; se inicia la versión instalada.")
            return False
        if _restaurar(raiz):
            print("Se restauró la versión anterior tras una actualización interrumpida.")

        print("Buscando actualizaciones...")
        zip_path = raiz / ".update" / "descargas" / "release.zip"
        try:
            tag = _json(f"{API}/releases/latest")["tag_name"]
            if tag == _leer_json(raiz / "version.json").get("version"):
                return False
            print(f"Nueva actualización disponible: {tag}")
            sha = _json(f"{API}/commits/{quote(tag, safe='')}")["sha"]
            print("Descargando actualización...")
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            _descargar(f"{API}/zipball/{sha}", zip_path)
            archivos = _leer_release(zip_path, sha)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ErrorActualizacion) as e:
            # OSError cubre sin internet, timeouts y errores HTTP (incluido el límite de consultas de GitHub).
            print(f"No se pudo actualizar ({e}). Se inicia la versión instalada.")
            return False
        finally:
            try:
                zip_path.unlink(missing_ok=True)
            except OSError:  # el antivirus puede tenerlo abierto; se sobrescribe en la próxima descarga
                pass

        print("Aplicando actualización...")
        try:
            cambiados = _aplicar(raiz, archivos, {"version": tag, "commit": sha,
                                                  "fecha": time.strftime("%Y-%m-%d %H:%M:%S")})
        except Exception as e:  # noqa: BLE001 — cualquier fallo al aplicar se revierte
            _restaurar(raiz)
            print(f"No se pudo aplicar la actualización ({e}). Se restauró la versión anterior.")
            return False
        print(f"Actualización completada: {tag} ({len(cambiados)} archivos).")
        return True


if __name__ == "__main__":
    actualizar()
