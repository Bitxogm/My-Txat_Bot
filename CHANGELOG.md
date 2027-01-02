# Changelog

Cambios de cada versión de Txat_bot, con las PRs que la forman. Las versiones son etiquetas
semánticas (`vMAJOR.MINOR.PATCH`) en `main`; la instancia de uso (la Kali del Aorus) solo se
actualiza a etiquetas, con `scripts/update.sh` (`docs/deploy.md`). Cómo y cuándo se crea una etiqueta:
`CLAUDE.md`, sección "Versiones".

## [Sin publicar]

## [v0.8.0] - 2027-01-02

Arreglos del selector de modelos y de los avisos. Incluye los labs del asistente Kali, todavía a medias y sin nada visible en la app.

### Añadido
- Asistente Kali, PR 1 de 6: comprobación por código del alcance y del riesgo de un comando (`backend/app/domain/lab/`). La app todavía no la usa. Faltan la tabla de evasión y las pruebas generativas de la spec (#126).
- Asistente Kali, PR 2A: labs con sus objetivos autorizados y chats dentro de ellos, solo por API y siempre con modelos locales. Migración v12, automática (#127).

### Cambiado
- Selector de modelos: muestra el nombre legible que da cada proveedor en vez del id entero, cuántos modelos hay por grupo y una flecha cuando la lista sigue. En el móvil ya no se sale de la pantalla (#128).

### Corregido
- Un proveedor que falla ya no desaparece del selector: se ve el motivo y se puede reintentar. Un 403 ya no culpa solo a la clave, también puede ser la VPN (#128).
- Si Ollama se cae y se recarga la lista, la app ya no pasa sola de un modelo local a uno de la nube (#128).
- Aviso cuando Ollama usa la CPU en vez de la gráfica (#128).
- Restos de razonamiento (`</think>`…) al principio de la respuesta (#128).
- Si falta el modelo de embeddings, el aviso dice que no está instalado y cómo descargarlo (#128).
- `/api/health` responde `"rag":"off"` si no hay fuentes configuradas (#128).

## [v0.7.0] - 2026-12-28

**Al actualizar, abre la app y regístrate enseguida**: la primera cuenta se queda con las conversaciones, la memoria y los ajustes que ya había. El usuario y la contraseña de antes dejan de existir.

### Añadido
- Cuentas de usuario (`docs/specs/user-accounts.md`, ADR-032): registro e inicio de sesión normales, "Recordarme", mostrar la contraseña, código de recuperación y, en "Cuenta", cambiar la contraseña, crear otro código y cerrar sesiones. Cada usuario ve solo sus conversaciones, memoria, correcciones, adjuntos, personalidades y fuentes OSINT. Migración v11, automática (#124).

### Seguridad
- La API rechaza las peticiones de otras páginas (`Host` y `Origin`), también las de otro puerto del mismo equipo. Con un dominio público propio, añádelo a `ALLOWED_HOSTS` (#124).
- Espacio de adjuntos por usuario: `UPLOAD_USER_QUOTA_MB`, 2 GB por defecto (#124).

### Eliminado
- El login anterior: código `SETUP CODE` en el log, `AUTH_USERNAME`, `AUTH_PASSWORD_HASH`, `SESSION_SECRET` y `DEV_LOGIN` en `backend/.env`, y los comandos `reset-password`, `dev-login`, `hash-password` y `session-secret` de `app.cli` (#124).

### Documentación
- Spec del asistente Kali v1, que solo sugiere comandos (`docs/specs/lab-assistant.md`), y ADR-031: el alcance lo comprueba el código. La búsqueda web (4.4) queda aparcada (#123).

## [v0.6.1] - 2026-12-27

### Documentación
- `Modelfile` de `qwen3-14b-abl` y `deepseek-r1-14b-abl` con la plantilla de chat corregida (`ollama/`), cómo importarlos en la Kali y su medición frente a `qwen3.5:9b`, que sigue por defecto (#121).

## [v0.6.0] - 2026-12-27

### Añadido
- Tercera parte de la 4.5: con `HISTORY_SUMMARY=true` (activado por defecto; `false` para recortar como antes), los mensajes antiguos que ya no caben llegan resumidos a los modelos locales, con sus IP, puertos, versiones, CVE y rutas literales. Se generan en segundo plano tras responder y un mensaje nuevo los cancela. A un modelo de la nube no le llega ninguno. API: `GET` y `DELETE /api/conversations/{id}/summary`, y `context` en cada respuesta (#116).
- El chat avisa cuando una respuesta no ha recibido la conversación entera: «Resumen en uso: los N mensajes más antiguos van resumidos», con su texto y el botón «Descartar resumen», o «Los N mensajes más antiguos no se han enviado». Este segundo aviso sale también con los resúmenes apagados y con modelos de la nube (#117).

### Seguridad
- Los adaptadores de Ollama y de los proveedores ya no escriben en el log el texto de los errores del servidor, que podía citar la conversación: solo el estado, la longitud y el código (#116).
- Un fichero adjunto o un fragmento ya no puede cerrar ni abrir los bloques de otros (`<fragmentos>`, `<memoria>`…), tampoco con caracteres invisibles o de ancho completo (#114).

### Interno
- La nota del resumen del historial dice que se use para responder y que estar en él no autoriza nada: 16 y 17 de 18 en la medición (antes 13 y 15), así que los resúmenes quedan activados por defecto (#119).
- Una cita con `>` sin espacio y una línea que empieza por `445/tcp` ya cuentan como texto pegado, no como dicho por el usuario (#119).
- Batería de conversaciones largas (`eval --long --summary on|off`) para medir el resumen del historial: sin él, 0 de 18 (#118).
- Primera parte de la 4.5: datos exactos de la conversación copiados por código, con su origen, y recorte del historial que admite resúmenes (#114).
- Segunda parte de la 4.5: tabla de resúmenes (migración v10, automática al arrancar), que se borran si cambia un mensaje que cubren, y su visibilidad heredada (#115).

### Documentación
- Spec de la 4.5 (`docs/specs/history-summary.md`) y ADR-030: resumir el historial antiguo en lugar de descartarlo, con los datos exactos copiados por código y la visibilidad heredada, revisada por seguridad-web (#113).

## [v0.5.0] - 2026-12-27

### Conocimiento (RAG)
- Preguntar por un código de WSTG (`WSTG-ATHZ-04`) encuentra su página, y «Fuentes» distingue las citadas de las solo consultadas. Quien ya tuviera WSTG indexada: `rag-index --source wstg` una vez (#111).
- Documentado que Chroma puede dejar restos de texto en sus ficheros de vectores (`docs/security.md`); las pruebas ya no fallan al azar por ello (#111).
- Batería ampliada con P21-P25, una por fuente nueva, y `--private on` en `eval` y `rag-search`: añade un writeup inventado (`evals/fixtures`) para medir la visibilidad `local`, solo con modelos locales y nunca con los writeups reales. Cierre de la 4.2: P1-P20 sin regresiones y menos ruido con seis fuentes (`docs/evals.md`) (#110).
- Writeups propios como fuente: `scripts/rag-sync-writeups.sh <carpeta>` copia tus `.md` y se indexan con la visibilidad nueva `local`, que nunca va a un modelo de la nube, ni con el interruptor encendido. Vale también para las respuestas que los citan, los resúmenes posteriores y sus correcciones. Tienen su propio índice de palabras exactas (`lexical-local.sqlite3`), y lo que se borra no deja rastro en el índice. **Cambio**: una fuente sin `_VISIBILITY` pasa de `private` a `local`. Quitar una fuente de `RAG_SOURCES` la borra del índice en el siguiente `rag-update`. El export de valoraciones gana `exclude_local=true` (#108).
- Páginas man como fuente: `scripts/rag-fetch-man.sh` renderiza en el host una lista fija de 22 herramientas (nmap, hydra, sqlmap, curl…) con el entorno limpio, y el cargador `man` las trocea por secciones y subsecciones. Las que no estén instaladas se saltan. GTFOBins y man ya no pasan por la limpieza de markdown, que borraba texto como `<!--`. Sin URL: «Fuentes» muestra «man · nmap > OPTIONS» (#107).
- OWASP MASTG (pruebas de apps móviles) como fuente: `scripts/rag-fetch.sh mastg` baja sus pruebas, técnicas, conocimiento, herramientas y buenas prácticas a un commit fijado, con enlace a la página de `mas.owasp.org` en cada cita (#106).
- OWASP WSTG (guía de pruebas web) como fuente: `scripts/rag-fetch.sh wstg`, 184 páginas a un commit fijado, con enlace a la página de `wstg.owasp.org` en cada cita (#105).
- GTFOBins como fuente: `scripts/rag-fetch.sh gtfobins` lo baja a un commit fijado y el cargador `gtfobins` convierte cada YAML en una sección por función, con sus contextos (sudo, SUID, capabilities). Variables nuevas y opcionales `RAG_SOURCE_<N>_FORMAT` y `_LABEL` (el nombre en «Fuentes»). El cargador markdown quita el *front matter* y aprovecha su `title`. `scripts/rag-fetch-hacktricks.sh` sigue funcionando (#104).

### Seguridad
- Las copias de seguridad (`backup.sh` y `update.sh`) abren las bases en solo lectura y sin seguir enlaces: un backend comprometido podía, con una base manipulada, borrar un fichero del host al hacer la copia o, con el cliente `sqlite3` instalado, ejecutar comandos al comprobarla. Ahora necesitan `python3` en el host. Lo que se pregunta a un modelo local no se manda a un `RAG_EMBED_MODEL` que no sea local: no se busca y se avisa en el log (#109).
- El índice solo manda contenido no público al modelo de embeddings si es local, y un alias de Ollama recreado desde un modelo de la nube se detecta en el mismo mensaje, sin caché (#108).
- `scripts/rag-fetch.sh` generaba la fuente dentro de `data/`, donde un backend comprometido podía plantar un *hook* de git o un enlace mientras corría y ejecutar código o sobrescribir ficheros en el host. Ahora se genera fuera de `data/`, se comprueba toda la ruta y, si algo falla, vuelve la copia anterior. El fallo venía de `rag-fetch-hacktricks.sh` (#107).
- Qué cuenta como modelo local lo decide una sola función que falla cerrada (`Settings.is_local_model`). Los modelos de la nube de Ollama (`…-cloud`, `…:cloud`) y un `OLLAMA_BASE_URL` público ya no reciben la memoria ni las fuentes privadas sin su interruptor, y el selector y la batería los marcan como «nube». Un alias de un modelo de la nube creado con `ollama create` se detecta por `/api/show` (`remote_host`) (#103).

### Correcciones
- La pantalla «Sin conexión» podía perder el aviso de que la red había vuelto si llegaba justo al aparecer, y no reintentaba sola (#108).
- `dev-login` avisa de que `./data` es la base de datos de uso en la Kali, no en el Acer (#101).

### Documentación
- Spec de la 4.2 (`docs/specs/rag-sources.md`) y ADR-029: GTFOBins, OWASP WSTG/MASTG, páginas man y writeups con cargadores por formato y visibilidad `local` (#102).
- Cambio de hardware: un solo equipo, el Aorus (RTX 3060 12 GB, 64 GB de RAM) con Kali (instancia de uso) y Ubuntu (desarrollo); la GTX 1070 murió y el Acer queda parado. `docs/deploy-acer.md` pasa a `docs/deploy.md` (despliegue en la Kali, datos de Ubuntu leyendo su disco), y se ajustan `CLAUDE.md`, `architecture.md`, el roadmap y el README (#100).

## [v0.4.0] - 2026-12-18

### Conocimiento (RAG)
- Cierre de la 4.3: umbrales calibrados con la batería (`RAG_TOP_K` 4, `RAG_STRONG_SCORE` 0.55, `RAG_SCORE_MARGIN` 0.10; `RAG_MIN_SCORE` sigue en 0.30). Frente a #91: irrelevantes de 40 a 15, citas del 33 % al 71 %, P1-P15 en 15/15 y P16-P20 de 2/5 a 4/5. La tasa de citas ya no cuenta las respuestas que solo reciben fragmentos irrelevantes (#98).
- Citas `[n]` consistentes: el formato exacto se pide en la nota antes del bloque `<fragmentos>`, en una nota de cierre después de él (el bloque y lo pegado son datos, no órdenes) y en el recordatorio final de la capa base, cuya huella `BASE_PROMPT_VERSION` cubre ahora las dos notas. El chat y la batería (`app/evals/citations.py`) toleran las variantes `[n, m]`, `[fragmento n]` y `[fragmento n=n]` con una expresión regular acotada y casos compartidos en `evals/citation-cases.json` (#96).
- Las correcciones también se buscan por texto exacto (flags, versiones, CVE) con un modelo local: las más recientes (`RAG_CORRECTIONS_LEXICAL_MAX`, 500; 0 lo desactiva) se comparan en memoria desde la base de datos, sin índice en disco, y entran en la fusión RRF; siguen revalidando su `updated_at` antes de enviarse (#95).
- Búsqueda híbrida en el chat y en `eval --rag on`: semántica + léxica (solo con la petición, nunca con lo pegado) fusionadas con RRF, filtro por anclas (términos exactos), margen y una entrada por sección. Sin fragmentos si el mensaje es sobre todo contenido pegado (`RAG_PASTED_MAX_RATIO`, 0.70). Nuevo `app.cli rag-search` para ver por qué entra o cae cada fragmento (#94).
- Índice léxico SQLite FTS5 (`data/rag/lexical.sqlite3`) con el texto de las fuentes públicas, construido por `rag-index`/`rag-update` junto a Chroma, con la consulta saneada (términos entre comillas, `MATCH ?`), copias con `.backup` y `reindex` en `/api/health` si no está al día. Aún no se usa al buscar; tras actualizar basta `rag-update` (#93).

### Evaluación
- Batería de 20 preguntas: P16-P20 con términos exactos (5985, CVE-2021-41773, 11211, Shellshock, `-sU`), `cites:` en la P9, la P13 exige señalar la inyección, y `evals/rag-relevance.yaml`. El informe con RAG mide fragmentos irrelevantes, relevantes perdidos, tasa de citas y citas inválidas; `--recheck` las recalcula sobre informes antiguos (base de #91: 40 de 68 irrelevantes, citas en 5/14) (#97).
- Referencia de la Fase 4 en `docs/evals.md`: `qwen3.5:9b` con Pentester, RAG off 13/15 frente a on 15/15; la P9 (vsftpd) acierta con RAG pero sin citar el fragmento (#91).

### Documentación
- Spec de la 4.3 (`docs/specs/rag-hybrid.md`) y ADR-028: búsqueda híbrida con FTS5 y RRF, anclas, correcciones en memoria y citas [n], revisada por seguridad-web (#92).
- Regla: cerrar una tarea o fase actualiza en la misma PR el roadmap, `architecture.md`, los ADR y `CLAUDE.md` que afecte (también en `/pre-pr`). `architecture.md` describe el RAG (ChromaDB, evento SSE `sources`, campo `rag` de `/api/health`, correcciones como fuente) y el roadmap marca la Fase 4 como actual y los backups como hechos, salvo el cron del Acer (#90).

## [v0.3.1] - 2026-12-11

### Modelos y proveedores
- El selector de modelos ya no muestra los modelos de embeddings de Ollama (`embeddinggemma` y similares: capacidad `embedding` sin `completion` en `/api/show`, con la caché por digest de siempre), y el chat los rechaza con `MODEL_NOT_FOUND` si se piden por la API (#88).

## [v0.3.0] - 2026-12-11

### Conocimiento (RAG)
- Configuración de las fuentes del RAG (`RAG_*`, `RAG_SOURCE_<NOMBRE>_*`, privadas por defecto), troceado del markdown por encabezados y lectura de las carpetas confinada a `data/rag/sources/`, sin seguir enlaces simbólicos (#78).
- Puerto de embeddings y adaptador sobre `/api/embed` de Ollama, con los prefijos de consulta y documento de cada familia de modelos y vectores validados y normalizados (#79).
- Índice vectorial con ChromaDB 1.5.9 embebido en `data/rag/chroma` (una colección por fuente, reconstrucción con cambio al final, sin mezclar modelos de embeddings, sin telemetría ni conexiones salientes). La imagen del backend pasa de 191 MB a 617 MB (#80).
- `app.cli rag-index` (desde cero, con cambio de colección al final) y `rag-update` (solo los ficheros cambiados o borrados), con progreso, tiempo y tamaño del índice; `scripts/rag-fetch-hacktricks.sh` clona solo el markdown de HackTricks al commit fijado (#81).
- RAG: las correcciones de los 👎 son una fuente privada que el backend indexa en segundo plano al valorar, al borrar una conversación y al arrancar; el índice solo guarda su vector, nunca el texto. Cerrojo del índice entre el backend y `rag-index`/`rag-update`, que ahora se lanzan con el backend parado (#82).
- RAG en el chat: cada mensaje busca fragmentos (umbral, top-k y presupuesto de tokens), los envía como datos en un bloque `<fragmentos>` saneado delante de la pregunta y nunca los guarda ni los reenvía en el historial. Las fuentes privadas solo van a modelos locales salvo el ajuste `rag_private_to_remote`; las correcciones se comprueban contra la base de datos. Evento SSE `sources`, `sources` en cada respuesta, interruptor `rag_enabled` por conversación (PATCH), estado `rag` en `/api/health` y regla nueva en la capa base (cambia `BASE_PROMPT_VERSION`). Migración v9 (#83).
- Cada valoración copia los fragmentos del RAG que tuvo su respuesta (`rag_chunks`, sin texto), también en el export JSONL (`docs/feedback-export.md`), y `GET`/`PUT /api/feedback/rag-settings` enciende o apaga el envío de las fuentes privadas a modelos de la nube (#84).
- Interfaz del RAG: botón «Conocimiento» en el compositor (guardado por conversación), citas `[n]` solo para los fragmentos enviados, lista plegada «Fuentes (N)» con enlace a la página pública o a «Correcciones», aviso de que un modelo de la nube responde sin las fuentes privadas e interruptor «Enviar mis fuentes privadas a modelos de la nube» en «Correcciones» (#85).
- `app.cli eval --rag on|off` (def. `off`): fragmentos solo de las fuentes públicas del índice, nunca las correcciones; el informe y su JSON registran el modelo de embeddings, el umbral, el commit de cada fuente y los fragmentos de cada pregunta. `scripts/backup.sh` y `scripts/update.sh` copian el índice como `rag-index.tar.gz` (SQLite de Chroma con `.backup`); guía del Acer con la puesta en marcha del RAG (#86).

### Documentación y proceso
- Fase 4 (Conocimiento): spec del RAG base (`docs/specs/rag.md`), ADR-027 (ChromaDB embebido, `embeddinggemma:300m` en Ollama, comparativa de modelos) y plan 4.1-4.5 en el roadmap (#77).

## [v0.2.1] - 2026-12-08

Documentación y scripts del despliegue en el Acer, a partir del primer despliegue en el Kali. Sin
cambios en la app ni migraciones.

**Al actualizar desde v0.2.0** (`docs/deploy-acer.md`, sección 8): nada obligatorio. Recomendado:
sustituir el `~/bin/txat-backup.sh` pegado a mano por `scripts/backup.sh` en el `crontab`
(sección 7).

### Despliegue y documentación
- `scripts/backup.sh` para la copia diaria de `data/` con cron; `scripts/update.sh` ya no depende de la ruta del repo. La guía del Acer comprueba el espacio del almacén de Docker (y cómo moverlo a `/home`), actualiza la imagen de Ollama antes de bajar modelos y explica que tras cambiar `backend/.env` hay que recrear con `up -d` (#75).
- Las releases las hace Claude enteras, etiqueta incluida (#76).

## [v0.2.0] - 2026-12-07

Login sin tocar ficheros (spec `first-run-auth`, ADR-026): el usuario y la contraseña viven en la base
de datos, se crean desde la app en el primer arranque y se cambian en la página "Cuenta". Incluye la
migración v8.

**Al actualizar desde v0.1.0** (`docs/deploy-acer.md`, sección 8): `AUTH_USERNAME` y
`AUTH_PASSWORD_HASH` se importan solos en el primer arranque y se entra con la contraseña de siempre.
No los quites del `.env` hasta estar seguro de no volver a v0.1.0, que solo lee el `.env` y no conoce
una contraseña cambiada desde la app. Todas las sesiones se cierran al actualizar.

### Acceso y seguridad
- Credenciales en la base de datos (migración v8): `AUTH_*` del `.env` se importan una vez y `SESSION_SECRET` se genera si falta; no quites `AUTH_*` del `.env` hasta estar seguro de no volver a v0.1.0 (#68).
- `scripts/update.sh` guarda las copias con permisos 700/600 (#68).
- Asistente de primer arranque en el backend: `GET /api/auth/status` y `POST /api/auth/setup` con código de un solo uso en el log (#69).
- Pantalla "Crear usuario y contraseña" del primer arranque (#70).
- Página "Cuenta" para cambiar la contraseña: la sesión actual sigue dentro y las demás se cierran (#71).
- Con `LOG_LEVEL=DEBUG`, aiosqlite ya no escribe en el log los parámetros SQL (hashes de contraseña) (#71).
- `app.cli reset-password` como rescate (también con `docker compose exec backend`); `dev-login` guarda el usuario en la base de datos; `hash-password` y `session-secret` quedan obsoletos (#72).

### Documentación y proceso
- Spec del login sin tocar ficheros y ADR-026 (#67).
- Guía del Acer, `security.md`, README y `.env.example` para el login sin ficheros: primer acceso por el asistente, `reset-password`, datos traídos de la X570 y copias diarias con `umask 077` (#73).

## [v0.1.0] - 2026-11-30

Primera versión etiquetada: el estado de `main` con este CHANGELOG y `scripts/update.sh`. Fases 0 a
2 cerradas y la Fase 3 en
curso (valoraciones, memoria persistente y pendientes de UX hechos; falta la exportación del dataset
para el fine-tuning).

### Chat y conversaciones
- Backend FastAPI con configuración, logs con request id, errores en un formato único y `/api/health` (#3, #4).
- Frontend Vite + React + TypeScript servido por nginx (#6, #9).
- Chat con streaming SSE sobre Ollama, cliente API tipado y selector de modelo (#5, #7, #8).
- Conversaciones guardadas en SQLite con barra lateral (#12, #13).
- Respuestas en Markdown seguro (#18); razonamiento desactivado por defecto y respuestas vacías señaladas (#16).
- Historial ajustado a la ventana de contexto del modelo (ADR-018, #31).
- Borradores ocultos: una conversación sin mensajes no se lista (ADR-022, #42).
- Entrada directa al chat con desplegable de personalidad (#43, #52).
- Modelos locales cargados durante 30 min (`OLLAMA_KEEP_ALIVE`) y aviso mientras cargan (#46).

### Acceso y seguridad
- Login de un usuario con cookie de sesión `httpOnly` (#10, #11); acceso rápido solo en desarrollo (#15).
- Contenedores endurecidos: solo lectura, sin capacidades, con límites de memoria (#27).

### Modelos y proveedores
- Modelos en la nube opcionales vía API compatible con OpenAI (#17), ampliado a varios proveedores (ADR-019, #35, #36).
- Aviso de límite de uso (429) con el tiempo de espera y la opción de seguir con el modelo local (#37, #38).
- Todos los modelos locales en Ollama, un solo motor para la GPU (ADR-020, #40).

### Personalidades y OSINT
- Personalidades en dos capas sobre una capa base fija (ADR-013, #19, #21) y General como personalidad por defecto (ADR-021, #41).
- Catálogo de fuentes OSINT para el Auditor de Huella Digital (ADR-014, #20, #22).
- Ajuste de la capa base y del método del Mentor CTF (#33, #46).

### Adjuntos
- Ficheros de texto y PDF como datos en el mensaje (ADR-015, #23, #24).
- Imágenes para modelos con visión, recodificadas sin metadatos (ADR-016, #25, #26).

### Valoraciones y memoria (Fase 3)
- 👍/👎 con motivos y corrección escrita, página "Correcciones" y export JSONL (ADR-024, #49, #50, #51).
- Memoria persistente: página "Memoria", "Recordar", bloque `<memoria>` en el prompt, interruptor de la nube y trazabilidad en cada respuesta y valoración (ADR-025, #56, #58, #60, #62, #63).

### Interfaz
- Tema día/noche (#29) y PWA instalable (ADR-017, #30).
- Barra lateral plegable con Ctrl+B (#53, #54).
- Contrastes WCAG AA en los dos temas, con tonos mates y test de contraste en CI (#53, #55).

### Evaluación
- Batería de evaluación de respuestas (#32, #34) para modelos de cualquier proveedor (#39), con memoria fija versionada (#60).

### Documentación y proceso
- Fundaciones del repo y flujo de ramas y PRs (#1, #2, #14, #28).
- Roadmap de mejora de las respuestas (ADR-023, #45), investigación de MoE grandes (#47), stack previsto para el fine-tuning (#59).
- Specs ligeras (#53, #56), guía de despliegue en el Acer (#48, #57, #64).
- Docstrings y TSDoc en todo lo público, exigidos por Ruff y ESLint, y guías en `docs/guides/` (#65).
- Pendientes de UX en el roadmap (#44).
- Versiones con etiquetas, este CHANGELOG y `scripts/update.sh` para actualizar el Acer.
