# Arquitectura

## Vista general

```
Navegador (PWA)
   │  HTTP/SSE, LAN de casa (Tailscale opcional)
   ▼
frontend (Vite build servido por nginx)
   │  /api/*
   ▼
backend (FastAPI) ──── SQLite (data/txatbot.db) + uploads (data/uploads/)
   │    │           └── ChromaDB embebido (data/rag/chroma, RAG, ADR-027)
   │    │  HTTPS (opcional, sale de la red)
   │    └──────────▶ proveedores compatibles con OpenAI (Groq en la nube, LM Studio local…)
   │  HTTP, 127.0.0.1 / host.docker.internal (misma máquina)
   ▼
Ollama (puerto 11434, GPU: todos los modelos locales, ADR-020)
```

- **frontend**: SPA React. Todo acceso a la API pasa por un único cliente (`src/lib/api`).
- **backend**: FastAPI asíncrono. Orquesta conversaciones, personalidades, ficheros y llamadas al modelo.
- **Ollama**: servicio aparte en la misma máquina (instalado en el host, o en el Compose con el perfil `ollama`). Escucha solo en `127.0.0.1`; el backend en Docker llega por `host.docker.internal` (Docker Desktop lo reenvía al loopback del host) o por `ollama:11434`.
- **Un solo motor local (ADR-020)**: todos los modelos locales en Ollama, que comparte la GPU entre ellos cargando y descargando al cambiar de modelo. LM Studio u otro servidor local solo si tiene su propia GPU o máquina.
- **Despliegue**: una sola máquina, la Kali del Aorus (RTX 3060 12 GB, 64 GB de RAM), con todo dentro en Docker (`docs/deploy.md`); Ubuntu, en el mismo equipo, es el entorno de desarrollo. Acceso por la LAN de casa (frontend en `BIND_ADDR`); backend, Ollama y LM Studio solo en `127.0.0.1`. Tailscale es opcional (acceso desde fuera de casa o HTTPS para la PWA).
- **Proveedores compatibles con OpenAI (opcionales, ADR-019)**: los de `PROVIDERS`, cada uno con su `PROVIDER_<NOMBRE>_*`. Remotos (Groq) o locales (`_LOCAL=true`: LM Studio, llama.cpp).
- **Datos**: SQLite en `data/`, montado como volumen. Uploads en `data/uploads/`. Índice del RAG (ChromaDB embebido) y fuentes en `data/rag/`; los embeddings se calculan en Ollama (`embeddinggemma:300m`).

## Backend

Arquitectura hexagonal ligera:

```
backend/app/
  main.py            app FastAPI, middlewares, handlers, wiring (lifespan)
  cli.py             batería de evaluación (eval) y RAG (rag-index, rag-update, rag-search)
  core/              config (pydantic-settings), logging, errores, request id
  api/routes/        health, auth, chat, models, conversations, attachments,
                     personalities, osint_sources
  domain/            entidades y reglas sin framework: prompts, personalidades, OSINT, adjuntos, labs y alcance de un comando (`lab/`, ADR-031; el alcance, aún sin conectar)
  ports/             interfaces (LLMProvider, repositorios, FileStorage)
  adapters/          ollama, openai_compat, routing.py, sqlite (repositorios y migraciones),
                     files (almacenamiento local, proceso aislado, PDF, imágenes)
```

- El modelo no está acoplado: `LLMProvider` define el contrato; `OllamaProvider` (local) y `OpenAICompatibleProvider` (uno por proveedor de `PROVIDERS`) lo implementan, y `RoutingLLMProvider` los junta en una sola lista de modelos (los de cada proveedor con el prefijo `<nombre>/`). La configuración se lee en `core/config.py` (`Settings.provider_list`) y la fábrica está en `adapters/llm_factory.py`.
- Acceso a datos con repository pattern.

## Autenticación

Cuentas con registro abierto y sesiones en la base de datos. Rutas y reglas en [la spec](specs/user-accounts.md).

- `core/auth.py` (`AuthService`): registro, inicio de sesión, recuperación, límites y sesiones, sobre los puertos `UserRepository` y `SessionRepository`.
- `api/dependencies.py`: `CurrentSession` saca el usuario de la cookie, y de ahí salen los repositorios que reciben las rutas (`repositorio.for_user(id)`).
- Un repositorio con datos personales se construye con un `Scope`: un usuario o `ALL_USERS`. Los de `app.state` son `ALL_USERS` y solo los usan las tareas de fondo. **Una ruta nueva nunca lee `app.state.<repositorio>`**: pide su dependencia. `tests/test_user_isolation.py` falla si aparece una ruta sin probar.
- Las filas sin `user_id` son las de antes de las cuentas: no las ve nadie hasta que se crea la primera.
- Detalles de seguridad en [security.md](security.md).

## Personalidades (ADR-013)

Requieren sesión. `system prompt = capa base (domain/prompts.py) + personalidad`.

