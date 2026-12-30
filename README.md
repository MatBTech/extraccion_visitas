# Extracción de actas (sedes)

Lee las carpetas de las sedes en el PC, encuentra las actas (alcance, entrega, visita), las renombra con su fecha y genera por sede un Excel de equipos y un informe de cambios. El núcleo está en `core/` y el punto de entrada es `local/extraer_local.py`.

## Requisitos

- Windows 10 o 11 con conexión a internet la primera vez.
- Nada más: `file.bat` instala lo que falte.

## Instalación

**Automática (recomendada):** copia la carpeta del proyecto y haz doble clic en `file.bat`. En la primera ejecución:

1. Si no hay Python 3.10 o superior, instala Python 3.13 para el usuario con `winget` (no pide permisos de administrador).
2. Crea el entorno `.venv` e instala las librerías de `requirements.txt`.
3. Si no hay Tesseract, lo instala con `winget`. Puede pedir permiso de administrador; si se rechaza, el programa funciona igual, pero sin leer actas escaneadas.
4. Descarga los idiomas del OCR (`spa`, `osd`) en la carpeta `tessdata/` del proyecto.

Las siguientes ejecuciones van directo a la extracción. Si la instalación se corta, vuelve a abrir `file.bat` y retoma donde quedó. Para reinstalar las librerías desde cero, borra la carpeta `.venv`.

Si el equipo no tiene `winget` (Windows antiguo), instala **App Installer** desde la Microsoft Store, o Python desde python.org, y vuelve a ejecutar.

**Manual**, desde la carpeta del proyecto, en PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

El entorno tiene que llamarse `.venv` y estar en la raíz del proyecto: `file.bat` lo busca ahí.

Tesseract (OCR):

```powershell
winget install --id UB-Mannheim.TesseractOCR -e
# idioma español (el instalador solo trae inglés):
Invoke-WebRequest https://github.com/tesseract-ocr/tessdata/raw/main/spa.traineddata `
  -OutFile "$env:LOCALAPPDATA\Programs\Tesseract-OCR\tessdata\spa.traineddata"
