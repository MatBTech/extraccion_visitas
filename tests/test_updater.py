"""Pruebas del actualizador. GitHub se simula: no usan red."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

import updater  # noqa: E402

SHA = "abc1234" + "0" * 33
BASE = {"launcher.py": "print('v1')\n", "updater.py": "", "core/__init__.py": "",
        "local/extraer_local.py": "x = 1\n", "requirements.txt": "flask\n"}


def zip_release(archivos: dict, sha: str = SHA) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for rel, texto in archivos.items():
            z.writestr(f"MatBTech-extraccion_visitas-{sha[:7]}/{rel}", texto)
    return buf.getvalue()


class TestActualizador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.tmp.name)
        for rel, texto in BASE.items():
            self.escribir(rel, texto)
        self.escribir("config.json", '{"local": true}')
        self.escribir("logs/a.log", "dato del usuario")
        self.escribir("version.json", json.dumps({"version": "v1.0.0"}))

    def tearDown(self):
        self.tmp.cleanup()

    def escribir(self, rel, texto):
        (self.raiz / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.raiz / rel).write_bytes(texto.encode())  # bytes tal cual: sin conversión a CRLF

    def leer(self, rel):
        return (self.raiz / rel).read_bytes().decode()

    def remoto(self, tag, archivos=None, sha_zip=SHA, error=None):
        def _json(url):
            if error:
                raise error
            return {"tag_name": tag} if url.endswith("/releases/latest") else {"sha": SHA}

        def _descargar(url, destino):
            self.assertIn(SHA, url)  # siempre se pide el zip del commit exacto
            destino.write_bytes(zip_release(archivos, sha_zip))
        self.descargar = mock.Mock(side_effect=_descargar)
        return mock.patch.multiple(updater, _json=mock.Mock(side_effect=_json), _descargar=self.descargar)

    def actualizar(self):
        with redirect_stdout(io.StringIO()):
            return updater.actualizar(self.raiz)

    def assert_sin_cambios(self):
        for rel, texto in BASE.items():
            self.assertEqual(self.leer(rel), texto)
        self.assertEqual(json.loads(self.leer("version.json"))["version"], "v1.0.0")
        self.assertFalse((self.raiz / "core/nuevo.py").exists())
        self.assertFalse((self.raiz / ".update/pendiente.json").exists())

    def version_nueva(self, **cambios):
        return {**BASE, "local/extraer_local.py": "x = 2\n", "core/nuevo.py": "y = 1\n",
                "config.json": "{}", "logs/b.log": "no", **cambios}

    def test_actualizacion_exitosa(self):
        with self.remoto("v1.1.0", self.version_nueva()):
            self.assertTrue(self.actualizar())
        self.assertEqual(self.leer("local/extraer_local.py"), "x = 2\n")
        self.assertEqual(self.leer("core/nuevo.py"), "y = 1\n")
        # Configuración y datos del usuario intactos, aunque la versión traiga archivos con ese nombre.
        self.assertEqual(self.leer("config.json"), '{"local": true}')
        self.assertEqual(self.leer("logs/a.log"), "dato del usuario")
        self.assertFalse((self.raiz / "logs/b.log").exists())
        version = json.loads(self.leer("version.json"))
        self.assertEqual((version["version"], version["commit"]), ("v1.1.0", SHA))
        # Respaldo solo de lo que cambió.
        self.assertEqual(self.leer(".update/respaldo/local/extraer_local.py"), "x = 1\n")
        self.assertFalse((self.raiz / ".update/respaldo/launcher.py").exists())

    def test_bat_queda_con_crlf(self):
        with self.remoto("v1.1.0", self.version_nueva(**{"file.bat": "@echo off\n:fin\n"})):
            self.assertTrue(self.actualizar())
        self.assertEqual(self.leer("file.bat"), "@echo off\r\n:fin\r\n")

    def test_sin_actualizacion(self):
        with self.remoto("v1.0.0"):
            self.assertFalse(self.actualizar())
        self.descargar.assert_not_called()
        self.assert_sin_cambios()

    def test_sin_conexion(self):
        with self.remoto("v1.1.0", error=urllib.error.URLError("sin red")):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()

    def test_zip_de_otra_version_se_rechaza(self):
        with self.remoto("v1.1.0", self.version_nueva(), sha_zip="fff9999" + "0" * 33):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()

    def test_codigo_roto_no_se_aplica(self):
        with self.remoto("v1.1.0", self.version_nueva(**{"core/nuevo.py": "def ("})):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()

    def test_ruta_peligrosa_se_rechaza(self):
        with self.remoto("v1.1.0", self.version_nueva(**{"../fuera.py": "x = 1\n"})):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()
        self.assertFalse((self.raiz.parent / "fuera.py").exists())

    def test_fallo_al_aplicar_restaura(self):
        real, llamadas = updater._escribir, []

        def falla_en_el_segundo_archivo(destino, datos):
            llamadas.append(destino)
            if len(llamadas) == 3:  # 1: diario, 2: primer archivo, 3: segundo archivo
                raise PermissionError("archivo bloqueado")
            real(destino, datos)
        with self.remoto("v1.1.0", self.version_nueva()), \
                mock.patch.object(updater, "_escribir", side_effect=falla_en_el_segundo_archivo):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()

    def test_fallo_de_pip_restaura(self):
        error = subprocess.CalledProcessError(1, "pip")
        with self.remoto("v1.1.0", self.version_nueva(**{"requirements.txt": "flask\nnueva\n"})), \
                mock.patch.object(updater.subprocess, "run", side_effect=error):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()

    def test_interrupcion_se_recupera_al_siguiente_arranque(self):
        real, llamadas = updater._escribir, []

        def corte(destino, datos):
            llamadas.append(destino)
            if len(llamadas) == 3:
                raise KeyboardInterrupt  # como un Ctrl+C o un corte de luz a mitad de la escritura
            real(destino, datos)
        with self.remoto("v1.1.0", self.version_nueva()), mock.patch.object(updater, "_escribir", side_effect=corte):
            with self.assertRaises(KeyboardInterrupt):
                self.actualizar()
        self.assertTrue((self.raiz / ".update/pendiente.json").exists())
        with self.remoto("v1.0.0"):  # siguiente arranque, sin red nueva
            self.actualizar()
        self.assert_sin_cambios()

    def test_no_corren_dos_actualizadores(self):
        with updater._bloqueo(self.raiz) as libre, self.remoto("v1.1.0", self.version_nueva()):
            self.assertTrue(libre)
            self.assertFalse(self.actualizar())
            updater._json.assert_not_called()
        self.assert_sin_cambios()

    def test_copia_de_desarrollo_no_se_actualiza(self):
        (self.raiz / ".git").mkdir()
        with self.remoto("v1.1.0", self.version_nueva()):
            self.assertFalse(self.actualizar())
        self.assert_sin_cambios()


if __name__ == "__main__":
    unittest.main()