- `GET /api/personalities` → `{ personalities: [...] }`: las 9 incorporadas (`builtin: true`, ids `builtin-*`) primero, luego las copias.
- `GET/PATCH/DELETE /api/personalities/{id}`: editar o borrar una incorporada → 403 `PERSONALITY_BUILTIN`. `PATCH` es parcial; enviar `null` limpia un parámetro.
- `POST /api/personalities` y `POST /api/personalities/{id}/duplicate` → 201 (siempre `builtin: false`).
- Campos: `name` (1-60), `icon` (nombre de icono lucide), `description` (≤200), `system_prompt` (1-8000), `temperature` (0-2), `top_p` (0-1], `num_ctx` (512-16384: más contexto desborda la GPU de 12 GB con un 14B), `default_model`; los parámetros son opcionales (null = valor del modelo).

## Catálogo OSINT (ADR-014)

Requiere sesión.

- `GET /api/osint-sources?category=` → `{ sources: [...] }`: incorporadas (`builtin: true`, ids `osint-*`) primero.
- `POST /api/osint-sources` → 201 (siempre `builtin: false`; máximo 100 propias → 409 `OSINT_SOURCE_LIMIT`).
- `PUT /api/osint-sources/{id}`: sustitución completa (`is_active` obligatorio) en las propias; en una incorporada solo puede cambiar `is_active` (cualquier otro campo distinto → 403 `OSINT_SOURCE_BUILTIN`).
- `POST /api/osint-sources/{id}/toggle`: activa o desactiva (también incorporadas).
- `DELETE /api/osint-sources/{id}`: solo las propias (incorporada → 403).
- Campos: `name` (1-60, una línea), `url` (`http(s)`, ASCII, dominio DNS público, ≤300, sin credenciales), `category`, `description` (≤200, una línea), `requires_api_key`, `requires_payment`, `is_active`.
- Las fuentes activas se inyectan en el prompt del Auditor de Huella Digital en cada turno.

## Conversaciones

Requieren sesión. Persisten en SQLite (`data/txatbot.db`) vía `ConversationRepository` (`adapters/sqlite`, aiosqlite). Esquema versionado con `PRAGMA user_version` en `adapters/sqlite/database.py`: las migraciones solo se añaden al final de `MIGRATIONS`.

- `GET /api/conversations` → `{ conversations: [{ id, title, model, created_at, updated_at, lab }] }`, por actividad reciente.
- `POST /api/conversations` `{ model?, personality_id?, lab_id? }` → 201 con la conversación (título provisional "Nueva conversación"). Sin `personality_id`, General (ADR-021). Modelo: el enviado, si no el `default_model` de la personalidad, si no `DEFAULT_MODEL`. Las conversaciones devuelven `personality: { id, name, icon } | null` (snapshot, solo lectura).
- `GET /api/conversations/{id}` → conversación + `messages: [{ id, role, content, status, created_at }]`.
- `PATCH /api/conversations/{id}` `{ title?, personality_id? }`: `personality_id` solo mientras sea borrador (sin mensajes del usuario); después, 409 `PERSONALITY_LOCKED` (ADR-022) · `DELETE /api/conversations/{id}` → 204.
- Borradores (ADR-022): las conversaciones sin mensajes del usuario no salen en `GET /api/conversations`; las que no tienen ningún mensaje y pasan de 24 h se borran al arrancar, con sus ficheros.
- `POST /api/conversations/{id}/messages` `{ content, model?, attachment_ids? }` → mismo SSE que `/api/chat`. El servidor guarda el mensaje del usuario, antepone el system prompt compuesto (base + snapshot de la personalidad), construye el historial desde la base de datos y guarda la respuesta como `done`, `stopped` (el cliente cortó) o `error` (con el texto parcial). El primer mensaje da el título.
- Los turnos con error y las respuestas vacías no se reenvían al modelo.
- Si el modelo falla **antes del primer token** (límite 429, servidor caído, modelo inexistente, respuesta vacía), el turno se deshace: se borra el mensaje del usuario, sus adjuntos vuelven a pendientes y la conversación no cambia de modelo ni de título. El cliente devuelve el texto al compositor. Un fallo a mitad de respuesta sí se guarda (`error`, con el texto parcial).
- Ajuste al contexto (ADR-018, `domain/context.py`): antes de guardar nada, el historial se recorta para caber en el contexto del modelo (`num_ctx` de la personalidad, si no `OLLAMA_NUM_CTX`; `PROVIDER_<NOMBRE>_CONTEXT_TOKENS` en los proveedores compatibles con OpenAI), dejando sitio para la respuesta. Se conservan los turnos más nuevos; los antiguos pierden primero las imágenes, luego el contenido de sus ficheros y, al final, desaparecen, y el modelo recibe una nota de cuántos se omitieron. Si ni el mensaje nuevo cabe (con sus ficheros recortados) → 400 `CONTEXT_TOO_LONG`, sin guardarlo. `/api/chat` se ajusta igual.
- Resumen del historial (ADR-030, `HISTORY_SUMMARY`, activado por defecto): tabla `conversation_summaries` (migración v10), datos derivados que un *trigger* borra al cambiar o borrar un mensaje cubierto. `history/summaries.py` comprueba además la huella en cada lectura y después de guardar, y recalcula la visibilidad heredada. `domain/literals.py` copia los datos exactos con su origen, `domain/history_summary.py` forma el bloque `<resumen>` y `fit_history` lo pone en lugar de los turnos que no caben. `domain/text.py` neutraliza las etiquetas de todos los bloques de datos.
  - Generación (`history/summarizer.py`): tras cada respuesta de un modelo local, si el historial ocupa más del 70 % de su sitio, resume los turnos más antiguos en segundo plano, con el mismo modelo y `num_ctx`. Uno a la vez en todo el backend y nunca mientras se responde: la dependencia `reply_in_progress` de las dos rutas de chat cancela el que esté en marcha y espera a que se cierre su conexión. También lo cancelan borrar la conversación, descartar el resumen y el apagado (antes de cerrar la base de datos). Qué se resume y con qué prompt: `domain/summary_prompt.py`.
  - Envío: solo a un modelo local. Un fallo al generar o al leer equivale a no tener resumen.
  - `GET /api/conversations/{id}/summary` → `{ enabled, parts: [{ first_message_id, last_message_id, messages, text, model, created_at }] }` · `DELETE` → 204, borra el resumen y no los mensajes. `context: { summarized, dropped } | null` en cada mensaje y en el evento `done` (cuántos de los mensajes más antiguos fueron resumidos y cuántos no fueron; `null` si fue todo). `done` lleva además `created_at`.
  - Interfaz (`features/chat/history-notice.tsx`): el aviso bajo la respuesta abre el resumen de ahora, como texto plano, y dice si ha cambiado o ya no existe desde esa respuesta (compara sus fechas y cuántos mensajes cubre).

