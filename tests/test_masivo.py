"""Pruebas del modo masivo (PDFs sueltos de varias sedes y municipios)."""
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.masivo import (Estado, Municipios, buscar_pdfs, escribir_reporte_general, id_desde_nombre,  # noqa: E402
                         procesar_pdf, reorganizar, sede_desde_texto)
from core.proceso import cargar_reglas  # noqa: E402

REGLAS = cargar_reglas(RAIZ / "reglas.json")
MUNICIPIOS = Municipios(REGLAS["municipios"], REGLAS["alias_municipios"])

ALCANCE_155 = """ACTA DE ALCANCE: INSTALACION SERVICIO DE INTERNET SEDE EDUCATIVA
CONTRATO 24IA151F1473 DE 2024 - 2026
FECHA
06/02/2026
MUNICIPIO
SAN RAFAEL
Se realizo: Instalacion del Servicio de Internet
NOMBRE INSTITUCION O SEDE EDUCATIVA QUEBRADONA
NOMBRE COMPLETO REPRESENTANTE
con su serial (si aplica): Nombre Marca Serial Cantidad
Router Mikrotik HF509772NNG/337/r4 1
AP Outdoor Cambium WBBH01CZQ0BZ 1
NOMBRE DE LA RED (Interna): GOBANT
OBSERVACIONES: sin novedad
"""
VISITA_155 = """FORMATO ACTA DE VISITA
FECHA 01/06/2026 SUBREGION ORIENTE
MUNICIPIO San Rafael (Oriente)
NOMBRE DEL ESTABLECIMIENTO QUEBRADONA
ACTIVIDAD TECNICA CAMBIO DE ROUTER CODIGO DANE 205667000271
OBSERVACIONES: Router Mikrotik sale HF509772NNG/337/r4 entra HF999999ABC/111/r4
Nota: fin
"""
ALCANCE_20 = """ACTA DE ALCANCE: INSTALACION SERVICIO DE INTERNET SEDE EDUCATIVA
FECHA
10/03/2026
MUNICIPIO
GUATAPE
NOMBRE INSTITUCION O SEDE EDUCATIVA CENTRO
NOMBRE COMPLETO REPRESENTANTE
con su serial (si aplica): Nombre Marca Serial Cantidad
Router Mikrotik HX111111AAA/222/r4 1
NOMBRE DE LA RED (Interna): GOBANT
"""
ENTREGA_20 = ALCANCE_20.replace("ACTA DE ALCANCE", "ACTA DE ENTREGA").replace("10/03/2026", "05/01/2026") \
    .replace("GUATAPE", "Guatapé (Oriente)")


def _pdf(ruta: Path, texto: str) -> None:
    import fitz

    doc = fitz.open()
    doc.new_page().insert_textbox(fitz.Rect(40, 40, 560, 800), texto, fontsize=9)
    doc.save(ruta)


class TestLectura(unittest.TestCase):
    def test_municipio_sin_duplicar_por_detalles(self):
        for leido in ("SAN RAFAEL\nSe realizó", "San Rafael (Oriente)", "SAN_RAFAEL", "SAN RAFAFL", "san rafael."):
            self.assertEqual(MUNICIPIOS.reconocer(leido), "San Rafael", leido)
        self.assertEqual(MUNICIPIOS.reconocer("SANTUARIO"), "El Santuario")
        self.assertEqual(MUNICIPIOS.reconocer("CAROLINA"), "Carolina del Príncipe")
        self.assertEqual(MUNICIPIOS.reconocer("SAN PEDRO DE URABA NOMBRE"), "San Pedro de Urabá")
        self.assertEqual(MUNICIPIOS.reconocer("GUATAPE"), "Guatapé")
        self.assertIsNone(MUNICIPIOS.reconocer("BOGOTA"))

    def test_municipio_desde_el_texto_del_acta(self):
        self.assertEqual(MUNICIPIOS.desde_texto(ALCANCE_155), ("San Rafael", True))
        self.assertEqual(MUNICIPIOS.desde_texto("MUNICIPIO\nPUEBLO NUEVO\nSe realizó"), ("PUEBLO NUEVO", False))

    def test_id_desde_el_nombre_del_archivo(self):
        self.assertEqual(id_desde_nombre("ACTA_ALCANCE_ID#155.pdf"), "155")
        self.assertEqual(id_desde_nombre("FORMATO ACTA_VISITA - NUEVAS CONEXIONES V4 ID155(1).pdf"), "155")
        self.assertEqual(id_desde_nombre("ACTA_VISITA_155 (1) (1).pdf"), "155")
        self.assertEqual(id_desde_nombre("ACTA_VISITA_01_06_2026.pdf"), "")  # una fecha no es el ID

    def test_sede_desde_el_texto(self):
        self.assertEqual(sede_desde_texto(ALCANCE_155), "QUEBRADONA")
        self.assertEqual(sede_desde_texto(VISITA_155), "QUEBRADONA")