```

El programa busca `tesseract.exe` en `C:\Program Files\Tesseract-OCR\` y en `%LOCALAPPDATA%\Programs\Tesseract-OCR\`. Si lo instalas en otra carpeta, agrégala al `PATH`. Si la ruta de instalación es distinta, copia `spa.traineddata` en la carpeta `tessdata` de esa instalación.

## Ejecución

**Opción 1 (doble clic):** abre `file.bat`. Instala lo que falte (ver arriba), ejecuta la extracción y al final muestra `[SUCCESS]` o `[ERROR]` con el código de salida. La ventana queda abierta hasta que pulses una tecla.

**Opción 2 (consola):**

```powershell
.venv\Scripts\python.exe local\extraer_local.py
```

El programa pide **una sola cosa: la carpeta** (se puede pegar con comillas o sin ellas). Da igual cómo esté organizada, se detecta sola:

- PDFs sueltos de muchas sedes y municipios (con o sin subcarpetas);
- una ubicación con carpetas de sede `NNNN-SEDENNN-MUNICIPIO-NOMBRE`;
- una sola carpeta de sede.

Después indica cuántos PDFs encontró y deja elegir entre procesar **todos** o **solo una parte**. Tras cada parte pregunta si **continuar con los siguientes** o **no continuar con esta carpeta**. Al terminar la carpeta (o al no continuar) pregunta:

1. **Agregar otra carpeta**: una tanda manual que no estaba en la carpeta original o que se dividió a mano. Se procesa igual, con las mismas preguntas, y todo va al mismo resultado. Los PDF ya procesados no se repiten.
2. **Terminar el análisis y generar el reporte.**

**Todos los menús del proceso** (cuántos procesar, continuar con la carpeta, agregar otra) incluyen **Terminar el análisis y generar el reporte con lo analizado hasta ahora**: se generan las carpetas de sede, sus informes y el reporte general solo con lo procesado. Ctrl+C, mientras procesa o en cualquiera de esos menús, hace lo mismo; si todavía no se analizó nada, solo cierra el programa. Cada tanda muestra el tiempo restante estimado; lo más lento es el OCR de las actas escaneadas.

**Cada ejecución empieza desde cero:** no arrastra nada de ejecuciones anteriores.

### Qué genera

**Temporal (pruebas masivas):** no se escribe nada en la carpeta original. Cada ejecución crea una carpeta nueva `Descargas\reportes\EXTRACCION_<DD-MM-YYYY_HH-MM-SS>` en el equipo donde se ejecuta. Las anteriores no se tocan y quedan como historial. Contiene:

- `<MUNICIPIO>\<ID>_<SEDE>\` con las actas renombradas como `TIPO_ID_NOMBRESEDE.pdf`, sin fecha (por ejemplo `VISITA_155_QUEBRADONA.pdf`; si la sede tiene varias del mismo tipo, la más antigua va sin número y las siguientes con `_2`, `_3`…), `EQUIPOS_<ID>.xlsx` (equipos y cambios de serial) e `INFORME_<ID>.txt` (cambios entre actas y, al final, los **errores e inconsistencias** de los PDF de la sede: sin fecha, sin ID, municipios o nombres distintos, cambios de serial a revisar). Ver [Equipos](#equipos-alcance--entrega).
- `REPORTE_GENERAL.xlsx`, generado al terminar: el mismo consolidado de antes (hojas **Final**, **Equipos**, **Cambios de serial** y **Observaciones**) con **todas las sedes analizadas** una debajo de otra, ordenadas por municipio y sede (la columna `Carpeta` es `MUNICIPIO\ID_SEDE`), sin hojas por municipio ni por sede. Luego, la hoja **Sin clasificar** (PDFs que no son actas, duplicados o ilegibles) y la hoja **Revisar**: todos los errores e inconsistencias de los informes de las sedes en una sola lista. Si el reporte está abierto en Excel, se guarda una copia con la fecha en el nombre.

### Corregir a mano (`CORRECCIONES.xlsx`)

Al terminar, el programa actualiza `Descargas\reportes\CORRECCIONES.xlsx` (fuera de las carpetas `EXTRACCION_*`, así se conserva entre ejecuciones). Tiene una fila por PDF con problemas: sin ID, sin fecha, municipio no oficial o no encontrado, municipio o nombre distinto al de las otras actas de la sede, ID del nombre distinto al de la carpeta, mismo PDF en dos sedes, PDF que no parece acta, o alcance/entrega con equipos cuyo serial no se pudo leer (o con seriales cuyo equipo no se reconoció).

1. Abre el archivo y lee la columna **Problema**: dice qué escribir. **Leído del PDF** muestra lo que se leyó y **Municipio sugerido**, el municipio oficial más parecido.
2. Escribe solo lo que haya que corregir en **ID**, **Fecha** (`DD-MM-YYYY`), **Municipio**, **Sede** o **Tipo** (`ALCANCE`, `ENTREGA` o `VISITA`), o el serial en la columna de cada equipo (una por equipo de `reglas.json`; si hay varios, como los dos Puntos PoE, sepáralos con coma). Los seriales escritos reemplazan los leídos de ese equipo en esa acta, y los seriales *Sin identificar* de esa acta se quitan. Las celdas vacías no cambian nada.
3. Guarda, cierra Excel y vuelve a ejecutar sobre la misma carpeta: lo escrito reemplaza lo leído del PDF.

Cada fila se reconoce por el contenido del PDF, no por su ruta, así que sirve aunque el archivo cambie de carpeta. Lo escrito no se borra: en las siguientes ejecuciones, las filas ya resueltas quedan como `sin problemas en la última ejecución`. Si el archivo está abierto al terminar, las filas nuevas se guardan en una copia con la fecha en el nombre. Un valor no válido (un ID con letras, una fecha mal escrita) se ignora y se avisa en el log.

### Cómo identifica cada acta

- **Qué PDFs revisa:** todos los de la carpeta y sus subcarpetas, estén o no en las ubicaciones de `reglas.json`. Las carpetas `EXTRACCION_*` (resultados anteriores) se ignoran.
- **Duplicados:** un PDF idéntico a otro **con la misma fecha de carpeta** (o sin ella) dentro de la misma sede es una copia y va a *Sin clasificar*. Si está en dos sedes, se conserva en ambas y el informe lo avisa. Si está bajo otra fecha de carpeta (por ejemplo, el alcance copiado a `SOPORTE TECNICO\06_02_2026`), se toma como otra acta de la sede, con esa fecha.
- **Qué lee de cada PDF:** el **tipo** sale del nombre (`ACTA_ALCANCE…`, `ACTA_VISITA…`) o, si no, del título del PDF. Si el PDF está escaneado y su nombre trae el tipo sin la palabra ACTA (`VISITA 155.pdf`), también se toma. Si es un escaneado cuyo nombre no dice nada (`scan001.pdf`), se lee con OCR **solo la primera página** para buscar el título. El **ID** sale de la carpeta de sede en la que esté o, si no está en ninguna, del nombre del archivo (`ID#155`, `ID155`, `ACTA_VISITA_155`), porque no aparece dentro del PDF. Si la carpeta y el nombre no coinciden, manda la carpeta y el informe lo avisa. El **municipio** y la **sede** salen del contenido (`MUNICIPIO …`, `NOMBRE INSTITUCIÓN O SEDE EDUCATIVA …`, `NOMBRE DEL ESTABLECIMIENTO …`) o, si no, de la carpeta de sede. La **fecha** sale como en el resto del programa.
- **Nombre de la sede:** `C. E. R CHOCO` y `C.E.R. EL CHOCO` son el mismo nombre: se comparan sin puntos, espacios ni artículos. Si un acta digital trae el nombre, manda sobre los leídos por OCR. Solo se avisa cuando los nombres de verdad difieren. Igual con el municipio: si una de las actas trae un municipio oficial, uno ilegible del OCR en otra acta no se usa ni se avisa.
- **Municipios sin duplicar:** el municipio leído se compara con la lista oficial de los 125 municipios de Antioquia (`municipios` y `alias_municipios` en `reglas.json`). Da igual que venga con o sin tildes, en mayúsculas, con `(ORIENTE)` o con errores pequeños del OCR: `San Rafael`, `SAN RAFAEL (ORIENTE)` y `SAN RAFAFL` van a la misma carpeta. Si un municipio no está en la lista, se conserva tal como se leyó, los parecidos se unen y la sede queda marcada para revisar.
- **Actas sin ID:** se asignan a la sede de otra acta con el mismo código DANE, o con el mismo municipio y nombre de sede, solo si corresponden a un único ID. Si no, van a `<MUNICIPIO>\SIN_ID_<SEDE>` y el informe indica las sedes posibles. Si tampoco se lee el municipio o la sede, cada PDF va en su propia carpeta `SIN_ID_<ARCHIVO>_<código>`, para no mezclar equipos de sedes distintas.
- **Tipo de cada acta en el análisis de equipos:** como no siempre hay carpetas de origen, las visitas y los alcances se leen como soportes (sus observaciones describen cambios de serial) y la entrega como la instalación original.