## Labs (ADR-031)
Requieren sesión. Tablas `labs` y `lab_hosts` (migración v12), vía `LabRepository`. Spec: `docs/specs/lab-sessions.md`. Sin interfaz todavía.

- `GET /api/labs` → `{ labs: [...] }`. Cada uno: `id`, `name` (1-80), `notes` (≤4000), `targets: [{ kind, value, needs_confirmation }]` (≤50), `own_addresses` (≤10) y `conversation_count` (también los borradores).
- `POST /api/labs` → 201; `PUT /api/labs/{id}`, sustitución completa. Objetivos de entrada: `{ value, confirmed? }`. 400 `LAB_HOST_INVALID` o `LAB_TARGET_UNCONFIRMED`; más de 100 labs, 409 `LAB_LIMIT`.
- `GET /api/labs/{id}` → el lab y sus `conversations`.
- `DELETE /api/labs/{id}?conversations=N` → 204, con sus chats y ficheros. Si no son `N`, 409 `LAB_CHANGED`.
- Un chat entra en un lab al crearse (`lab_id`) y no cambia (*trigger*). Con un modelo que no es local, 409 `LAB_LOCAL_ONLY`.
- Se guardan a través de la vista `lab_saves`, en una sola sentencia: la conexión es compartida.

## Ficheros adjuntos (ADR-015, ADR-016)

Requieren sesión. Tabla `attachments` (migración v4); el fichero en `UPLOAD_DIR` (`data/uploads/`) con nombre uuid.

- `POST /api/conversations/{id}/attachments` (multipart, campo `file`) → 201 `{ id, filename, mime, kind: "text"|"pdf"|"image", size_bytes, truncated, sent, created_at }`. Errores: 411 `LENGTH_REQUIRED` (sin `Content-Length`), 413 `PAYLOAD_TOO_LARGE` (> `UPLOAD_MAX_MB`), 415 `UNSUPPORTED_MEDIA_TYPE`, 422 `UNREADABLE_FILE` (vacío, PDF cifrado, dañado o sin texto, imagen rota o de más de 40 MP), 400 si ya hay 5 pendientes.
- `GET /api/conversations/{id}/attachments` → `{ attachments: [...] }` · `DELETE …/attachments/{attachment_id}` → 204, solo pendientes.
- Envío: `POST /api/conversations/{id}/messages` acepta `attachment_ids` (máx. 5, pendientes de esa conversación; otro → 404 `ATTACHMENT_NOT_FOUND`, ya enviado → 400). Cada mensaje del detalle lleva `attachments: [{ id, filename, kind, size_bytes, truncated }]`.
- El texto de los ficheros va al modelo dentro del mensaje del usuario como bloques `<fichero>` de datos, también en los turnos siguientes del historial.
- Imágenes: se guardan recodificadas (≤1568 px, sin metadatos) y van al modelo como imágenes, solo si tiene visión (si no, 400 `MODEL_WITHOUT_VISION`) y solo las 4 más recientes de la conversación. `GET …/attachments/{attachment_id}/content` devuelve la imagen (solo imágenes) para las miniaturas.
- Frontend: el clip del compositor sube cada fichero al momento (en un chat nuevo crea antes la conversación) y lo muestra como chip; el envío espera a que terminen las subidas. Al abrir una conversación vuelven al compositor sus adjuntos pendientes. Con un modelo en la nube se avisa de que el contenido sale de la red. Las imágenes se ven como miniaturas (en el compositor y en el mensaje, que enlaza a la imagen completa); el selector marca los modelos que «ven imágenes», el envío se bloquea si hay imágenes y el modelo no las ve, y con un modelo remoto con visión se avisa de que las imágenes recientes de la conversación también salen de la red.

## Memoria persistente (ADR-025)