class TestReporte(unittest.TestCase):
    def test_carpeta_borrada_durante_el_analisis(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp) / "EXTRACCION_X"  # no existe: se borró mientras se analizaba
            self.assertTrue(escribir_reporte_general(raiz, [], []).is_file())


class TestMasivo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.entrada = self.tmp / "entrada"
        self.salida = self.tmp / "reportes"
        self.entrada.mkdir()
        _pdf(self.entrada / "ACTA_ALCANCE_ID#155.pdf", ALCANCE_155)
        _pdf(self.entrada / "ACTA_VISITA_QUEBRADONA.pdf", VISITA_155)       # sin ID: se une por municipio+sede
        _pdf(self.entrada / "ACTA_ALCANCE_ID20.pdf", ALCANCE_20)
        _pdf(self.entrada / "ACTA_DE_ENTREGA_ID_20.pdf", ENTREGA_20)         # 'Guatapé (Oriente)' = 'GUATAPE'
        _pdf(self.entrada / "certificado RETIE.pdf", "Certificado de producto RETIE para cables y tuberia")
        (self.entrada / "copia").mkdir()
        (self.entrada / "copia" / "ACTA_ALCANCE_ID#155 (1).pdf").write_bytes(
            (self.entrada / "ACTA_ALCANCE_ID#155.pdf").read_bytes())

    def tearDown(self):
        self._tmp.cleanup()

    def _procesar(self, cuantos=None):
        estado = Estado(self.salida)  # nuevo cada vez: simula otra ejecución que lee el estado guardado
        _, pendientes = buscar_pdfs(self.entrada, estado)
        for pdf in pendientes[:cuantos]:
            procesar_pdf(pdf, self.entrada, estado, MUNICIPIOS)
        return estado, reorganizar(estado, REGLAS)

    def test_por_partes_continua_y_organiza_por_municipio_y_sede(self):
        estado, _ = self._procesar(cuantos=2)  # primera tanda (o un corte tras 2 PDFs)
        self.assertEqual(len(buscar_pdfs(self.entrada, Estado(self.salida))[1]), 4)
        estado, res = self._procesar()        # continúa solo con los que faltan
        self.assertEqual(buscar_pdfs(self.entrada, Estado(self.salida))[1], [])
        self.assertEqual(res["sedes"], 2)

        sede155 = self.salida / "SAN_RAFAEL" / "155_QUEBRADONA"
        sede20 = self.salida / "GUATAPE" / "20_CENTRO"
        self.assertEqual(sorted(p.name for p in self.salida.iterdir()),
                         ["GUATAPE", "REPORTE_GENERAL.xlsx", "SAN_RAFAEL", "_estado"])
        # Actas + EQUIPOS (cambios de serial) + INFORME (cambios entre actas y errores/inconsistencias).
        self.assertEqual(sorted(p.name for p in sede155.iterdir()), [
            "ALCANCE_155_QUEBRADONA_06-02-2026.pdf", "EQUIPOS_155.xlsx", "INFORME_155.txt",
            "VISITA_155_QUEBRADONA_01-06-2026.pdf"])
        self.assertEqual(sorted(p.name for p in sede20.iterdir()), [
            "ALCANCE_20_CENTRO_10-03-2026.pdf", "ENTREGA_20_CENTRO_05-01-2026.pdf", "EQUIPOS_20.xlsx",
            "INFORME_20.txt"])
        informe = (sede155 / "INFORME_155.txt").read_text(encoding="utf-8-sig")
        self.assertIn("ERRORES E INCONSISTENCIAS A REVISAR", informe)

        from openpyxl import load_workbook
        libro = load_workbook(res["reporte"])
        self.assertEqual(libro.sheetnames, ["Final", "Equipos", "Cambios de serial", "Observaciones", "Sin clasificar"])
        final = list(libro["Final"].iter_rows(min_row=2, values_only=True))
        # Todas las sedes juntas, por municipio (Guatapé antes que San Rafael) y sede.
        self.assertEqual(list(dict.fromkeys(f[1] for f in final)), ["GUATAPE\\20_CENTRO", "SAN_RAFAEL\\155_QUEBRADONA"])
        router = next(f for f in final if f[0] == "155" and f[2] == "Router")
        self.assertEqual(router[6], "HF999999ABC/111/R4")  # serial actual tras la visita
        sin ={Path(f[0]).name: f[1] for f in libro["Sin clasificar"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(sin, {"certificado RETIE.pdf": "NO_ES_ACTA", "ACTA_ALCANCE_ID#155 (1).pdf": "DUPLICADO"})

    def test_toma_todas_las_actas_de_las_carpetas(self):
        import fitz

        # Mismo alcance copiado a una carpeta de soporte con fecha: es otra acta (con esa fecha), no un duplicado.
        soporte = self.entrada / "0155-SEDE155-SAN_RAFAEL-QUEBRADONA" / "SOPORTE TECNICO" / "06_03_2026"
        soporte.mkdir(parents=True)
        (soporte / "ACTA_ALCANCE_ID#155.pdf").write_bytes((self.entrada / "ACTA_ALCANCE_ID#155.pdf").read_bytes())
        # Escaneado (sin texto) cuyo nombre trae el tipo pero no la palabra ACTA.
        doc = fitz.open()
        doc.new_page()
        doc.save(soporte / "VISITA ID155.pdf")
        # Resultados de una ejecución anterior guardados dentro de la sede: se ignoran.
        viejo = self.entrada / "0155-SEDE155-SAN_RAFAEL-QUEBRADONA" / "EXTRACCION_ACTAS"
        viejo.mkdir()
        (viejo / "ALCANCE_155_FECHA_PENDIENTE.pdf").write_bytes(b"%PDF-1.4 otro")

        self._procesar()
        nombres = sorted(p.name for p in (self.salida / "SAN_RAFAEL" / "155_QUEBRADONA").iterdir())
        self.assertIn("ALCANCE_155_QUEBRADONA_06-03-2026.pdf", nombres)
        self.assertIn("ALCANCE_155_QUEBRADONA_06-02-2026.pdf", nombres)
        self.assertEqual(sum(n.startswith("VISITA_155") for n in nombres), 2)
        self.assertFalse(any("FECHA_PENDIENTE" in r["archivo"] for r in Estado(self.salida).registros.values()))

    def test_terminar_en_cualquier_menu_deja_lo_analizado(self):
        import builtins
        from unittest import mock

        import local.extraer_local as app

        def correr(respuestas):
            estado = Estado(self.salida)
            with mock.patch.object(builtins, "input", side_effect=respuestas), mock.patch("builtins.print"):
                sigue = app.procesar_carpeta(self.entrada, estado, MUNICIPIOS)
            return sigue, sum(r["estado"] != "PDF_NO_ABRE" for r in estado.registros.values())

        # 'Terminar' en el menú de cuántos procesar: nada analizado.
        self.assertEqual(correr(["3"]), (False, 0))
        # Una parte de 2, y 'Terminar' en el menú 'Quedan N PDFs': quedan los 2 analizados.
        self.assertEqual(correr(["2", "2", "3"]), (False, 2))
        reorganizar(Estado(self.salida), REGLAS)
        self.assertTrue((self.salida / "REPORTE_GENERAL.xlsx").exists())

    def test_sede_con_caracteres_no_validos_en_windows(self):
        _pdf(self.entrada / "ACTA_ALCANCE_ID30.pdf", ALCANCE_20.replace("CENTRO", 'C.E.R. "EL ROBLE": SEDE <2>?*|'))
        self._procesar()
        carpeta = self.salida / "GUATAPE" / "30_C.E.R._EL_ROBLE_SEDE_2"
        self.assertEqual([p.name for p in carpeta.glob("*.pdf")], ["ALCANCE_30_C.E.R._EL_ROBLE_SEDE_2_10-03-2026.pdf"])

    def test_volver_a_ejecutar_no_duplica_ni_mueve(self):
        self._procesar()
        antes = sorted(p.relative_to(self.salida) for p in self.salida.rglob("*.pdf"))
        self._procesar()
        self.assertEqual(sorted(p.relative_to(self.salida) for p in self.salida.rglob("*.pdf")), antes)


if __name__ == "__main__":
    unittest.main()