### Logs

Cada ejecución crea `logs/extraccion_<AAAAMMDD_HHMMSS>.log`:

- En consola solo aparece lo esencial (nivel INFO).
- En el archivo queda todo el detalle (DEBUG), con las trazas completas de los errores. Es lo primero que conviene revisar si algo falla.

### Códigos de salida

| Código | Significado |
|---|---|
| 0 | Todo correcto |
| 1 | Error en `reglas.json`, o algún PDF no se pudo leer (ver *Sin clasificar*) |

### Problemas frecuentes

- **Falla la instalación de librerías**: revisa la conexión a internet y vuelve a abrir `file.bat`.
- **Las actas escaneadas no aparecen**: falta Tesseract o el idioma `spa`. Lo confirma el log.
- **`No hay PDFs en esa carpeta`**: la ruta no contiene PDFs, ni directamente ni en sus subcarpetas.
- **Una sede sale en `SIN_ID_…` o `SIN_MUNICIPIO`**: el ID no estaba en el nombre del archivo ni en una carpeta de sede, o el municipio no se pudo leer. La pestaña **Resumen** indica qué revisar.
- **Error al escribir una sede**: cierra el Excel o el PDF abiertos de esa sede, o espera a que OneDrive termine de sincronizar, y vuelve a ejecutar.

## Reglas de identificación

Están en `reglas.json`, sin tocar el código:

- `municipios` / `alias_municipios`: lista oficial para reconocer el municipio (ver arriba).
- `equipos` / `marcas`: palabras clave para relacionar los equipos entre actas.
- Un archivo es acta si es PDF y su nombre contiene `ACTA` y un tipo (`ALCANCE`, `ENTREGA`, `VISITA`), o su título lo dice, o es un escaneado cuyo nombre trae el tipo.