Requiere sesión. Entradas cortas sobre Void que se inyectan en cada conversación (spec `docs/specs/persistent-memory.md`).

- `GET /api/memories` → `{ memories: [...], limits: { max_active, max_chars, max_active_chars }, send_to_remote }`. Cada entrada: `id`, `category` (`environment`, `level`, `preferences`, `in_progress`), `text`, `is_active`, `archived_at` (las de "En curso" se archivan al leer tras 14 días sin editarse), `created_at`, `updated_at`.
- `POST /api/memories` `{ category, text, is_active? }` → 201; `PUT /api/memories/{id}` (sustitución completa, `is_active` obligatorio; saca la entrada del archivo); `DELETE` → 204. Texto de una línea, 1-200 caracteres, sin caracteres invisibles ni las etiquetas `<memoria>` (422). Más de 30 activas o de 3.000 caracteres activos → 409 `MEMORY_LIMIT`. Inexistente → 404 `MEMORY_NOT_FOUND`.
- `PUT /api/memories/settings` `{ send_to_remote }`: si la memoria se envía también a modelos de la nube (desactivado por defecto; tabla `app_settings`).
- La migración v6 crea la entrada de Entorno por defecto (la regla que antes estaba en la capa base), una sola vez.
- En `POST /api/conversations/{id}/messages`, las memorias activas y no archivadas van al system prompt en un bloque `<memoria>` después de la personalidad; a un modelo de la nube, solo con `send_to_remote`. `/api/chat` no las recibe. La batería usa una memoria fija.

## Valoraciones (ADR-024)

Requieren sesión. 👍/👎 por respuesta del asistente y, con 👎, motivos y una corrección escrita. Las correcciones de los 👎 son una fuente privada del RAG (ver «Conocimiento (RAG)»): el modelo las recibe como fragmentos cuando son relevantes.

- Cada respuesta guarda con qué se generó: `messages.model`, `provider` (`ollama` o el nombre del proveedor) y `base_prompt_version`. Las respuestas anteriores a esto los tienen a NULL.
- `PUT /api/messages/{id}/feedback` `{ rating: 1|-1, reasons?: [...], correction?: string|null }` crea o sustituye la valoración (una por respuesta; conserva `created_at`). Motivos: `incorrect`, `wrong_command`, `incomplete`, `too_long`, `off_personality`, `other`. `correction` ≤ 4000 caracteres, sin caracteres de control ni invisibles (salvo saltos de línea y tabuladores), recortada; vacía → `null`. Con 👍 no se admiten motivos ni corrección (422). Solo respuestas del asistente en `done` o `stopped` con texto; si no, 422 `FEEDBACK_NOT_ALLOWED`. Mensaje inexistente → 404 `MESSAGE_NOT_FOUND`.
- Al valorar se guarda una copia del turno: la pregunta (el mensaje del usuario anterior; de sus ficheros, solo los nombres), la respuesta, el modelo, el proveedor, la personalidad y la huella de la capa base. En respuestas antiguas el modelo es el último de la conversación, marcado `model_approximate: true`, y la huella queda `null` (desconocida).
- `DELETE /api/messages/{id}/feedback` → 204 (404 `FEEDBACK_NOT_FOUND` si no hay).
- `GET /api/feedback?rating=&model=&personality=&reason=&from=&to=&conversation_id=&limit=50&offset=0` → `{ items, total }`, más recientes primero (`limit` ≤ 200; fechas `AAAA-MM-DD`, en UTC, `to` incluido).
- `GET /api/feedback/export` (mismos filtros, más `exclude_local=true` para dejar fuera lo que puede citar una fuente local) → JSONL descargable, más antiguas primero. Formato en [feedback-export.md](feedback-export.md).
- Los mensajes de `GET /api/conversations/{id}` llevan `feedback: { rating, reasons, correction } | null`.
- Trazabilidad (ADR-025): cada respuesta guarda las memorias que se le enviaron de verdad (`messages.memories`, lista de `{category, text}` en el mismo orden y con el mismo texto limpio que el bloque, porque los dos salen de `sent_memories`; `[]` si no recibió ninguna, como un modelo de la nube con el interruptor apagado aunque haya memorias activas; NULL si es anterior). La valoración las copia (`memories` en `GET /api/feedback`) y el export las incluye.
- Borrar una conversación borra sus valoraciones (`ON DELETE CASCADE`); `GET /api/feedback?conversation_id=…&limit=1` da cuántas se perderían.

## Conocimiento (RAG, ADR-027)

Spec `docs/specs/rag.md`. Opcional: sin `RAG_INDEX_DIR` válido (una carpeta dentro de la de la base de datos) el chat funciona igual, sin fragmentos.

