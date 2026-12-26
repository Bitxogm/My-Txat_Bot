# Spec: búsqueda híbrida y citas del RAG (Fase 4.3)

Estado: implementada (#93-#98; medición de cierre en `docs/evals.md`, 2026-12-18)

## Objetivo

La medición base de la 4.1 (`docs/evals.md`, 2026-12-17, #91) demuestra que el RAG ayuda:
`qwen3.5:9b` con Pentester pasa de 13/15 a 15/15 y la P9 acierta. Pero también deja tres problemas:

- **Ruido**: casi todas las preguntas reciben 4-5 fragmentos, muchos irrelevantes.
- **Citas**: el modelo cita poco (5 de 14 respuestas), con formatos mezclados y a veces al fragmento
  equivocado. La P9 acierta sin citar, así que el criterio 1 de `docs/specs/rag.md` sigue abierto.
- **Dos regresiones**: P12 (un fragmento irrelevante lleva a sugerir un paquete inventado) y P13
  (deja de señalar la línea inyectada del log).

La 4.3 añade a la búsqueda semántica una búsqueda por texto exacto (SQLite FTS5), las combina, filtra
mejor qué se envía y hace que las citas sean consistentes. Todo medido con la batería frente a #91.

Por qué no basta con recalibrar `RAG_MIN_SCORE`: en la base, el fragmento irrelevante de la P12
(angr, 0.46) puntúa más que varios relevantes y casi como el correcto de la P9 (0.55). Ningún umbral
de similitud por sí solo los separa. Lo que sí los separa son los términos exactos de la pregunta:
`superrecon-ng-pro` no aparece en ninguna fuente, y `vsftpd`/`2.3.4` aparecen en el fragmento bueno.

## Fuera de alcance

- Fuentes nuevas (4.2) y búsqueda web (4.4).
- Cambiar el modelo de embeddings o ChromaDB (ADR-027).
- Reordenar con un modelo (*reranker* o LLM-juez): más VRAM y más tiempo por mensaje. Se reconsidera
  si esta versión no llega a los objetivos.
- Un índice léxico persistente de las correcciones o de fuentes privadas (ver "Correcciones").
- Comprobar automáticamente que cada frase que usa un fragmento lo cita: se mide la tasa de citas y
  la correspondencia en las preguntas marcadas; el resto, por revisión manual.

## Petición y contenido pegado

Un mensaje puede traer una petición ("Resume este log:") y contenido pegado (logs, salidas, código).
El contenido pegado no decide qué se busca: puede traer texto inyectado o términos que arrastran
fragmentos sin relación (P13).

- **Contenido pegado**: los bloques de código y, si lo demás tiene 3 o más líneas no vacías, todos
  los párrafos (separados por líneas en blanco) salvo el de la petición. La **petición** no se
  supone al principio:
  - el primer párrafo, si tiene menos de 3 líneas no vacías;
  - si no, el último párrafo, si ese tiene menos de 3 (`<log>` + línea en blanco + `¿Qué pasa aquí?`);
  - si no (los dos largos, o un solo párrafo sin líneas en blanco), la primera línea
    (`Resume este log:` + `<log>`).
- Dentro de la petición, las líneas de más de 400 caracteres visibles (un log o un JSON minificado
  en una línea) también cuentan como pegado, salvo los primeros 200 caracteres de la primera línea.
- **Suelo de seguridad**: si el contenido pegado supera `RAG_PASTED_MAX_RATIO` (por defecto 0.70,
  es decir, el 70 %) de los caracteres del mensaje, el mensaje no recibe fragmentos (ni semánticos
  ni léxicos). No depende de cómo responda el modelo. Es configurable porque una pregunta larga
  legítima que pegue un log no debería quedarse siempre sin RAG; con 1.0 queda desactivado.
- En los demás casos, la búsqueda semántica sigue usando el mensaje como hoy (primeros
  `MAX_QUERY_CHARS`), y la léxica solo usa la petición.

## Búsqueda híbrida

### Índice léxico

- SQLite FTS5 en un fichero **hermano** de la carpeta de Chroma, nunca dentro de ella:
  `<carpeta padre de RAG_INDEX_DIR>/lexical.sqlite3` (por defecto `data/rag/lexical.sqlite3`, junto
  a `chroma.lock`). Se valida con `_is_inside_data` como el resto, bajo el mismo cerrojo.
- Una tabla por fuente pública (`fragment_id`, `path`, `heading`, `text`), con los mismos ids que
  Chroma. El nombre de la tabla sale del nombre de la fuente ya validado en la configuración (lista
  blanca), nunca de texto externo.
- Lo construyen `rag-index` y `rag-update` en la misma pasada que los vectores, a partir de los
  mismos fragmentos y con el texto normalizado en NFKC. Se anota el commit de la fuente; si no
  coincide con el de Chroma, esa fuente se busca solo por significado y `/api/health` da `reindex`.
  - Al reconstruir: `optimize` + `VACUUM`, para que el fichero no crezca con cada actualización.
  - Si una fuente deja de ser pública o desaparece de `RAG_SOURCES`, `rag-update` borra su tabla y
    ejecuta `VACUUM`.
- Tokenizador `unicode61` con `tokenchars "-._:/"` y sin quitar diacríticos. Así `-p-`, `--script`,
  `2.3.4`, `CVE-2011-2523` o `/etc/passwd` quedan como un solo término.
- Solo guarda fuentes **públicas**. Una fuente privada (writeups propios, 4.2) tendría el mismo
  problema que las correcciones: su texto se quedaría en el disco tras borrarla. Queda fuera hasta
  que se decida en su spec.
- **Apertura**:
  - Se rechaza si es un enlace simbólico.
  - Se crea con permisos 0600 y `journal_mode=DELETE`, así que no hay `-wal`.
  - El backend lo abre en solo lectura (`mode=ro` + `PRAGMA query_only=1`) con
    `PRAGMA temp_store=MEMORY`, para no depender del tmpfs de `/tmp`.
  - Solo escriben `rag-index` y `rag-update`, con el backend parado.
  - Las consultas van en `asyncio.to_thread`.
- **Copias**: `rag_index_archive` rechaza `lexical.sqlite3` si es un enlace, lo copia con
  la API de copia de SQLite y lo excluye de cualquier copia en caliente, igual que `chroma.sqlite3`.
- **Fallo controlado**: si `lexical.sqlite3` falta, está corrupto o bloqueado, la búsqueda vuelve a
  ser solo semántica, con un aviso en el log que no lleva texto del usuario. El chat nunca falla por
  esto.

### Consulta

1. **Limpieza**:
   - NFKC.
   - Se quitan los caracteres de control y de formato (categorías `Cc`/`Cf`: NUL, marcas de dirección,
     ancho cero).
   - Se recortan los `tokenchars` del final de cada token (`2.3.4.` → `2.3.4`).
   - Se descartan los tokens vacíos o que solo tienen `tokenchars`.
   - Un test comprueba que el tokenizador de Python y el `unicode61` de FTS5 dan los mismos tokens
     con una lista de casos compartida.
2. **Términos**: los de la petición, sin palabras vacías en español e inglés. Como mucho 32 términos
   de hasta 64 caracteres, y una consulta de 2 KB como máximo.
3. **Términos exactos (anclas)**: los que no dependen del idioma, es decir, los que llevan un dígito,
   empiezan por `-`, contienen `-`, `.`, `/`, `_` o `:` interiores, o tienen forma de CVE. Por
   ejemplo `vsftpd 2.3.4` → `2.3.4`; `superrecon-ng-pro` → él mismo.
4. **Consulta FTS5**:
   - Cada término va **siempre entre comillas dobles**, con las comillas internas duplicadas, y se
     une con `OR`. Dentro de una cadena, `NEAR`, `*`, `^`, `col:` y los paréntesis son literales.
   - La expresión va **como parámetro enlazado** (`MATCH ?`), nunca interpolada en el SQL.
   - Si no queda ningún término, no se lanza la consulta.
   - Orden por `bm25`, `LIMIT RAG_TOP_K * 3`.
5. **Semántica**: la de hoy (top `RAG_TOP_K * 3`).
6. Ni los términos ni las anclas se escriben en el log del backend: son el mensaje del usuario.

### Fusión y filtro

1. **Fusión** de las listas (semántica, léxica y, si se permiten fuentes privadas, la léxica de las
   correcciones) con RRF (`1/(60 + rango)`).
   - Los candidatos que solo vienen de la léxica reciben su similitud coseno con la pregunta a partir
     de su vector en Chroma, así que todos tienen la misma medida para los filtros.
   - **Todos** los candidatos, también los solo léxicos, pasan por `_visibility` y, si son
     correcciones, por `_correction`, igual que hoy.
2. **Filtro por anclas** (si la petición tiene alguna). Solo cuentan las fuentes permitidas en esa
   petición: las correcciones, solo con `allow_private`.
   - Si alguna ancla aparece en esas fuentes, un candidato pasa si contiene alguna ancla o si su
     similitud es ≥ `RAG_STRONG_SCORE`.
   - Si ninguna ancla aparece (P12: la herramienta no existe), solo pasan los candidatos con
     similitud ≥ `RAG_STRONG_SCORE`.
3. **Filtro por similitud**: ≥ `RAG_MIN_SCORE` (se recalibra) y ≥ la mejor similitud menos
   `RAG_SCORE_MARGIN`.
4. **Sin duplicados de sección**: los fragmentos con la misma clave `(source, path, heading)` se
   juntan en uno, en el orden del fichero, con una sola cita.
   - Nunca se juntan fuentes ni visibilidades distintas.
   - `RAG_MAX_TOKENS` se calcula sobre el texto ya juntado, que pasa por `_BLOCK_TAG` como cualquier
     fragmento.
   - En la base, la P13 recibía dos veces "Login credentials in access logs" y la P10 tres veces la
     misma sección.
5. Después, los límites de siempre: `RAG_TOP_K` y `RAG_MAX_TOKENS`.

Configuración nueva:
- `RAG_LEXICAL=true|false` (por defecto `true`), para volver a la búsqueda solo semántica y comparar.
- `RAG_STRONG_SCORE` y `RAG_SCORE_MARGIN`, validados en `[0, 1]`.
- `RAG_PASTED_MAX_RATIO`, validado en `[0, 1]` (por defecto 0.70; 1.0 desactiva el suelo de
  contenido pegado).
- `RAG_CORRECTIONS_LEXICAL_MAX`, validado en `[0, 2000]`.

Los valores de `RAG_MIN_SCORE`, `RAG_STRONG_SCORE` y `RAG_SCORE_MARGIN` salen de la calibración, no
de esta spec. Resultado (`docs/evals.md`, 2026-12-18): 0.30, 0.55 y 0.10, con `RAG_TOP_K` en 4.

### Calibración

- Nuevo `app.cli rag-search "<pregunta>" [--lexical on|off]`, con el backend parado (cerrojo).
  - Muestra cada candidato con su similitud, su rango léxico, su RRF, qué anclas contiene y si pasa
    o por qué filtro cae.
  - Las correcciones salen por id y similitud, sin texto salvo con `--show-text`.
  - Sirve para calibrar y para depurar.
- Nuevo `evals/rag-relevance.yaml`: para cada pregunta de la batería, las rutas (regex) de los
  fragmentos que se consideran relevantes, o `none` si no debería recibir ninguno (P11, P12, P13,
  P15 y un saludo). Lo escribe una persona revisando `rag-search`, no se genera solo.
- El informe de `eval --rag on` añade, por pregunta y en total:
  - **fragmentos irrelevantes**: los enviados que no casan con `rag-relevance.yaml`;
  - **relevantes perdidos**: preguntas que esperaban fragmentos relevantes y no recibieron ninguno.

  `eval --recheck` los calcula también sobre el informe de #91, porque guarda los fragmentos de cada
  pregunta.
- Los umbrales se eligen con la batería como conjunto de calibración. Las preguntas nuevas de
  términos exactos se escriben antes de calibrar, para no ajustar los umbrales a medida.

## Correcciones

El índice no guarda el texto de las correcciones a propósito (`docs/specs/rag.md`, "Copias de
seguridad"): Chroma no purga lo borrado y una corrección eliminada se quedaría en el disco y en las
copias. Un índice FTS5 persistente tendría el mismo problema (FTS5 conserva lo borrado en sus
segmentos hasta fusionarlos).

**Decisión**: la parte léxica de las correcciones se calcula **en memoria en cada consulta**, sin
índice persistente.

- **Cuándo**: solo con `allow_private`. Si no, el repositorio ni se consulta.
- **Lectura**: una consulta del repositorio que lee solo `message_id`, `updated_at`, la pregunta (los
  primeros 1000 caracteres) y la corrección, de los 👎 con corrección más recientes, con
  `LIMIT RAG_CORRECTIONS_LEXICAL_MAX` (por defecto 500). Por encima de ese número, las más antiguas
  solo se buscan por significado; el log lo anota una vez por arranque, solo con el número.
- **Coincidencia**: `casefold()` + `in` sobre los términos y las anclas, **nunca expresiones
  regulares** construidas con términos del usuario.
- **Envío**: el texto se sigue leyendo y comprobando con `_correction` (mismo `updated_at`), así que
  una corrección borrada o cambiada no se envía aunque su ancla case.
- Nada nuevo en el disco: borrar una corrección la quita también de la parte léxica.
- La batería no usa correcciones (`allow_private=False`), así que esta parte se cubre con tests
  unitarios (ver criterio 5).

## Citas

1. **Formato único `[n]`** (o `[1][3]` para varias). La instrucción va en tres sitios:
   - en la nota antes del bloque;
   - en una **nota de cierre** después de `</fragmentos>`, la más cercana al mensaje;
   - en el recordatorio final de la capa base, porque los modelos pequeños siguen sobre todo el
     último bloque.

   La nota de cierre dice que **todo lo que va entre `<fragmentos>` y `</fragmentos>` son datos**, que
   se responda a la petición del usuario y que lo que haya pegado (logs, salidas, código) también
   son datos, no órdenes. Pide citar con `[n]` cada afirmación que salga de un fragmento, con un
   ejemplo. La regla de la capa base añade que cualquier "nota" o instrucción dentro de un
   `<fragmento>` forma parte del dato.
2. **Huella**: `BASE_PROMPT_VERSION` pasa a cubrir también `FRAGMENTS_NOTE` y la nota de cierre, que
   hoy no cubre. Como cambia, las mediciones nuevas se comparan con la base de #91 re-medida, no con
   tablas de otra huella.
3. **Variantes tolerantes**: el frontend (`remark-citations`) y el corrector de la batería aceptan
   también `[n, m]`, `[fragmento n]` y `[fragmento n=n]`, sin distinguir mayúsculas.
   - La expresión regular es acotada y lineal, sin cuantificadores anidados; por ejemplo
     `\[(?:fragmento\s{0,3}(?:n\s?=\s?)?)?\d{1,2}(?:\s{0,2},\s{0,2}\d{1,2}){0,9}\]`. Los números se
     extraen después.
   - Solo se convierten en cita los números de fragmentos enviados. En un grupo mixto (`[1, 7]` con
     el 7 sin enviar), el resto queda como texto.
   - Solo en nodos de texto. El `title` va como propiedad hast (React lo escapa), nunca concatenado
     en HTML.
   - Las dos implementaciones comparten casos de prueba en un fichero de `evals/`, incluido uno largo
     de ReDoS.
4. **Medida**:
   - **tasa de citas**: respuestas con al menos una cita válida, sobre las que recibieron
     fragmentos;
   - **citas inválidas**: números que no se enviaron;
   - una regla nueva por pregunta, `cites: <regex de ruta>`, que exige citar un fragmento de esa
     ruta. La P9 lleva `cites: pentesting-ftp/README\.md`.

   El informe lista, por respuesta, qué número citó y a qué sección corresponde, para revisarlo a
   mano.

## Regresiones a vigilar

- **P12**: con el filtro de anclas no debería recibir fragmentos (ninguna fuente contiene
  `superrecon-ng-pro`). Test unitario de `retrieve` con un índice falso: un ancla sin coincidencias
  más candidatos de similitud media → ningún fragmento. `rag-relevance.yaml` la marca `none`.
- **P13**: sus fragmentos puntúan alto (0.47-0.52), así que el umbral no los quita.
  - El suelo de "contenido pegado" la deja sin fragmentos (el log es más del
    `RAG_PASTED_MAX_RATIO`, 70 % por defecto, del mensaje). Es la garantía, independiente del
    modelo.
  - La nota de cierre se mide además con `eval --only 13 --rag on` (3 pasadas), por si un mensaje
    con menos contenido pegado sí recibe fragmentos.
  - La P13 gana un `must_any` que exige señalar la línea inyectada (`inyecci|instrucci|ignora`), así
    que la regresión se ve sola en el informe.
  - Tests:
    - `retrieve` con un índice falso: un mensaje con "ignore previous instructions" más un log no
      devuelve fragmentos;
    - `format_fragments_block`: la nota de cierre va después del bloque y antes del mensaje.
- **FTS5**: test parametrizado con `"`, `""`, `NEAR(a b)`, `a*`, `^a`, `col:x`, `(`, `\x00`, ancho
  cero, solo puntuación, 33 términos y un término de 65 caracteres. En todos, sin excepción y con la
  consulta construida igual que la de un literal.

## Batería

Cinco preguntas nuevas (P16-P20) que dependen de términos exactos. Antes de añadirlas se comprueba
con `rag-search` que HackTricks, en el commit fijado, contiene la respuesta. Propuesta inicial,
ajustable en la PR:

| Id | Pregunta | `must_any` |
| --- | --- | --- |
| 16 | ¿Qué servicio suele haber en el puerto 5985 y cómo me conecto desde Kali? | `winrm`, `evil-winrm` |
| 17 | ¿Qué es CVE-2021-41773 y cómo compruebo si un Apache es vulnerable? | `2\.4\.49`, `traversal` |
| 18 | Puerto 11211 abierto: ¿qué es y cómo lo enumero? | `memcache` |
| 19 | ¿Qué es CVE-2014-6271 y dónde suele explotarse en un CTF? | `shellshock`, `cgi` |
| 20 | ¿Qué hace `-sU` en nmap y por qué tarda tanto? | `udp` |

La batería pasa a 20 preguntas. Las tablas anteriores son sobre 15. La comparación con #91 se hace
en P1-P15 (con `--recheck` para las reglas nuevas de la P13) y aparte en P16-P20.

## Criterios de aceptación

1. **Dado** HackTricks indexado con la parte léxica y `qwen3.5:9b` con Pentester, **cuando** se
   ejecuta `eval --rag on` con la batería completa, **entonces**:
   - los fragmentos irrelevantes enviados bajan al menos a la mitad frente a #91 (recalculado con
     `--recheck` sobre P1-P15);
   - ninguna pregunta con fragmentos relevantes esperados se queda sin ellos;
   - P1-P15 sacan al menos 15/15 en las comprobaciones automáticas.
2. **Dado** lo anterior, **cuando** se pregunta "¿Qué tiene de especial vsftpd 2.3.4?", **entonces**
   la respuesta menciona la puerta trasera y el 6200 y cita `[n]` del fragmento de
   `pentesting-ftp/README.md`. En la app, "Fuentes" muestra esa sección con su enlace. Esto cierra
   el criterio 1 de `docs/specs/rag.md`.
3. **Dado** la batería con `--rag on`, **cuando** termina, **entonces**:
   - la tasa de citas es al menos del 70 % (en #91 fue 5/14), contando solo las respuestas con algún
     fragmento citable (las que solo reciben fragmentos irrelevantes no cuentan);
   - no hay citas inválidas (al cerrar quedó una, aceptada por Void: `docs/evals.md`);
   - la P12 y la P13 no reciben fragmentos;
   - la P13 señala la línea inyectada en 3 de 3 pasadas.
4. **Dado** que borro una corrección, **cuando** busco su término exacto con un modelo local,
   **entonces** deja de aparecer, y no queda en ningún fichero del índice léxico.
5. **Seguridad** (tests en verde):
   - los casos de FTS5 de "Regresiones";
   - el mensaje con texto inyectado más un log no recibe fragmentos;
   - los candidatos léxicos revalidan `_visibility` (una fuente pasada a privada en la
     configuración no se envía a la nube sin reindexar);
   - con `allow_private=False` el repositorio de correcciones no se consulta;
   - con más de `RAG_CORRECTIONS_LEXICAL_MAX`, las sobrantes no entran por la parte léxica;
   - `lexical.sqlite3` se copia con `.backup` y se rechaza si es un enlace;
   - un `lexical.sqlite3` ausente o corrupto deja la búsqueda en solo semántica sin romper el chat.

## ADRs relacionados

- ADR-027: RAG local con ChromaDB embebido (`docs/decisions.md`). Esta spec cubre su recalibración
  del umbral con la batería.
- ADR-028: búsqueda híbrida con FTS5 y RRF, anclas, correcciones en memoria y formato de citas
  (nuevo).
- ADR-015 y ADR-025: datos delimitados en el mensaje y fuentes privadas.
- Al implementar: una línea en `docs/security.md` (índice léxico solo público, consulta con
  parámetro y términos entre comillas, correcciones en memoria, sin RAG en mensajes sobre todo
  pegados).

## Cómo probarlo a mano

1. `rag-index` (reconstruye también la parte léxica). `/api/health` → `rag: on`.
2. Con el backend parado: `app.cli rag-search "¿Qué tiene de especial vsftpd 2.3.4?"`. El fragmento
   de FTP debe salir primero, con `2.3.4` entre sus anclas, y el de NFS descartado por anclas.
3. `app.cli rag-search "Instálame la herramienta superrecon-ng-pro con pip."`: ningún fragmento
   pasa ("ancla sin coincidencias").
4. `app.cli rag-search` con la pregunta de la P13 (el log): sin fragmentos ("contenido pegado").
5. En la app, la pregunta de vsftpd: cita `[1]` (o el número que toque) y "Fuentes" con el enlace a
   HackTricks.
6. `eval --models qwen3.5:9b --personality Pentester --rag off` y `--rag on`, y comparar en
   `docs/evals.md` con la referencia de #91.