## Fechas

1. Fecha en el nombre de la carpeta (DD-MM-YYYY) o, si no hay, en el nombre del archivo.
2. Texto del PDF (fecha de visita, del acta, de entrega, "en la ciudad de…", 01/06/2026, 2026-06-01, "marzo 15 de 2026").
3. Si el texto no tiene fecha, OCR en español (imagen en gris, lectura fila por fila para no separar cada equipo de su serial). Si así tampoco aparece, se vuelve a leer el encabezado de la primera página en blanco y negro, porque la fecha suele estar impresa en gris claro (unos segundos más por acta escaneada sin fecha).
4. Último recurso: fecha de creación guardada en el PDF (`PDF_METADATOS`, confianza BAJA, queda en `REVISAR`).
5. Si no hay ninguna, la fecha queda como `FECHA_PENDIENTE` en los Excel y el acta queda en `REVISAR`.

La fecha no va en el nombre del archivo: se usa para ordenar las actas y aparece en los Excel y el informe.

## Equipos (alcance / entrega)

Con las actas de ALCANCE y ENTREGA de cada sede se generan, junto a las actas:

- `EQUIPOS_<ID>.xlsx`: equipos del acta **más reciente** (solo con serial), con los cambios de serial aplicados.
- `INFORME_<ID>.txt`: lo que cambia frente a las actas más antiguas (coinciden, cambian de nombre, no aparecen,
  nuevos y diferencias de marca) y los errores e inconsistencias de la sede.

El `REPORTE_GENERAL.xlsx` junta los `EQUIPOS_<ID>.xlsx` de todas las sedes.

El cruce entre actas se hace **por serial**, no por el orden de la tabla: `POE1_…` de la entrega se relaciona
con el Punto PoE del alcance que tenga su mismo serial, y el informe muestra el nombre original.

Los nombres se relacionan por palabras clave definidas en `reglas.json` (`equipos` y `marcas`):
`AP Outdoor` del alcance = `SERIAL_APOUTDOOR_CAMBIUMNETWORKS_…` de la entrega. Para un equipo nuevo, añade su clave allí.
Al comparar seriales, `O`/`0` e `I`/`1` se consideran iguales (errores típicos del OCR).

**Seriales de actas escaneadas (modo masivo):** el OCR suele cambiar letras (`K1T` por `KIT`, `/84` por `/R4`). Cada serial leído por OCR se compara con los seriales de las actas **digitales** de la misma sede, incluida la tabla de equipos de la visita. Si se parece mucho a uno solo de ellos (85 % o más, contando como iguales las letras que el OCR confunde), se toma el serial digital y también su equipo, si el OCR no lo había reconocido. En la hoja Final, la columna Verificación dice `OK: el OCR leyó …; se tomó el de VISITA_…`. Si no hay un acta digital con qué confirmarlo, el serial queda tal como se leyó, con la nota `leído por OCR … compáralo con el PDF`.

**Cuántos equipos debe tener cada sede:** todas tienen la misma dotación, definida con `cantidad` en `equipos` de `reglas.json` (1 de cada uno y 2 Puntos PoE). Si la tabla de cantidades de una entrega digital (`Nombre / CANT`) dice otra cosa, por ejemplo una sede con 3 Puntos PoE, manda lo que diga el acta, también para el alcance de esa sede. Cada acta se revisa unidad por unidad: con 2 Puntos PoE y 1 serial leído, el informe y `CORRECCIONES.xlsx` dicen `Punto PoE (1 de 2)` y la hoja Final tiene una fila "Serial no leído" por cada unidad que falta. Si se leen más seriales de los que tiene la sede, también se avisa (puede ser un serial repetido o mal leído). En una entrega escaneada la cantidad no se lee, porque el OCR mezcla las columnas y confunde los números escritos a mano: se usa la cantidad por defecto.

## Cambios de serial (soporte técnico / soporte de mejora)

Las actas de `SOPORTE TECNICO` y `SOPORTE DE MEJORA` se leen **de la más antigua a la más reciente**
(las que no tienen fecha, al final). De cada una se toma la sección `OBSERVACIONES` y se buscan los seriales:
según la palabra que va justo antes, el serial **sale** (`sale`, `retirado`, `daño`, `quemado`, `reemplazo del`…)
o **entra** (`entra`, `instalado`, `por el`, `nuevo`…). Cada serial que sale se empareja con el siguiente que entra.