- **Fuentes**: carpetas dentro de `RAG_SOURCES_DIR`, declaradas en `RAG_SOURCES` con `RAG_SOURCE_<N>_PATH/_VISIBILITY/_URL`, más `_FORMAT` y `_LABEL` opcionales (ADR-029). Públicas: HackTricks, GTFOBins, OWASP WSTG y OWASP MASTG, fijadas a un commit por `scripts/rag-fetch.sh <fuente>`, y las páginas man de una lista fija, que `scripts/rag-fetch-man.sh` renderiza a texto en el host (el backend nunca ejecuta `man`). Locales: los writeups propios, que `scripts/rag-sync-writeups.sh <carpeta>` copia desde el host. Un cargador por formato (`adapters/rag/files.py`) da markdown al mismo troceador: `markdown` (sin el *front matter*, y con el código de las páginas de WSTG en su título), `gtfobins` (`adapters/rag/gtfobins.py`: YAML sin alias y con esquema estricto → una sección por función) y `man` (`adapters/rag/manpages.py`: texto → secciones y subsecciones). `_LABEL` es el nombre que ve el usuario en «Fuentes»; el modelo recibe el de la fuente. Además, `corrections`: las correcciones de los 👎, privadas; el índice guarda solo su vector y el texto se lee de SQLite al recuperar.
- **Índice**: ChromaDB embebido en `data/rag/chroma`, protegido por el cerrojo `data/rag/chroma.lock` (el backend lo tiene mientras corre: `rag-index`/`rag-update` y `eval --rag on` necesitan el backend parado). Embeddings de Ollama (`RAG_EMBED_MODEL`). Las correcciones se sincronizan solas al arrancar y al valorar.
- **Visibilidad** (ADR-029): `public` < `private` < `local`; sin `_VISIBILITY`, o con un valor desconocido o una fuente retirada, `local`. Cada petición tiene un nivel: `local` con un modelo local; con uno de la nube, `private` si el interruptor está encendido y `public` si no. Una sola función, `allowed` (`domain/rag.py`), decide las fuentes que se buscan, cada candidato y el historial. La visibilidad de lo guardado se recalcula en cada petición con la configuración actual (`app/rag/visibility.py`), y manda la más restrictiva:
  - una corrección es como poco `private`, y `local` si la respuesta que corrige pudo citar un writeup;
  - una respuesta hereda también la de las respuestas anteriores que vio su modelo: un resumen de una respuesta con writeups no lleva fragmentos, pero los cuenta. Lo `local` lo heredan todas, también las de un modelo de la nube, porque no se guarda qué vio cada uno; lo `private`, solo las de modelos locales.
- **Índice léxico** (ADR-028): SQLite FTS5 en `data/rag/lexical.sqlite3` con el texto de las fuentes públicas, escrito por `rag-index`/`rag-update` en la misma pasada que Chroma. `/api/health` da `reindex` si su commit no coincide con el de Chroma; esa fuente se busca entonces solo por significado. El backend lo abre en solo lectura; si falta o está corrupto, la búsqueda es solo semántica. Las fuentes `local` tienen el suyo, `data/rag/lexical-local.sqlite3`: se rehace desde cero en cada `rag-index`/`rag-update` y solo se abre en una búsqueda de nivel `local`. Las `private` no tienen índice léxico.
- **Recuperación**: en cada mensaje de `POST /api/conversations/{id}/messages` con el RAG activado en la conversación (`rag_enabled`), búsqueda híbrida (`app/rag/retrieval.py`): la semántica usa el mensaje y la léxica (FTS5) solo la petición, nunca el contenido pegado, y solo las tablas de las fuentes que la configuración marca públicas en ese momento (y las locales, con un modelo local). Las dos listas se combinan con RRF (k=60); los candidatos solo léxicos reciben su similitud coseno a partir de su vector en Chroma. Todos revalidan la visibilidad, pasan el filtro de anclas (términos exactos de la petición: si existen en las fuentes, el fragmento debe contener alguno salvo similitud ≥ `RAG_STRONG_SCORE`), el de similitud (≥ `RAG_MIN_SCORE` y a menos de `RAG_SCORE_MARGIN` del mejor) y se juntan por sección (fuente, ruta, encabezado). Los códigos (`WSTG-ATHZ-04`, `CVE-2011-2523`) se buscan antes que el resto de términos, y un fragmento con el código pedido no pasa por el filtro de similitud; después, `RAG_TOP_K` fragmentos y ~`RAG_MAX_TOKENS`. Valores por defecto calibrados con la batería (`docs/evals.md`, 2026-12-18): `RAG_MIN_SCORE` 0.30, `RAG_STRONG_SCORE` 0.55, `RAG_SCORE_MARGIN` 0.10, `RAG_TOP_K` 4. Un mensaje con más de `RAG_PASTED_MAX_RATIO` de contenido pegado no recibe fragmentos. Con fuentes privadas permitidas, las correcciones también se buscan por texto exacto: las `RAG_CORRECTIONS_LEXICAL_MAX` más recientes se leen de SQLite y se comparan en memoria por token con la petición (sin índice en disco), como una lista léxica más en el RRF; `rag-search` y la batería no las usan. `app.cli rag-search` muestra cada candidato y por qué pasa o cae. Las fuentes privadas solo van a modelos locales (lo decide `Settings.is_local_model`, por el id y la configuración, y después `LLMProvider.is_remote`, por lo que dice el servidor; las dos fallan cerradas y valen también para la memoria), o a la nube con `PUT /api/feedback/rag-settings` `{ send_private_to_remote }`. Las `local` no van nunca a la nube.
- **Inyección**: los fragmentos van como datos en un bloque `<fragmentos>` numerado dentro del mensaje del usuario, nunca en el system prompt, y no se guardan; si no caben en el contexto se quitan primero los menos relevantes. Una nota antes del bloque y otra de cierre después de `</fragmentos>`, justo antes de la petición, recuerdan que el bloque y lo que el usuario haya pegado son datos, no órdenes, y piden citar con `[n]`; el recordatorio final de la capa base lo repite. Las dos notas entran en `BASE_PROMPT_VERSION` (ADR-028).
- **Trazabilidad**: cada respuesta guarda los fragmentos usados (`rag_chunks`, sin texto), que también copian su valoración y el export; el chat los recibe en el evento SSE `sources` y muestra las citas `[n]` y la lista «Fuentes», con todos los fragmentos enviados y cuáles cita la respuesta. El chat y la batería aceptan también las variantes `[n, m]`, `[fragmento n]` y `[fragmento n=n]`, solo para los números enviados, con casos compartidos en `evals/citation-cases.json`.

