"""Pruebas del modo masivo (PDFs sueltos de varias sedes y municipios)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.masivo import (RX_TIPO_CONTENIDO, Estado, Municipios, buscar_pdfs, cargar_correcciones, escribir_correcciones,  # noqa: E402
                         escribir_reporte_general, id_desde_nombre, procesar_pdf, reorganizar, sede_desde_texto)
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
    import pymupdf as fitz  # PyMuPDF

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
        # Sede escrita a mano que el OCR no leyó: no se toma el rótulo siguiente como sede.
        self.assertEqual(sede_desde_texto("NOMBRE INSTITUCIÓN O SEDE EDUCATIVA\nNOMBRE COMPLETO\n\nREPRESENTANTE"), "")

    def test_mismo_nombre_de_sede_con_otra_puntuacion_no_es_conflicto(self):
        from core.masivo import _nombre_sede

        nombre, variantes = _nombre_sede([{"sede": "C. E. R CHOCO"}, {"sede": "C.E.R. EL CHOCO"},
                                          {"sede": "C.E.R. EL CHOCO"}])
        self.assertEqual((nombre, len(variantes)), ("C.E.R. EL CHOCO", 1))
        # El nombre de un PDF digital manda sobre los del OCR, aunque estos sean más.
        nombre, variantes = _nombre_sede([{"sede": "C.E.R LOS RASTROJOS"},
                                          {"sede": "C.E.R. LOS RASTROJOS", "ocr": True},
                                          {"sede": "CENTRO ENVCAAR VO DUYEN", "ocr": True},
                                          {"sede": "CENTRO ENVCAAR VO DUYEN", "ocr": True}])
        self.assertEqual((nombre, len(variantes)), ("C.E.R LOS RASTROJOS", 1))
        # Dos nombres de verdad distintos sí se avisan.
        self.assertEqual(len(_nombre_sede([{"sede": "LA PALMA"}, {"sede": "EL ROBLE"}])[1]), 2)

    def test_tipo_del_titulo_y_no_del_encabezado_de_pagina(self):
        texto = "Acta de Alcance - Contrato 24IA151F1473 – 2024-2026 Página 1 \n \nACTA DE VISITA: \nSERVICIO"
        self.assertEqual(RX_TIPO_CONTENIDO.search(texto).group(1).upper(), "VISITA")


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
            "ALCANCE_155_QUEBRADONA.pdf", "EQUIPOS_155.xlsx", "INFORME_155.txt",
            "VISITA_155_QUEBRADONA.pdf"])
        self.assertEqual(sorted(p.name for p in sede20.iterdir()), [
            "ALCANCE_20_CENTRO.pdf", "ENTREGA_20_CENTRO.pdf", "EQUIPOS_20.xlsx",
            "INFORME_20.txt"])
        informe = (sede155 / "INFORME_155.txt").read_text(encoding="utf-8-sig")
        self.assertIn("ERRORES E INCONSISTENCIAS A REVISAR", informe)

        from openpyxl import load_workbook
        libro = load_workbook(res["reporte"])
        self.assertEqual(libro.sheetnames, ["Final", "Equipos", "Cambios de serial", "Observaciones", "Sin clasificar",
                                            "Revisar"])
        # Lo que dice el INFORME de cada sede también queda en la hoja Revisar.
        notas = [f for f in libro["Revisar"].iter_rows(min_row=2, values_only=True) if f[0] == "155"]
        self.assertTrue(notas and all(n[2] in informe for n in notas))
        final = list(libro["Final"].iter_rows(min_row=2, values_only=True))
        # Todas las sedes juntas, por municipio (Guatapé antes que San Rafael) y sede.
        self.assertEqual(list(dict.fromkeys(f[1] for f in final)), ["GUATAPE\\20_CENTRO", "SAN_RAFAEL\\155_QUEBRADONA"])
        router = next(f for f in final if f[0] == "155" and f[2] == "Router")
        self.assertEqual(router[6], "HF999999ABC/111/R4")  # serial actual tras la visita
        sin ={Path(f[0]).name: f[1] for f in libro["Sin clasificar"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(sin, {"certificado RETIE.pdf": "NO_ES_ACTA", "ACTA_ALCANCE_ID#155 (1).pdf": "DUPLICADO"})

    def test_toma_todas_las_actas_de_las_carpetas(self):
        import pymupdf as fitz  # PyMuPDF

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
        self.assertIn("ALCANCE_155_QUEBRADONA_2.pdf", nombres)  # el más reciente
        self.assertIn("ALCANCE_155_QUEBRADONA.pdf", nombres)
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

    def test_ctrl_c_en_un_menu_genera_el_reporte_con_lo_analizado(self):
        import builtins

        import core.fechas
        import local.extraer_local as app

        def correr(respuestas):
            with mock.patch.object(app, "REPORTES", self.salida), \
                    mock.patch.object(app, "CORRECCIONES", self.salida / "CORRECCIONES.xlsx"), \
                    mock.patch.object(app, "configurar_logging", return_value=self.tmp / "x.log"), \
                    mock.patch.object(core.fechas, "tesseract_listo", return_value=""), \
                    mock.patch.object(builtins, "input", side_effect=respuestas), mock.patch("builtins.print"):
                app.main()

        # Todos los PDF y Ctrl+C en '¿Qué quieres hacer ahora?': reporte con lo analizado, sin preguntar más.
        correr([str(self.entrada), "1", KeyboardInterrupt])
        self.assertEqual(len(list(self.salida.glob("EXTRACCION_*/REPORTE_GENERAL.xlsx"))), 1)
        self.assertEqual(list(self.salida.glob("EXTRACCION_*/_estado")), [])
        # Ctrl+C antes de analizar nada: se cierra sin dejar una carpeta vacía.
        with self.assertRaises(SystemExit):
            correr([KeyboardInterrupt])
        self.assertEqual(len(list(self.salida.glob("EXTRACCION_*"))), 1)

    def test_sede_con_caracteres_no_validos_en_windows(self):
        _pdf(self.entrada / "ACTA_ALCANCE_ID30.pdf", ALCANCE_20.replace("CENTRO", 'C.E.R. "EL ROBLE": SEDE <2>?*|'))
        self._procesar()
        carpeta = self.salida / "GUATAPE" / "30_C.E.R._EL_ROBLE_SEDE_2"
        self.assertEqual([p.name for p in carpeta.glob("*.pdf")], ["ALCANCE_30_C.E.R._EL_ROBLE_SEDE_2.pdf"])

    def test_volver_a_ejecutar_no_duplica_ni_mueve(self):
        self._procesar()
        antes = sorted(p.relative_to(self.salida) for p in self.salida.rglob("*.pdf"))
        self._procesar()
        self.assertEqual(sorted(p.relative_to(self.salida) for p in self.salida.rglob("*.pdf")), antes)


def _acta(municipio="SAN RAFAEL", sede="QUEBRADONA", serial="HF509772NNG/337/r4", dane="") -> str:
    texto = ALCANCE_155.replace("SAN RAFAEL", municipio).replace("QUEBRADONA", sede) \
        .replace("HF509772NNG/337/r4", serial)
    return texto + (f"CODIGO DANE {dane}\n" if dane else "")


def _ilegible(n: int) -> str:
    """Acta de la que solo se lee la fecha: ni municipio ni sede."""
    return f"ACTA DE ALCANCE\nFECHA\n06/02/2026\nescaneo borroso {n}\n"


class TestSedesMezcladas(unittest.TestCase):
    """Errores que solo aparecen con varias sedes a la vez: con una sola, un acta mal asignada cae igual
    en la carpeta correcta."""
    S155 = "0155-SEDE155-SAN_RAFAEL-QUEBRADONA"
    S156 = "0156-SEDE156-SAN_RAFAEL-LA_HONDA"
    S20 = "0020-SEDE20-GUATAPE-CENTRO"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.entrada = Path(self._tmp.name) / "entrada"
        self.entrada.mkdir()
        self._n = 0

    def _crear(self, ruta: str, contenido) -> bytes:
        destino = self.entrada / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(contenido, bytes):
            destino.write_bytes(contenido)
        else:
            _pdf(destino, contenido)
        return destino.read_bytes()

    def _correr(self, carpeta=None, invertir=False):
        """{ruta de entrada: carpeta de salida, o el estado si no es un acta}."""
        self._n += 1
        self.salida = Path(self._tmp.name) / f"salida{self._n}"
        estado = Estado(self.salida)
        pdfs = buscar_pdfs(carpeta or self.entrada, estado)[1]
        for pdf in reversed(pdfs) if invertir else pdfs:
            procesar_pdf(pdf, carpeta or self.entrada, estado, MUNICIPIOS)
        res = reorganizar(estado, REGLAS)
        self.reporte, self.sedes = res["reporte"], res["sedes"]
        return {Path(r["ruta"]).relative_to(self.entrada).as_posix():
                Path(r["ubicacion"]).parent.as_posix() if r["estado"] == "ACTA" else r["estado"]
                for r in estado.registros.values()}

    def _informe(self, carpeta: str) -> str:
        return next((self.salida / carpeta).glob("INFORME_*.txt")).read_text(encoding="utf-8-sig")

    def test_ilegibles_sin_id_no_van_a_la_sede_de_otra_ilegible(self):
        self._crear("ACTA_ALCANCE_ID10.pdf", _ilegible(1))
        self._crear("ACTA_ALCANCE_escuela A.pdf", _ilegible(2))
        r = self._correr()
        self.assertIn("/10_", r["ACTA_ALCANCE_ID10.pdf"])
        self.assertIn("/SIN_ID_", r["ACTA_ALCANCE_escuela A.pdf"])

    def test_municipio_sin_sede_no_basta_para_asignar(self):
        solo_municipio = "ACTA DE ALCANCE\nFECHA\n06/02/2026\nMUNICIPIO\nSAN RAFAEL\n"
        self._crear("ACTA_ALCANCE_ID10.pdf", solo_municipio + "uno")
        self._crear("ACTA_ALCANCE_x.pdf", solo_municipio + "dos")
        self.assertIn("SAN_RAFAEL/SIN_ID_", self._correr()["ACTA_ALCANCE_x.pdf"])

    def test_ilegibles_sin_id_no_se_juntan_entre_si(self):
        self._crear("a/ACTA_ALCANCE.pdf", _ilegible(1))  # mismo nombre de archivo a propósito
        self._crear("b/ACTA_ALCANCE.pdf", _ilegible(2))
        r = self._correr()
        self.assertNotEqual(r["a/ACTA_ALCANCE.pdf"], r["b/ACTA_ALCANCE.pdf"])
        self.assertEqual(self.sedes, 0)  # dos PDF sin identificar no cuentan como sedes

    def test_mismo_pdf_en_dos_sedes_queda_en_ambas_y_avisa(self):
        pdf = self._crear(f"{self.S155}/ACTA_ALCANCE.pdf", _acta())
        self._crear(f"{self.S156}/ACTA_ALCANCE.pdf", pdf)
        self._crear(f"{self.S156}/copia/ACTA_ALCANCE (1).pdf", pdf)  # dentro de la misma sede sí es copia
        r = self._correr()
        self.assertIn("/155_", r[f"{self.S155}/ACTA_ALCANCE.pdf"])
        self.assertIn("/156_", r[f"{self.S156}/ACTA_ALCANCE.pdf"])
        self.assertEqual(r[f"{self.S156}/copia/ACTA_ALCANCE (1).pdf"], "DUPLICADO")
        self.assertIn("también está en la sede 156", self._informe(r[f"{self.S155}/ACTA_ALCANCE.pdf"]))

    def test_copia_sin_id_no_le_quita_el_acta_a_la_sede(self):
        pdf = self._crear("ACTA_ALCANCE.pdf", _ilegible(1))
        self._crear(f"{self.S155}/ACTA_ALCANCE.pdf", pdf)
        for invertir in (False, True):  # da igual cuál se lea primero
            with self.subTest(invertir=invertir):
                r = self._correr(invertir=invertir)
                self.assertEqual(sorted(r.values()), ["DUPLICADO", "SAN_RAFAEL/155_QUEBRADONA"])

    def test_la_carpeta_de_sede_manda_sobre_el_nombre_del_archivo(self):
        for nombre in ("ACTA_VISITA_2.pdf", "ACTA_ALCANCE_ID155.pdf"):  # número de copia / ID de otra sede
            self._crear(f"{self.S155}/{nombre}", _acta())
            self._crear(f"{self.S20}/{nombre}", _acta("GUATAPE", "CENTRO", "HX111111AAA/222/r4"))
        r = self._correr()
        for ruta, carpeta in r.items():
            self.assertEqual(carpeta, "SAN_RAFAEL/155_QUEBRADONA" if ruta.startswith(self.S155) else "GUATAPE/20_CENTRO")
        self.assertIn("ACTA_ALCANCE_ID155.pdf: el nombre indica la sede 155 y la carpeta la 20",
                      self._informe("GUATAPE/20_CENTRO"))

    def test_dane_compartido(self):
        dane = "205667000271"
        self._crear("ACTA_ALCANCE_ID10.pdf", _acta(sede="LA HONDA", dane=dane))
        self._crear("ACTA_ALCANCE_ID11.pdf", _acta(sede="EL ROBLE", dane=dane, serial="HX111111AAA/222/r4"))
        self._crear("ACTA_VISITA_a.pdf", _acta(sede="LA HONDA", dane=dane, serial="HX222222AAA/222/r4"))
        self._crear("ACTA_VISITA_b.pdf", f"ACTA DE VISITA\nFECHA 01/06/2026\nCODIGO DANE {dane}\n")
        r = self._correr()
        self.assertIn("/10_", r["ACTA_VISITA_a.pdf"])     # el nombre de la sede resuelve la duda
        self.assertIn("/SIN_ID_", r["ACTA_VISITA_b.pdf"])  # sin nombre no se adivina
        self.assertIn("puede ser de las sedes 10, 11", self._informe(r["ACTA_VISITA_b.pdf"]))

    def test_separado_igual_que_junto(self):
        """Cada acta queda en la misma carpeta si su sede se procesa sola, con todas, o en otro orden."""
        sedes = []
        for i in range(1, 13):
            municipio = ("SAN RAFAEL", "GUATAPE", "SONSON")[i % 3]
            nombre = ("CENTRO", "LA HONDA")[i % 2]  # nombres repetidos entre sedes y municipios
            sede = f"{i:04d}-SEDE{i}-{municipio.replace(' ', '_')}-{nombre.replace(' ', '_')}"
            sedes.append(sede)
            self._crear(f"{sede}/ACTA_ALCANCE_ID{i}.pdf", _acta(municipio, nombre, f"HF5097{i:02d}NNG/337/r4", "205667000271"))
            self._crear(f"{sede}/ACTA_VISITA_2.pdf", _acta(municipio, nombre, f"HX1111{i:02d}AAA/222/r4"))
            self._crear(f"{sede}/ACTA_ENTREGA.pdf", _ilegible(0 if i < 3 else i))  # 1 y 2: el mismo PDF
        separado = {}
        for sede in sedes:
            separado.update(self._correr(self.entrada / sede))
        self.assertEqual(len(separado), 36)
        self.assertEqual(self._correr(), separado)
        self.assertEqual(self._correr(invertir=True), separado)

        from openpyxl import load_workbook
        libro = load_workbook(self.reporte)
        por_id = {}
        for fila in libro["Final"].iter_rows(min_row=2, values_only=True):
            por_id.setdefault(fila[0], set()).add(fila[1])
        self.assertEqual(set(por_id), {str(i) for i in range(1, 13)})  # ninguna sede falta ni sobra
        self.assertTrue(all(len(c) == 1 for c in por_id.values()), por_id)


class TestCorrecciones(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.entrada = self.tmp / "entrada"
        self.entrada.mkdir()
        self.ruta = self.tmp / "CORRECCIONES.xlsx"

    def tearDown(self):
        self._tmp.cleanup()

    # OCR simulado: el real tarda.
    def _correr(self, nombre: str, ocr=lambda datos, paginas=None, blanco_negro=False: ""):
        estado = Estado(self.tmp / nombre)  # cada ejecución en una carpeta nueva, como en la aplicación
        estado.correcciones = cargar_correcciones(self.ruta)
        with mock.patch("core.masivo.ocr_pdf", ocr), mock.patch("core.fechas.ocr_pdf", ocr):
            for pdf in buscar_pdfs(self.entrada, estado)[1]:
                procesar_pdf(pdf, self.entrada, estado, MUNICIPIOS)
            res = reorganizar(estado, REGLAS)
        escribir_correcciones(self.ruta, estado.correcciones, res["correcciones"],
                              {r["sha"] for r in estado.registros.values()}, res["equipos"])
        return estado, {r["archivo"]: r for r in estado.registros.values()}

    def test_lo_escrito_a_mano_se_aplica_en_la_siguiente_ejecucion_y_se_conserva(self):
        _pdf(self.entrada / "ACTA_VISITA.pdf", "FORMATO ACTA DE VISITA\nMUNICIPIO\nPUEBLO NUEVO\n"
             "NOMBRE DEL ESTABLECIMIENTO LA LOMA\nOBSERVACIONES: sin novedad\n")
        _pdf(self.entrada / "nota.pdf", "Documento escaneado con un nombre que no dice que es un acta")
        self._correr("EXTRACCION_1")

        filas = cargar_correcciones(self.ruta)
        problemas = {f["Archivo"]: f["Problema"] for f in filas.values()}
        self.assertIn("sin ID", problemas["ACTA_VISITA.pdf"])
        self.assertIn("sin fecha", problemas["ACTA_VISITA.pdf"])
        self.assertIn("no está en la lista oficial", problemas["ACTA_VISITA.pdf"])
        self.assertIn("escribe el Tipo", problemas["nota.pdf"])

        from openpyxl import load_workbook
        libro = load_workbook(self.ruta)
        hoja = libro.active
        col = {c.value: c.column for c in hoja[1]}
        for fila in range(2, hoja.max_row + 1):
            if hoja.cell(fila, col["Archivo"]).value == "ACTA_VISITA.pdf":
                hoja.cell(fila, col["ID"], 155)
                hoja.cell(fila, col["Fecha"], "03-04-2026")
                hoja.cell(fila, col["Municipio"], "san rafael")
            else:
                hoja.cell(fila, col["Tipo"], "visita")
        libro.save(self.ruta)

        estado, recs = self._correr("EXTRACCION_2")
        visita = recs["ACTA_VISITA.pdf"]
        self.assertEqual((visita["id"], visita["fecha"], visita["municipio"], visita["municipio_oficial"]),
                         ("155", "2026-04-03", "San Rafael", True))
        self.assertTrue((estado.raiz / "SAN_RAFAEL" / "155_LA_LOMA").is_dir())
        self.assertEqual(recs["nota.pdf"]["estado"], "ACTA")

        filas = {f["Archivo"]: f for f in cargar_correcciones(self.ruta).values()}  # lo escrito no se pierde
        self.assertEqual(filas["ACTA_VISITA.pdf"]["Problema"], "sin problemas en la última ejecución")
        self.assertEqual((filas["ACTA_VISITA.pdf"]["ID"], filas["nota.pdf"]["Tipo"]), (155, "visita"))

    def test_escaneado_sin_tipo_en_el_nombre_se_lee_con_ocr_de_la_primera_pagina(self):
        import pymupdf as fitz  # PyMuPDF

        doc = fitz.open()
        doc.new_page()  # sin texto: como un escaneado
        doc.save(self.entrada / "scan001.pdf")
        llamadas = []

        def ocr_falso(datos, paginas=None, blanco_negro=False):
            llamadas.append(paginas)
            return VISITA_155

        _, recs = self._correr("EXTRACCION_1", ocr_falso)
        self.assertEqual((recs["scan001.pdf"]["estado"], recs["scan001.pdf"]["tipo"]), ("ACTA", "VISITA"))
        self.assertEqual(llamadas[0], 1)  # para saber el tipo, solo la primera página

    def test_municipio_sugerido(self):
        self.assertEqual(MUNICIPIOS.sugerir("GUATAPEE"), "Guatapé")
        self.assertEqual(MUNICIPIOS.sugerir(""), "")

    def test_seriales_que_faltan_se_escriben_en_las_columnas_de_equipos(self):
        from openpyxl import load_workbook

        _pdf(self.entrada / "ACTA_ALCANCE_ID155.pdf", ALCANCE_155)  # solo trae Router y AP Outdoor
        self._correr("EXTRACCION_1")
        fila = next(iter(cargar_correcciones(self.ruta).values()))
        self.assertIn("no se leyó el serial de", fila["Problema"])
        self.assertIn("Punto PoE (2 de 2)", fila["Problema"])  # todas las sedes tienen 2 por defecto
        self.assertIn("UPS interactiva 750VA", fila)  # hay columna para cada equipo

        libro = load_workbook(self.ruta)
        hoja = libro.active
        col = {c.value: c.column for c in hoja[1]}
        for nombre in REGLAS["equipos"]:
            if nombre["nombre"] not in ("Router", "AP Outdoor"):
                hoja.cell(2, col[nombre["nombre"]], "G1T04HB002526, G1T04HB002547" if nombre["nombre"] == "Punto PoE"
                          else 240422511003 if nombre["nombre"].startswith("UPS") else "X1234567890")
        hoja.cell(2, col["Router"], "hf000000aaa/337/r4")  # también reemplaza un serial mal leído
        libro.save(self.ruta)

        estado, _ = self._correr("EXTRACCION_2")
        final = load_workbook(next(estado.raiz.rglob("EQUIPOS_155.xlsx")))["Final"]
        seriales = {(f[2], f[5]) for f in final.iter_rows(min_row=2, values_only=True)}
        self.assertIn(("Router", "HF000000AAA/337/R4"), seriales)
        self.assertIn(("UPS interactiva 750VA", "240422511003"), seriales)
        self.assertIn(("Punto PoE", "G1T04HB002547"), seriales)
        self.assertNotIn(("Router", "HF509772NNG/337/R4"), seriales)
        fila = next(iter(cargar_correcciones(self.ruta).values()))
        self.assertEqual(fila["Problema"], "sin problemas en la última ejecución")
        self.assertEqual(fila["Router"], "hf000000aaa/337/r4")  # lo escrito se conserva

    def test_pdf_danado_se_reintenta_y_no_pasa_por_no_acta(self):
        (self.entrada / "scan002.pdf").write_bytes(b"%PDF-1.4 cortado")
        _, recs = self._correr("EXTRACCION_1")
        self.assertEqual(recs["scan002.pdf"]["estado"], "PDF_NO_ABRE")


if __name__ == "__main__":
    unittest.main()