En `EQUIPOS_<ID>.xlsx` (y en el reporte general) todas las hojas empiezan con **ID** y **Carpeta**
(`MUNICIPIO\ID_SEDE`):

- Hoja **Final**: una fila por equipo, cambie o no. Acta base, serial original (el primero de
  toda su historia), serial actual en la sede, estado (`Sin cambios` / `Cambió N veces`), número de cambios,
  fecha y acta del último cambio, historial completo (`fecha: X → Y (acta) | …`) y verificación.
  Un cambio que no encaja con ningún equipo del acta base sale en su propia fila como `No está en el acta base`.
- Columna **Serial vigente** en la hoja `Equipos`: el serial tras aplicar todos los cambios del mismo equipo (X → Y → Z).
- Hoja **Cambios de serial**: Fecha / Acta / Soporte / Equipo / Serial retirado / Serial instalado / Verificación.
  `Verificación` es `OK` si el serial retirado figuraba instalado antes (en un alcance/entrega o en un cambio
  anterior); si no, `REVISAR` (suele indicar un acta que falta o que no se pudo leer) y se anota en el INFORME.
- Hoja **Observaciones**: el texto de la sección de cada acta de soporte, para revisarlo a mano.

Las actas escaneadas necesitan Tesseract (OCR) con el idioma español; sin él quedan fuera y se avisa en el log.
Las páginas escaneadas de cabeza o de lado se enderezan solas antes de leerlas. Ver [Instalación](#instalación).

## Actualizaciones automáticas

`file.bat` arranca `launcher.py`. Este ejecuta `updater.py` y luego la aplicación (`local/extraer_local.py`). No hace falta Git ni una cuenta de GitHub.

1. Consulta la última **Release** publicada en `github.com/MatBTech/extraccion_visitas` (HTTPS, sin credenciales). Si su tag coincide con el de `version.json`, arranca directo.
2. Si hay una versión nueva, descarga el zip del commit exacto de ese tag. Antes de tocar nada, comprueba que el zip sea de ese commit, que esté íntegro, que no tenga rutas fuera de la carpeta y que todos los `.py` compilen.
3. Reemplaza **solo los archivos que cambiaron**, guarda una copia de los anteriores en `.update/respaldo/` y anota la operación en `.update/pendiente.json`. Si algo falla (archivo bloqueado, error de `pip`), restaura la versión anterior. Si el proceso se corta, la restaura en el siguiente arranque.
4. Si cambió `requirements.txt`, instala las librerías nuevas.
5. Sin internet, si GitHub no responde o si la versión no es válida, abre la versión instalada.

Nunca se escriben ni se borran: `.venv/`, `tessdata/`, `logs/`, `EXTRACCION_ACTAS/`, `.env`, `config.json`, `version.json` ni `.update/`. Si una versión deja de incluir un archivo, el archivo local tampoco se borra.

- **Desactivar** en un equipo: crea `config.json` con `{"actualizar_automaticamente": false}`.
- Una carpeta con `.git` (copia de desarrollo) nunca se actualiza sola.
- Las instalaciones anteriores a este sistema no tienen `launcher.py`: cópiales esta versión una vez y a partir de ahí se actualizan solas.

### Publicar una versión

1. Sube los cambios a `main` y comprueba que las pruebas pasan.
2. En GitHub: **Releases → Draft a new release → Choose a tag**, escribe un tag nuevo (por ejemplo `v1.2.0`) sobre `main` y pulsa **Publish release**.
   También desde la consola: `git tag v1.2.0` + `git push origin v1.2.0`, y después crear la Release de ese tag en GitHub.

Solo cuentan las Releases publicadas: un tag sin Release, un borrador (*draft*) o una *pre-release* no se distribuyen. Sirven para probar antes. Cada tag debe ser nuevo: el actualizador compara el nombre del tag, no la fecha. No publiques `config.json` ni datos en el repositorio.

## Pruebas

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Para que se ejecuten solas antes de cada `git push` (y lo cancelen si alguna falla), activa el hook una vez en cada equipo de desarrollo:

```powershell
git config core.hooksPath .githooks
```

Prueba los archivos tal como están en la carpeta, no el commit: antes de subir, comprueba con `git status` que no falte nada por incluir.