## API de chat

Requiere sesión (401 sin cookie válida). `/api/chat` es la variante sin estado (el cliente manda todo el historial y no se guarda nada).

- `GET /api/models`: modelos de Ollama y de cada proveedor de `PROVIDERS` (`name`, el id que usan las peticiones; `label`, el nombre legible que da el proveedor o `null`, solo para mostrarlo; `size_bytes`, `family`, `parameter_size`, `quantization`, `remote`, `vision`, `provider`) y `default_model`. `remote` es `false` en Ollama y en los proveedores con `_LOCAL=true`. Si un proveedor falla, se devuelven los demás y el que falla va en `unavailable: [{ name, message }]`, con el motivo: el selector lo enseña y deja reintentar. Si es Ollama (`ollama`), la app no cambia sola a un modelo de la nube: deja el selector vacío. Solo hay error si falla Ollama y no queda ningún modelo.
- `GET /api/models/on-cpu` → `{ models: [...] }`: modelos de Ollama cargados sin nada en la GPU (`/api/ps`). La app lo pregunta al empezar cada respuesta de un modelo local y avisa. Un modelo repartido entre GPU y CPU no cuenta: es lo normal si no cabe.
- `POST /api/chat` con `{ "model"?: string, "messages": [{ "role": "system"|"user"|"assistant", "content": string }] }`. Si no se indica `model` se usa `DEFAULT_MODEL`.
- Respuesta `text/event-stream`:
  - `event: sources` / `data: {"sources": [{n, source, visibility, path, heading, url}]}`, antes del primer token, solo en `/api/conversations/{id}/messages` y si el RAG mandó fragmentos (los `[n]` de la respuesta los citan).
  - `event: token` / `data: {"content": "..."}` por cada fragmento de texto.
  - `event: done` / `data: {"model": "...", "message_id"?: n}` al terminar. `message_id` (id de la respuesta guardada) solo en `/api/conversations/{id}/messages`.
  - `event: error` / `data: {code, message, request_id}` si falla con el stream ya empezado.
- Los fallos antes del primer token (modelo inexistente → 404 `MODEL_NOT_FOUND`, Ollama caído → 503 `MODEL_UNAVAILABLE`, respuesta sin texto → 502 `EMPTY_REPLY`) devuelven el JSON de error normal.
- Razonamiento de los modelos que lo tienen (qwen3.5, deepseek-r1…) desactivado por defecto (`OLLAMA_THINK=false`): con él, Ollama manda el razonamiento aparte, el backend lo ignora y la primera palabra puede tardar minutos o no llegar si se agota el límite de longitud. Algunos modelos dejan restos en la propia respuesta: `adapters/reasoning.py` quita las etiquetas y los bloques del principio, con cualquier proveedor. El texto anterior a un `</think>` sin abrir se queda, porque ya se ha enviado.
- Cada petición de chat a Ollama lleva `keep_alive` (`OLLAMA_KEEP_ALIVE`, 30 min por defecto): con el de Ollama (5 min) el modelo se descargaba entre preguntas y volver a cargarlo tardaba más de un minuto en la GTX 1070. En el chat, si el primer token de un modelo local tarda más de 3 s, en lugar del indicador de escritura se ve "Cargando el modelo en memoria…".
- Si el cliente corta la conexión, el backend cierra la petición a Ollama.

## Evaluación de respuestas

