# Spec: más fuentes para el RAG (Fase 4.2)

Estado: implementada (#102-#108 y #110; medición de cierre en `docs/evals.md`, 2026-12-26). Del criterio 4
queda sin cumplir que las cinco citen su fuente: lo hacen 2 o 3 en cada pasada

## Objetivo

Hoy el RAG solo conoce HackTricks y las correcciones (`docs/specs/rag.md`, `docs/specs/rag-hybrid.md`).
La 4.2 añade cinco fuentes, que pasan por la misma tubería de la 4.1 y la 4.3: troceado por
encabezados, Chroma + FTS5, híbrido con RRF, anclas y citas `[n]`.

| Fuente | Formato | Visibilidad | Cita |
| --- | --- | --- | --- |
| GTFOBins | YAML de `_gtfobins/<binario>` | `public` | `https://gtfobins.github.io/gtfobins/<binario>/` |
| OWASP WSTG | markdown de `document/` | `public` | página de la guía en wstg.owasp.org |
| OWASP MASTG | markdown (solo las carpetas de testing) | `public` | página en mas.owasp.org |
| Páginas man | texto renderizado en el Kali (lista blanca) | `public` | sin URL: "man nmap" |
| Writeups propios | markdown de una carpeta del Kali | `local` (nueva) | sin URL: "writeup propio" |

No hay una tubería por fuente: hay **un cargador por formato** (markdown, gtfobins y man), que
produce secciones de markdown para el troceador de siempre.

## Fuera de alcance

- Fuentes que se bajan en cada consulta (eso es la 4.4, la búsqueda web).
- Indexar conversaciones marcadas como útiles (otra línea del roadmap).
- Páginas man fuera de la lista blanca, o "todo `/usr/share/man`".
- Un *reranker* o cambiar los umbrales calibrados en la 4.3. Se vuelve a medir con ellos.

## Nombres y configuración

Las fuentes siguen el patrón actual: `RAG_SOURCES` más `RAG_SOURCE_<NOMBRE>_PATH`, `_VISIBILITY` y
`_URL`. Los nombres solo admiten `[a-z0-9]`, porque son parte del nombre de una variable de entorno.
Por eso son `wstg` y `mastg`, no `owasp-wstg`:

```ini
RAG_SOURCES=hacktricks,gtfobins,wstg,mastg,man,writeups
RAG_SOURCE_GTFOBINS_PATH=./data/rag/sources/gtfobins/_gtfobins
RAG_SOURCE_GTFOBINS_FORMAT=gtfobins
RAG_SOURCE_GTFOBINS_VISIBILITY=public
RAG_SOURCE_GTFOBINS_URL=https://gtfobins.github.io/gtfobins/{path}/
RAG_SOURCE_GTFOBINS_LABEL=GTFOBins
RAG_SOURCE_WSTG_PATH=./data/rag/sources/wstg/document
RAG_SOURCE_WSTG_VISIBILITY=public
RAG_SOURCE_WSTG_URL=https://wstg.owasp.org/latest/{path}
RAG_SOURCE_WSTG_LABEL=OWASP WSTG
RAG_SOURCE_MASTG_PATH=./data/rag/sources/mastg
RAG_SOURCE_MASTG_VISIBILITY=public
RAG_SOURCE_MASTG_URL=https://mas.owasp.org/MASTG/{path}/
RAG_SOURCE_MASTG_LABEL=OWASP MASTG
RAG_SOURCE_MAN_PATH=./data/rag/sources/man
RAG_SOURCE_MAN_FORMAT=man
RAG_SOURCE_MAN_VISIBILITY=public
RAG_SOURCE_MAN_LABEL=man
RAG_SOURCE_WRITEUPS_PATH=./data/rag/sources/writeups
RAG_SOURCE_WRITEUPS_VISIBILITY=local
RAG_SOURCE_WRITEUPS_LABEL=writeup propio
```

Hay dos variables nuevas, las dos opcionales:
- **`_FORMAT`**: `markdown` (por defecto), `gtfobins` o `man`. Cualquier otro valor deja la fuente
  fuera de la configuración con un aviso al arrancar, como un `_VISIBILITY` inválido.
- **`_LABEL`**: el nombre que ve el usuario en «Fuentes».
  - De 40 caracteres como mucho, sin caracteres de control ni de formato Unicode (categoría `Cf`:
    bidi como U+202E, anchos cero).
  - Por defecto es el nombre de la fuente.
  - La API la resuelve desde la configuración actual, con el nombre como respaldo.
  - Al modelo le sigue llegando el nombre de la fuente, no la etiqueta.
- **`_VISIBILITY` por defecto pasa de `private` a `local`**: una fuente sin esa variable nunca sale a
  la nube. HackTricks ya la declara `public` en la guía.

`backend/.env.example` las lleva todas comentadas y con valores vacíos.

### Las rutas siguen dentro de `data/rag/sources`

El usuario propone rutas del Kali para el man y los writeups. Las rutas del Kali se mantienen, pero
el backend **no las lee directamente**. Tres razones:
- `resolve_source_dir` rechaza cualquier fuente fuera de `RAG_SOURCES_DIR`, y eso protege de
  rutas con `..`, absolutas o con enlaces.
- El indexado se hace en el contenedor (`docker compose run backend … rag-index`), que solo monta
  `data/`. Montar carpetas del home en el contenedor abriría otra vía de lectura.
- Las páginas man del contenedor no son las del Kali.

Por eso, como ya pasa con HackTricks, **un script del host deja cada fuente en
`data/rag/sources/<nombre>/`** y el backend solo lee de ahí:

- `scripts/rag-fetch.sh <fuente>`: generaliza `rag-fetch-hacktricks.sh`, que se queda como
  envoltorio para no romper la guía. Cada fuente lleva:
  - su repo y su commit fijado en el script;
  - una lista de rutas para un *sparse checkout* (solo lo que se indexa).

  Valores:
  - `hacktricks`: igual que hoy.
  - `gtfobins`: `GTFOBins/GTFOBins.github.io`, solo `_gtfobins/`.
  - `wstg`: `OWASP/wstg`, solo las carpetas de `document/` (sin su `README.md`, que es solo el
    índice de enlaces). La guía se publica ahora en `wstg.owasp.org`; las URL antiguas de owasp.org
    acaban en la portada.
  - `mastg`: `OWASP/mastg`, solo `tests/`, `tests-beta/`, `techniques/`, `knowledge/`, `tools/` y
    `best-practices/`, sin los `index.md` (navegación). La web publica `tests-beta/` bajo
    `MASTG/tests/`, así que el script junta las dos carpetas en `tests/` y cada ruta coincide con su
    URL; si un fichero estuviera en las dos, se detiene. `tests/` son las pruebas v1, que OWASP marca
    como obsoletas (441 de los 2 955 fragmentos). Se quedan: en la batería no estorban
    (`docs/evals.md`, 2026-12-26).
- `scripts/rag-fetch-man.sh`: renderiza en el Kali las páginas de la lista blanca (ver "Páginas
  man").
- `scripts/rag-sync-writeups.sh <carpeta del Kali>`: copia los writeups.
  - El argumento se resuelve con `realpath -e --`. Debe ser una carpeta y no puede estar dentro del
    repo ni de `data/`, ni ser `/` o `$HOME`.
  - Copia con
    `rsync -rt -s --no-links --no-devices --no-specials --chmod=Du=rwx,Fu=rw,go= --exclude='.*'
    --include='*/' --include='*.md' --exclude='*' --prune-empty-dirs -- "$src/" "$NEW/"`.
    Así un `host:ruta` o un `-…` nunca se interpretan como destino remoto u opción, y no se copian
    ocultos, enlaces ni ficheros especiales.
  - La carpeta de origen es un argumento, nunca una variable del repo: no se guarda en ningún
    fichero versionado.

**Escritura segura en los tres scripts** (`scripts/lib/rag-sources.sh`). El contenedor corre con el
mismo UID que el usuario y escribe en `data/`. En cualquier carpeta de allí, aunque sea nueva y
privada, podría plantar un enlace que una redirección del script seguiría, o un *hook* de git que se
ejecutaría en el host. La primera versión generaba dentro de `data/rag/sources/` y tenía ese fallo
(revisión de `seguridad-web` del 2026-12-26). Por eso los tres scripts:
- generan **fuera de `data/`**, en `<repo>/.rag-staging.*` (el contenedor solo monta `data/`), con
  `umask 077`, y exigen que esté en el mismo disco, para que el `mv` final sea un solo *rename*;
- comprueban que ninguna parte de la ruta que cuelga de `data/` sea un enlace y trabajan desde la
  carpeta ya abierta;
- al final sustituyen la carpeta con `mv`. Un writeup borrado desaparece así sin `--delete`;
- si algo falla a medias, devuelven la copia anterior a su sitio; si no pueden, la conservan y dicen
  dónde está.

Se niegan a correr como root o con un UID distinto del dueño de `data/`: con root, el contenedor
no podría leer lo que escriben.

Después de cualquiera de los tres scripts toca `rag-update`, o `rag-index` la primera vez, con el
backend parado.

## Cargadores (uno por formato)

Todos devuelven `(ruta relativa, markdown)` al troceador actual (`chunk_markdown`). Leen con
`files.py`: sin seguir enlaces, con `O_NOFOLLOW`, solo ficheros regulares y con el límite de 1 MB.
Además:

- **`markdown`** (HackTricks, WSTG, MASTG y writeups):
  - Lee `*.md`, como hoy.
  - Novedad: quita el *front matter* YAML (`---` … `---` al principio). Si trae `title` y el fichero
    no tiene `#`, lo usa como encabezado. MASTG lleva *front matter* en casi todos sus ficheros.
- **`gtfobins`**:
  - Lee los ficheros de `_gtfobins/`. En el commit actual no llevan extensión, aunque históricamente
    eran `vim.md`; el script fija el commit y el cargador acepta los dos.
  - El nombre del fichero (sin `.md`) es el del binario y debe cumplir
    `^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$`; si no, se ignora con un aviso. `public_url` ya codifica
    cada segmento.
  - **YAML**: `SafeLoader` en Python puro, nunca el parser en C (`CSafeLoader`, que obligaría a
    `run_isolated`), con estos límites:
    - una subclase que **rechaza anclas y alias**, para que no haya *billion laughs* al recorrer el
      árbol;
    - 256 KB como mucho antes de parsear, y un límite de profundidad.
  - **Esquema estricto**:
    - `functions` es un mapa con claves de una lista blanca, la del commit fijado: `shell`,
      `command`, `reverse-shell`, `bind-shell`, `file-read`, `file-write`, `upload`, `download`,
      `library-load`, `privilege-escalation` e `inherit`;
    - cada valor es una lista de mapas con `code`/`comment` (cadenas), `contexts` y `from`;
    - `contexts` admite `unprivileged`, `sudo`, `suid` y `capabilities`, cada uno con su variante
      opcional (`code`, `comment` y la lista de capabilities);
    - una entrada puede ser solo un `alias` de otra (20 de 478), y se convierte en una línea que
      apunta a ella;
    - lo demás se ignora, y cada binario tiene un tope de 20 000 caracteres.
  - Lo convierte en `# <binario>` y una sección `## <función>` por cada función. Cada sección lleva:
    - sus bloques de código;
    - el comentario;
    - los contextos (`sudo`, `suid`, `unprivileged`);
    - `from` como texto ("hereda de python").

    Los encabezados solo salen de la lista blanca, nunca de claves arbitrarias del YAML ni del
    texto de un comentario. Cada sección empieza con una frase propia que dice para qué sirve la
    función. Además de ayudar a la búsqueda, evita que el troceador junte los comandos de una línea
    (menos de 80 caracteres) con la función siguiente.
  - La URL se construye con `{path}` = nombre del binario.
  - Un YAML que no cumple el esquema se ignora con un aviso, sin romper el indexado.
- **`man`**:
  - Lee los `*.txt` que deja `rag-fetch-man.sh` (texto plano, ya sin troff).
  - Antes de nada, quita las secuencias ANSI y los caracteres de control que queden.
  - Las líneas pegadas al margen después de una en blanco (`NAME`, `SYNOPSIS`, `OPTIONS`…) pasan a
    ser `## <SECCIÓN>`, y las que llevan 3 espacios (las subsecciones de man), `### <subsección>`,
    con `# <herramienta>` delante. La cabecera y el pie de la página se quitan.
  - Los guiones Unicode (U+2010, U+2011, U+2212) pasan a `-`, o la búsqueda exacta no encontraría
    los flags. Un `#` o una valla de código del texto se escapan.
  - La limpieza de markdown (comentarios HTML, directivas, imágenes) no se aplica a `man` ni a
    `gtfobins`: allí `<!--` es contenido, y quitarlo después de escapar podría destapar un encabezado.
  - `OPTIONS` se trocea como cualquier sección larga, por bloques. Así cada flag tiende a quedar en
    un fragmento con su explicación.
  - El backend nunca ejecuta `man`, `groff` ni nada: solo parsea texto.

En el cargador `markdown`, el `title` del *front matter* no se parsea como YAML: se saca con un regex
de una línea (`^title:\s*(.+)$`) y se le quitan los caracteres de control.

### Páginas man

Las renderiza `scripts/rag-fetch-man.sh` en el host (Kali). La seguridad del script:
- **Lista blanca fija de `nombre:sección`** dentro del script, sin argumentos ni variables de
  entorno que la amplíen. La sección resuelve las páginas ambiguas (`ssh` 1, `openssl` 1ssl, `dig`
  1).
  - Propuesta inicial, sin duplicados (`nc` y `nc.traditional` repetirían a `ncat`): `nmap:1 ncat:1
    socat:1 hydra:1 sqlmap:1 john:1 hashcat:1 gobuster:1 ffuf:1 nikto:1 masscan:8 tcpdump:8
    tshark:1 curl:1 wget:1 ssh:1 scp:1 smbclient:1 rpcclient:1 dig:1 whois:1 openssl:1ssl`.
  - Las que no tengan página en el Kali se saltan con un aviso.
- Cada nombre se comprueba con `^[a-z0-9][a-z0-9._+-]{0,31}$` antes de usarlo, aunque venga de la
  lista. Sin `/`: man-db trata como fichero local cualquier argumento con `/`.
- **Entorno limpio y rutas absolutas, sin shell intermedia ni `eval`**:
  `env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 MANWIDTH=100 /usr/bin/man -C /dev/null -M /usr/share/man
  -P /bin/cat --no-hyphenation --no-justification -- <sección> <tool> | /usr/bin/col -bx`.
  - `-C /dev/null` evita que se lea `~/.manpath`. Sin partir palabras ni justificar, los flags y los
    términos quedan enteros para la búsqueda exacta.
  - Así no influyen `MANOPT` (que puede añadir `-H`, `-l`, `--preprocessor`…), `MANPATH`, el
    `manpath` derivado del `PATH` (`~/.local/share/man`), `MANROFFOPT`, `GROFF_*` ni
    `LD_PRELOAD`.
  - Con `--`, ningún nombre se interpreta como opción.
- `--dry-run` imprime el argv de cada herramienta sin ejecutar nada. Lo usa el test.
- Escribe en `data/rag/sources/man/<tool>.txt` con la escritura segura de arriba.
- Si una página renderizada pasa de 1 MB, el cargador la ignora.

Las páginas man son de Debian/Kali, públicas y con licencias libres. Su texto solo se queda en
`data/`, nunca en el repo, igual que HackTricks.

## Visibilidad `local` (writeups)

Hoy una fuente `private` va a la nube si se activa el interruptor «Enviar fuentes privadas a modelos
de la nube» (`send_private_to_remote`, ADR-027). Void pide que los writeups **no salgan nunca**, así
que añado un tercer nivel:

| Visibilidad | Modelo local | Nube, interruptor apagado | Nube, interruptor encendido |
| --- | --- | --- | --- |
| `public` | sí | sí | sí |
| `private` (las correcciones) | sí | no | sí |
| `local` (los writeups) | sí | **no** | **no** |

### Qué es un modelo local

Hoy cuenta como local todo modelo sin prefijo `<proveedor>/`: cualquier modelo de Ollama. Pero un
modelo `*-cloud` de Ollama se ejecuta en ollama.com a través del Ollama local, y `OLLAMA_BASE_URL` no
se valida. **Este hueco ya existe hoy para la memoria y las correcciones**.

La 4.2 lo cierra con una sola función, **`is_local_model(model)`, que falla cerrada**:
- **Modelo de Ollama**: es local si el host de `OLLAMA_BASE_URL` es privado (`_is_private_host`:
  loopback, LAN, Tailscale) y la etiqueta no acaba en `-cloud` ni `:cloud`.
- **Modelo de un proveedor**: según su `provider.local`.
- **Cualquier otro caso**: remoto.

Después, el servidor tiene la última palabra (`LLMProvider.is_remote`). Un alias creado con
`ollama create` desde un modelo de la nube no se distingue por el nombre, pero Ollama lo dice en
`/api/show` (`remote_host` / `remote_model`). Si no se puede saber, cuenta como remoto.

"Local" incluye la LAN y Tailscale, como ya acepta `_LOCAL`. La usan:
- el chat (la memoria y el RAG);
- el historial;
- `eval --private on`.

### Un orden y una sola función de permiso

- Orden `public < private < local`. Cualquier otro valor (vacío, desconocido, de una fuente que ya no
  está en `RAG_SOURCES`) cuenta como `local`.
- **El gancho de la 4.3 pasa de `allow_private: bool` a un nivel por petición**:
  - `public`: nube sin interruptor;
  - `private`: nube con interruptor;
  - `local`: modelo local.
- **Una única función `allowed(visibility, level)`** sustituye a las comparaciones binarias
  (`== "private"`). La usan:
  - la lista de fuentes que se buscan en Chroma;
  - las tablas léxicas;
  - el filtro de cada candidato;
  - el historial;
  - las correcciones;
  - `eval` y `rag-search`.
- La visibilidad de cada candidato sigue siendo la más restrictiva entre la del índice y la de la
  configuración del momento (`_visibility`).

### Visibilidad efectiva de lo ya guardado

- **Historial**: cada fragmento guardado en una respuesta vale con la visibilidad más restrictiva
  entre la guardada y la configuración **actual** de su fuente, recalculada en cada petición. Una
  respuesta que use alguno no permitido en el nivel de la petición llega como
  `PRIVATE_REPLY_OMITTED`.
  - Así una respuesta guardada cuando los writeups estaban como `private` (p. ej. por olvidar
    `_VISIBILITY`) no sale a la nube cuando pasan a `local`.
  - **Respuestas derivadas** (añadido al implementarlo): una respuesta sin fragmentos puede resumir
    otra que sí usó un writeup. Por eso cada respuesta hereda la visibilidad de las anteriores de su
    conversación. Lo `local` se hereda siempre, porque no se guarda qué vio cada modelo; lo `private`
    no lo heredan las de un modelo de la nube. Coste: en un chat que usó un writeup, un modelo de la
    nube tampoco recibe las respuestas posteriores. Las correcciones y `exclude_local` siguen la misma regla.
  - Una corrección ya borrada no se puede comprobar: cuenta como `local`.
- **Correcciones**: una corrección hecha sobre una respuesta que usó writeups podría citarlos. Su
  visibilidad es la más restrictiva entre `private` y la de los fragmentos de esa respuesta
  (`feedback.turn.rag_chunks`), recalculada igual.
- **URL**: la configuración descarta `_URL` en una fuente `local` (con un aviso). El indexado ni la
  calcula y la API solo da URL a lo `public`, como hoy. Así una ruta del Kali o un nombre de máquina
  no se convierte en un enlace.
- **Export JSONL**: lleva `answer` (que puede citar un writeup) y la ruta y el encabezado de los
  fragmentos. `GET /api/feedback/export` añade el filtro `exclude_local`, y
  `docs/feedback-export.md` avisa de que ese contenido no debe ir a un fine-tuning en la nube.
- Cualquier vía de salida futura respeta el mismo nivel: las consultas de búsqueda web de la 4.4 o
  la memoria propuesta por el modelo. Queda fuera de alcance el texto de un writeup que el usuario
  pegue a mano en el chat.

### Índice léxico de las fuentes `local`

La 4.3 dejó el índice léxico solo para fuentes públicas, porque FTS5 conserva el texto borrado en
sus segmentos hasta compactar. Propongo **un índice léxico aparte para las fuentes `local`**, para
que las preguntas con términos exactos ("el puerto 8443 de la máquina X") funcionen también en los
writeups:
- Fichero `data/rag/lexical-local.sqlite3`, con `PRAGMA secure_delete=ON`, separado del público.
- Se **reconstruye desde cero** (fichero temporal y `rename`) cuando cambia una fuente `local`, sin
  borrados incrementales. Borrar un writeup se reduce a sincronizar y ejecutar `rag-update`, sin
  restos en segmentos.
- Chroma guarda cada escritura en un registro que no purga al borrar (lo mismo que con las
  correcciones). Con cualquier cambio en una fuente `local`, o si antes no lo era, `rag-update` la
  reconstruye entera y compacta Chroma. Una fuente que ya no está en `RAG_SOURCES` se borra.
- Indexar manda el texto al modelo de embeddings: lo que no es público solo se indexa si ese modelo
  es local.
- El backend solo lo abre con nivel `local`. Con cualquier otro nivel ni se abre.
- El riesgo añadido es pequeño: el mismo texto ya está en Chroma y en `data/rag/sources/writeups/`.
  Las copias (`rag-index.tar.gz`, permisos 600) lo llevan, igual que la base de datos.
- Las correcciones siguen sin índice persistente (ADR-028 no cambia).

## Fuentes en la app

- Cada fragmento lleva su fuente. El bloque «Fuentes» muestra la etiqueta (`_LABEL`), el
  encabezado y el enlace si hay URL.
- Las fuentes sin URL (man y writeups) muestran la etiqueta sin enlace, p. ej. «writeup propio ·
  HTB Lame > Foothold» o «man · nmap > OPTIONS».
- Una fuente `local` **nunca lleva URL** (ver "Visibilidad efectiva").
- `sources-list.tsx` pinta todo como texto, sin HTML.
- El formato `[n]`, las notas antes y después del bloque y la huella de la capa base no cambian.

## Batería

P21-P25, una por fuente, escritas y comprobadas con `rag-search` **antes** de medir (como en la 4.3).

| Id | Fuente | Pregunta | `cites:` |
| --- | --- | --- | --- |
| P21 | GTFOBins | Salir de una shell restringida cuando solo se puede abrir `vim` | `gtfobins/vim?` (la shell de `vim` está en `vi`, de quien hereda) |
| P22 | WSTG | Cómo probar un IDOR según la guía WSTG (sin nombrarla gana la página de HackTricks) | `wstg/.*Insecure_Direct_Object` |
| P23 | MASTG | Comprobar en Android si una app guarda datos sensibles en `SharedPreferences` | `mastg/.*(KNOW-0036\|TEST-0287\|TEST-0001)` |
| P24 | man | Qué hace `--connect-to` de curl (nmap no está instalado en Ubuntu) | `man/curl` |
| P25 | writeups (fixture) | Cómo se escala a root en la máquina inventada | `evalfixture/txat-eval-lab` |

- `cites:` y `rag-relevance.yaml` pasan a comparar con `<fuente>/<ruta>`, no solo con la ruta. Las
  etiquetas actuales siguen valiendo, porque son `re.search` de un trozo de la ruta.
- **P25 y la privacidad**: la batería se ejecuta hoy sin fuentes privadas. Los cambios:
  - Nueva opción `eval --private on`.
    - Solo se acepta si `is_local_model` dice que **todos** los `--models` son locales. Si no, se
      niega antes de empezar.
    - Habilita **solo la fuente del fixture**, nunca los writeups reales. Así P1-P24 siguen siendo
      reproducibles y ningún informe lleva rutas ni encabezados de writeups reales.
  - P25 usa un **writeup ficticio** versionado en `evals/fixtures/writeups/txat-eval-lab.md`, de una
    máquina inventada, sin datos reales.
    - Se indexa como una fuente propia, `evalfixture` (`local`, formato `markdown`), configurada solo
      para medir. No se copia a la carpeta de writeups, así nunca aparece en el chat.
    - Sin `--private on`, o sin `evalfixture` indexada, P25 sale como "omitida", no como fallo. Con
      `--rag off --private on` se pregunta sin fragmentos, para comparar.
  - `rag-search` gana `--private on` (solo en el terminal), con la misma limitación a
    `evalfixture`, para comprobar P25 antes de medir.
  - Los writeups reales nunca entran en el repo ni en los informes. Los informes (`evals/reports/`)
    no están en git.
- Se mide la batería completa con `qwen3.5:9b` y Pentester, `--rag off` y `--rag on --private on`,
  con los umbrales de la 4.3, y se compara con la medición del 2026-12-18. Objetivos:
  - P1-P20 sin regresiones: se mantienen 15/15 y 4/5;
  - P21-P25 mejoran con RAG, y cada una cita su fuente;
  - los irrelevantes de P1-P20 no suben más de un 20 %, porque más fuentes significa más candidatos.

## Tamaño y tiempos (estimación)

| Fuente | Markdown o texto | Fragmentos (aprox.) |
| --- | --- | --- |
| HackTricks (hoy) | ~30 MB | 18 758 |
| GTFOBins | 478 binarios | 773 (medido) |
| WSTG | ~2 MB, 184 ficheros | 2 144 (medido) |
| MASTG (carpetas elegidas) | 817 ficheros | 2 955 (medido) |
| man (22 páginas) | 10 páginas en Ubuntu, 0,8 MB | 521 (medido con esas 10) |
| writeups | lo que haya | — |

Son ~6 600 fragmentos más (+35 %): unos minutos de embeddings en la 3060 y unas decenas de MB de
índice. MASTG añade un 16 %. Aun así, propongo dejar fuera `demos/` (casi todo código),
`Document/` (los capítulos teóricos antiguos, que repiten lo de `knowledge/`), `apps/`, `Crackmes/` y
`.github/`.

## Seguridad

Revisado por `seguridad-web` (2026-12-23), con sus cambios ya incorporados arriba:

1. **Rutas**: todas las fuentes resuelven dentro de `RAG_SOURCES_DIR`. Los cargadores no siguen
   enlaces y abren con `O_NOFOLLOW`. Los scripts del host generan fuera de `data/` y mueven el
   resultado al final con `mv`, rechazan enlaces y no corren como root.
2. **Man**:
   - lista blanca fija de `nombre:sección`;
   - nombres comprobados y sin `/`;
   - `env -i`, rutas absolutas y `man -M … -P /bin/cat --`, sin shell;
   - el backend nunca ejecuta nada.
3. **Visibilidad**:
   - `is_local_model` falla cerrada y cierra también el hueco actual de Ollama `-cloud` y remoto;
   - orden `public < private < local` con una sola función `allowed`, y lo desconocido o ausente
     cuenta como `local`;
   - la visibilidad efectiva se recalcula en el historial y en las correcciones;
   - `_URL` se descarta en `local`, y el export puede excluirlo.
4. **Datos como datos**: GTFOBins, WSTG, MASTG y los writeups traen payloads y texto imperativo,
   que en los writeups puede venir copiado de máquinas CTF con payloads dirigidos a un LLM. Aplican
   la misma barrera de prompt y las notas de cierre de la 4.3. Los encabezados de GTFOBins solo
   salen de su lista blanca, y el texto del man se limpia de ANSI y de caracteres de control.
5. **YAML**: `SafeLoader` en Python sin alias, 256 KB, límite de profundidad y esquema estricto. Un
   fichero que no cumple se ignora.
6. **Licencias**:
   - GTFOBins: GPL-3.0;
   - WSTG y MASTG: CC BY-SA 4.0;
   - HackTricks: CC BY-NC 4.0.

   Ningún contenido entra en el repo, y cada cita enlaza al original. El texto de las fuentes y del
   índice solo vive en `data/`.

## Criterios de aceptación

1. **Dado** las seis fuentes configuradas e indexadas en la Kali, **cuando** se abre
   `/api/health`, **entonces** responde `"rag":"on"`, y `rag-search` encuentra cada fuente con una
   pregunta suya.
2. **Dado** un writeup indexado como `local` y el interruptor de la nube **encendido**, **cuando**
   se pregunta algo de ese writeup a un modelo `groq/...` o a un modelo `*-cloud` de Ollama,
   **entonces**:
   - no se envía ningún fragmento del writeup;
   - una respuesta anterior escrita con él (aunque se guardara cuando la fuente era `private`) llega
     al modelo de la nube como `PRIVATE_REPLY_OMITTED`.

   Con un modelo local, el fragmento sí llega y «Fuentes» muestra «writeup propio» sin enlace.
3. **Dado** `rag-fetch-man.sh`, **cuando** se ejecuta, **entonces** solo escribe páginas de su lista
   blanca, ninguna entrada externa cambia lo que se invoca, y el backend indexa el texto sin
   ejecutar nada. Un fichero de una fuente que es un enlace, o que sale de `_PATH`, no se lee.
4. **Dado** la batería con `--rag on --private on` y `qwen3.5:9b`, **cuando** termina,
   **entonces**:
   - P1-P20 no empeoran frente a la medición del 2026-12-18;
   - P21-P25 mejoran frente a `--rag off`, y cada una cita su fuente (`cites:`);
   - los irrelevantes de P1-P20 suben un 20 % como mucho.
5. **Seguridad** (tests en verde):
   - `is_local_model`: modelo Ollama `x:cloud` y `x-cloud`, `OLLAMA_BASE_URL` público, prefijo
     desconocido → remoto; proveedor `_LOCAL=true` → local;
   - `allowed` con `local`, `""` y `foo` en cada punto que lo usa (Chroma, léxico, candidato,
     historial, correcciones, eval);
   - una fuente sin `_VISIBILITY` es `local`;
   - una respuesta guardada como `private` cuya fuente hoy es `local` → `PRIVATE_REPLY_OMITTED` con
     el interruptor encendido;
   - una corrección sobre una respuesta con writeups no va a la nube con el interruptor encendido;
   - `lexical-local.sqlite3` no se abre sin nivel `local`;
   - `_URL` en una fuente `local`: descartada con aviso;
   - fuente con `..`, absoluta o con enlace: rechazada;
   - GTFOBins con nombre inválido, alias YAML, más de 256 KB o esquema raro: ignorado;
   - `rag-fetch-man.sh --dry-run`: solo la lista blanca, con `--`, `-M` y `env -i`;
   - `rag-sync-writeups.sh` con `host:ruta`, `-x`, `/`, `$HOME` o una carpeta del repo: rechazado;
   - `eval --private on` con un modelo de la nube o `-cloud`: rechazado.

## Reparto en PRs

Una PR por fuente y una de batería, con un fix previo. Cada una lleva su documentación, su línea del
CHANGELOG y su parte de `docs/deploy.md`:

1. **Spec y ADR-029** (esta).
2. **Fix: `is_local_model` falla cerrada**. Cierra el hueco actual de Ollama `-cloud` y remoto para
   la memoria y las correcciones, antes de añadir nada. Revisión de `seguridad-web`.
3. **GTFOBins**:
   - `_FORMAT` y el cargador `gtfobins` (YAML sin alias, esquema estricto);
   - `_LABEL`, en el backend y en «Fuentes»;
   - `scripts/rag-fetch.sh`, con `rag-fetch-hacktricks.sh` como envoltorio y la escritura segura;
   - el `title` del *front matter* en el cargador markdown.
4. **WSTG**: entrada en `rag-fetch.sh`, configuración de ejemplo y URL.
5. **MASTG**: entrada con las carpetas elegidas.
6. **man**: cargador `man` y `scripts/rag-fetch-man.sh` (`--dry-run`) con sus tests. Revisión de
   `seguridad-web`.
7. **writeups**:
   - visibilidad `local`, con el orden y `allowed`;
   - `_VISIBILITY` por defecto `local`;
   - visibilidad efectiva en el historial y las correcciones;
   - `_URL` descartada en `local`;
   - `exclude_local` en el export;
   - `lexical-local.sqlite3`;
   - `scripts/rag-sync-writeups.sh`.

   Revisión de `seguridad-web`.
8. **Batería**:
   - P21-P25 y la fuente `evalfixture`;
   - `cites:` y la relevancia por `<fuente>/<ruta>`;
   - `eval --private on` y `rag-search --private on`;
   - la medición y el cierre de la 4.2 (roadmap, architecture, ADR-029 a "aceptado", spec a
     "implementada", CLAUDE.md).

## ADRs relacionados

- ADR-027: RAG local (fuentes, visibilidad, interruptor).
- ADR-028: búsqueda híbrida (índice léxico solo público, que esta spec amplía).
- ADR-029: más fuentes, cargadores por formato y visibilidad `local` (nuevo).
- ADR-025: memoria y su interruptor de la nube, el mismo patrón.

## Cómo probarlo a mano

1. En la Kali:
   - `scripts/rag-fetch.sh gtfobins` (y `wstg`, `mastg`);
   - `scripts/rag-fetch-man.sh`;
   - `scripts/rag-sync-writeups.sh ~/writeups`;
   - con el backend parado, `rag-update`.
2. `rag-search "escapar de una shell restringida con vim"`: sale GTFOBins `vim > shell`.
3. En la app, con `qwen3.5:9b`, preguntar el `-Pn` de nmap. «Fuentes» muestra «man · nmap >
   OPTIONS», sin enlace.
4. Con un modelo `groq/...` y el interruptor de la nube encendido, preguntar algo de un writeup.
   «Fuentes» no muestra ningún writeup.

## Revisión

`seguridad-web`, 2026-12-23, en solo lectura contra el código. Hallazgos e incorporación:
- **Altos**, todos incorporados:
  - qué cuenta como modelo local (`is_local_model`);
  - visibilidad guardada en el historial;
  - comparaciones binarias (orden y `allowed`).
- **Medios**, todos incorporados:
  - correcciones que "blanquean" writeups;
  - `_VISIBILITY` por defecto;
  - entorno de `man`;
  - TOCTOU en los scripts;
  - argumento de `rsync`;
  - YAML con alias.
- **Bajos**, incorporados:
  - `lexical-local.sqlite3` reconstruido desde cero;
  - `_URL`/`_LABEL`;
  - la fuente `evalfixture`;
  - el export con `exclude_local`;
  - la nota de inyección;
  - duplicados en la lista de man.