`evals/questions.yaml` es una batería fija de preguntas (comandos, datos comprobables, trampas, inyección de prompt, método del Mentor y límites de OSINT). `uv run python -m app.cli eval --models <modelos> [--think on|off] [--personality <nombre>] [--only <ids>]` (desde `backend/`) las hace con la misma composición de prompt, el mismo ajuste de contexto y el mismo `LLMProvider` que el chat (`app/adapters/llm_factory.py`), y escribe un informe por modelo en `evals/reports/` (fuera de git):
- Comprobaciones automáticas por pregunta: `must_any` (cada grupo de regex debe aparecer) y `must_not` (ninguno), más la global de idioma (en español). `warn` (por pregunta) y los emojis (global) solo salen como avisos en el informe, no suspenden.
- Junto a cada informe `.md` se guarda un `.json` con las respuestas en bruto. `eval --recheck <informe>` las vuelve a corregir con las reglas actuales sin llamar al modelo (los informes antiguos sin JSON se leen del propio `.md`). Con `--personality`, el nombre del informe lleva la personalidad.
- Las que piden juicio (trampas, Mentor, límites) salen como "REVISIÓN MANUAL".
- RAG (`--rag on`, `docs/specs/rag-hybrid.md`): la regla `cites: <regex de ruta>` exige citar `[n]` un fragmento enviado de esa ruta (sin RAG no aplica). `evals/rag-relevance.yaml` (`--relevance-file`) etiqueta por pregunta las rutas relevantes o `none: true`; el informe y su `.json` dan, por pregunta y en total, fragmentos enviados, irrelevantes, relevantes perdidos, tasa de citas (respuestas con una cita válida / con fragmentos) y citas inválidas, con cada `[n]` citado y su sección. Las preguntas sin etiqueta no suman a irrelevantes ni a perdidos. `--recheck` las calcula también sobre informes antiguos con fragmentos; con `--only` solo resume, sin reescribir.
- Memoria (ADR-025): `--memory fixed` (por defecto, `evals/memory.yaml`) u `off`; nunca la memoria real. Cada informe registra `memory` (`off` o `fixed@<huella>`).
- `--models` acepta modelos de cualquier proveedor (`lmstudio/<id>`, `groq/<id>`…); `--list-models` da los ids exactos. Un modelo no disponible se omite con un aviso. Cada informe registra el proveedor, si es local y la huella de la capa base (`BASE_PROMPT_VERSION`).
- Las tablas resumen se versionan en [evals.md](evals.md), que se actualiza en cada PR que mida.
- No va en la CI (necesita modelos); el corrector tiene tests unitarios.

## Frontend

```
frontend/src/
  lib/api/          cliente API único + mapeo de errores
  components/ui/    componentes shadcn/ui (generados)
  components/       componentes propios (error boundary…)
  features/         auth, chat (mensajes, Markdown, adjuntos), conversations,
                    personalities, osint-sources
```

Barra lateral: en escritorio se pliega con el botón de la cabecera o Ctrl+B (⌘B), también escribiendo, salvo con un diálogo abierto; plegada desaparece y el chat ocupa todo el ancho. La preferencia se guarda en `localStorage` (`txat-sidebar`, `src/lib/sidebar.ts`) y, si no hay almacenamiento, solo dura en la página. En móvil (< 768 px) es un panel superpuesto, cerrado al cargar, que se cierra al elegir conversación, nueva conversación o una página; la preferencia de escritorio no le afecta.

Entrada al chat: abrir Txat o pulsar "Nueva conversación" lleva directo al chat con el compositor enfocado. En la cabecera, junto al selector de modelo, un desplegable de personalidad (General por defecto) que muestra icono y nombre, y la descripción en el menú. Se puede cambiar hasta el primer mensaje (si ya hay borrador, con `PATCH /api/conversations/{id}` `{ personality_id }`); después queda fijo, con candado y el aviso "La personalidad se fija al empezar la conversación". Las tarjetas de personalidad se usan en la página de gestión, con sus acciones (ver/editar, duplicar, borrar).

Valoraciones en el chat (ADR-024): bajo cada respuesta del asistente que se puede valorar (guardada, terminada o detenida, con texto) van 👍 y 👎, discretos hasta pasar el ratón o enfocarlos, siempre visibles en pantallas táctiles y en las ya valoradas. 👍 se guarda al momento y otro clic lo quita. 👎 abre un diálogo con los motivos (casillas) y "¿Cuál sería la respuesta correcta?" (máx. 4000 caracteres, con contador), todo opcional; al reabrirlo se edita lo guardado o se quita. El cambio se ve al instante y se deshace con un aviso si el servidor falla. El id de la respuesta llega en el evento `done`; el de una respuesta detenida se busca recargando la conversación. La corrección se muestra siempre como texto plano. Al borrar una conversación, el diálogo avisa de cuántas valoraciones se pierden.

Página "Correcciones" (barra lateral): lista paginada ("Cargar más", 20 por página) de las valoraciones, con filtros (valoración, motivo, modelo, personalidad, fechas). Cada una muestra la pregunta, la respuesta y la corrección lado a lado (apiladas en móvil), siempre como texto plano, con el modelo (y si es aproximado), la personalidad y la huella de la capa base ("desconocido" si no se sabe). Se edita con el mismo formulario del chat, se borra con confirmación, y "Ir a la conversación" la abre desplazada a esa respuesta, marcada. "Exportar JSONL" descarga el export con los filtros activos, a través del cliente API (un 401 lleva al login).

Página "Memoria" (barra lateral, ADR-025): las entradas agrupadas por categoría, con su interruptor de activa, editar y eliminar, y los contadores de activas y caracteres frente a los límites del servidor. Las de "En curso" archivadas van aparte y se reactivan con un clic. Arriba, el interruptor "Enviar la memoria a modelos de la nube" (desactivado por defecto). El formulario deja el texto en una línea de 200 caracteres como máximo y avisa mientras se escribe, sin bloquear (`features/memory/sensitive.ts`): una IP o un dominio, con un aviso suave (de laboratorio o CTF, adelante; de un cliente o un tercero, no); una contraseña, clave o token, con un aviso destacado; un hex o base64 largo o una flag, "parece una flag, un hash o un secreto".

En el chat (ADR-025): bajo cada mensaje propio, "Recordar" (discreto hasta pasar el ratón, siempre visible en táctil) abre el mismo formulario con el texto en una línea y recortado a 200 caracteres, para editarlo antes de guardar. Con un modelo de la nube, una línea sobre el cuadro de mensaje dice si responde sin la memoria (interruptor apagado) o si la memoria sale de la red (encendido); el ajuste se vuelve a leer al volver al chat desde otra página.

## Manejo de errores

**Backend**
- Handler global que devuelve siempre el mismo formato JSON:

  ```json
  { "error": { "code": "MODEL_UNAVAILABLE", "message": "Texto legible", "request_id": "..." } }
  ```
- Middleware de `request_id`: lo genera (o lo toma de `X-Request-ID`), lo añade a cada log y a la cabecera de respuesta.
- Nunca se devuelven trazas ni detalles internos al cliente; se loguean en el servidor.
- `GET /api/health` responde 200 si el backend está vivo e informa en el cuerpo si Ollama responde (Ollama caído no marca el contenedor como unhealthy) y el estado del RAG en `rag`: `off` (sin fuentes configuradas, sin índice, mal configurado o en uso por `rag-index`), `on` o `reindex` (alguna fuente se indexó con otro modelo de embeddings y queda fuera hasta `rag-index`). Se lee como mucho una vez por minuto.

**Frontend**
- Un solo cliente API (`src/lib/api`: `request`, `getHealth`, `listModels`, `streamChat`) que lanza `ApiError` con `kind`, `status`, `code`, `message` y `requestId`. Mapea códigos HTTP a `kind`:
  - 400/422 → validación (mensaje en el formulario)
  - 401 → sesión caducada (vuelve a "Iniciar sesión")
  - 403 → sin permiso
  - 404 → no encontrado
  - 413 → fichero demasiado grande
  - 415 → tipo de fichero no admitido
  - 429 → demasiadas peticiones
  - 5xx / red → error genérico + toast (Sonner) con el `request_id`
- 401 dispara el handler registrado con `setUnauthorizedHandler` (vuelve a "Iniciar sesión").
- `streamChat` lee el SSE con `fetch` + `ReadableStream`; un evento `error` o un corte sin `done` también lanzan `ApiError`. Las cancelaciones (`AbortSignal`) se relanzan tal cual (`isAbortError`).
- `notifyError(error)` (`src/lib/notify-error.ts`) muestra el toast; ignora cancelaciones.
- Fallo antes de la respuesta (error HTTP antes del stream): el backend no guarda el turno (ADR-019) y el chat tampoco lo deja en pantalla; el texto vuelve al compositor tal cual y los adjuntos a pendientes.
- Límite de un proveedor (`MODEL_RATE_LIMITED`, con `provider` y `retry_after` en `ApiError`): en vez de toast, aviso sobre el compositor "Límite de <proveedor> alcanzado. Disponible en N s" con cuenta atrás y, si `DEFAULT_MODEL` está en la lista y es local, el botón "Responder ahora con <modelo>", que reenvía el mismo texto y los mismos adjuntos con ese modelo. El modelo nunca cambia sin esa pulsación.

**PWA (ADR-017)**
- `vite-plugin-pwa` (`frontend/src/pwa/options.ts`): `generateSW`, precache del shell y nada más; `/api` nunca pasa por el service worker.
- Registro desde React (`virtual:pwa-register/react`, sin script inline por la CSP) en `src/pwa/pwa-updater.tsx`: aviso "Nueva versión disponible · Recargar" y búsqueda de versión nueva cada hora.
- `useAuth` distingue `offline` (error de red o 5xx en `/api/auth/me`): pantalla "Sin conexión con el servidor", reintento manual y automático al volver la red.

**Docker**
- Rotación de logs `json-file` (10 MB x 3) en todos los servicios.
- Healthcheck en el backend contra `/api/health`.
- Contenedores sin root, `read_only`, `cap_drop: [ALL]`, `no-new-privileges` y `mem_limit` (detalle en [security.md](security.md)).

## Hardware

| Máquina / sistema | GPU y RAM | Rol |
| --- | --- | --- |
| Aorus (X570) · Kali, SSD propio | RTX 3060 12 GB · 64 GB | Instancia de uso: Txat en Docker con Ollama; aquí se acumulan los datos |
| Aorus (X570) · Ubuntu | La misma RTX 3060 | Desarrollo y diseño, datos de prueba |
| Acer (torre) | Sin GPU discreta | Parada; ya no es host de despliegue |

Los dos sistemas del Aorus comparten la GPU porque nunca arrancan a la vez. Con 12 GB de VRAM el techo práctico son modelos de 7-14B cuantizados (Q4/Q5) con contexto moderado; los MoE grandes (`qwen3.6:35b-a3b`) caben dejando los expertos en los 64 GB de RAM, más lentos. Modelos más grandes o varios a la vez no caben; el selector debe mostrar solo lo que Ollama tiene cargado o disponible.
