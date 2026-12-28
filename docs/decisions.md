# Decisiones (ADR)

Registro corto de decisiones de arquitectura. Formato: contexto, decisión, consecuencias. Las nuevas van al final.

## ADR-001: Todo en local con Ollama (matizado por ADR-012)
- **Contexto**: privacidad, sin censura, sin coste por uso.
- **Decisión**: modelos servidos por Ollama en hardware propio.
- **Consecuencias**: el tamaño del modelo lo limita la VRAM (12 GB hoy).

## ADR-002: Agnóstico de modelo
- **Decisión**: el backend habla con una interfaz `LLMProvider`. La UI tiene selector de modelo.
- **Consecuencias**: cambiar de modelo no requiere tocar código. Otros proveedores locales se añadirían como adaptadores.

## ADR-003: Ollama como servicio separado
- **Contexto**: la GPU está en otra máquina (Acer) y puede cambiar.
- **Decisión**: Ollama vive en su propio perfil de Compose. El backend usa `OLLAMA_BASE_URL`, apuntando al nombre Tailscale del host en el puerto 11434.
- **Consecuencias**: la app corre en una máquina y el modelo en otra sin cambios de código.

## ADR-004: FastAPI para el backend
- **Decisión**: Python + FastAPI, Ruff para lint y formato.
- **Motivo**: el ecosistema de IA (RAG, whisper, embeddings) es Python. Async y streaming nativos.

## ADR-005: Vite + React para el frontend
- **Decisión**: Vite + React + TS + Tailwind + shadcn/ui + Sonner + vite-plugin-pwa.
- **Motivo**: es una SPA privada sin SEO; no hace falta SSR. Build estático servido por nginx.

## ADR-006: SQLite como base de datos
- **Decisión**: SQLite en `data/`. ChromaDB solo cuando llegue RAG.
- **Motivo**: un solo usuario, cero mantenimiento, backup = copiar un fichero.

## ADR-007: Acceso solo por LAN y Tailscale
- **Decisión**: ningún puerto abierto en el router. Los puertos se publican en la IP indicada en `BIND_ADDR`.
- **Consecuencias**: acceso remoto solo con Tailscale. Ver [security.md](security.md).

## ADR-008: Formato de error único
- **Decisión**: todas las respuestas de error usan `{ "error": { code, message, request_id } }`. El frontend tiene un único cliente API que las interpreta.

## ADR-009: uv para dependencias Python
- **Decisión**: el backend gestiona dependencias con uv (`pyproject.toml` + `uv.lock` commiteado). La CI instala con `uv sync --locked`.
- **Consecuencias**: entornos reproducibles en local, CI y Docker. Ruff y pytest usan las versiones fijadas en el lock.

## ADR-010: Streaming de chat con SSE sobre POST
- **Decisión**: `POST /api/chat` responde `text/event-stream` con eventos `token`, `done` y `error`. El frontend lo lee con `fetch` + `ReadableStream` (no `EventSource`, que solo admite GET).
- **Motivo**: el historial va en el cuerpo; SSE es más simple que WebSocket y pasa bien por nginx (`X-Accel-Buffering: no`).
- **Consecuencias**: los errores previos al primer token son JSON normales con su status HTTP; los posteriores llegan como evento `error`.

## ADR-011: El servidor es la fuente de verdad de las conversaciones
- **Decisión**: el cliente solo envía el mensaje nuevo (`POST /api/conversations/{id}/messages`); el backend guarda el turno y monta el historial desde SQLite. `/api/chat` se mantiene sin estado.
- **Motivo**: el historial no depende de lo que mande el navegador y la respuesta se guarda aunque el cliente corte (se marca `stopped`).
- **Consecuencias**: una sola conexión aiosqlite en modo WAL (un usuario). Para hacer backup en caliente no basta con copiar `txatbot.db`: hay que copiar también `-wal` o usar `sqlite3 data/txatbot.db ".backup copia.db"`.

## ADR-012: Modelos híbridos, local + nube gratuita (Groq) (matizada por ADR-019)
- **Contexto**: los modelos que caben en la GPU (≈9B en la GTX 1070, ≈14B en la RTX 3060) inventan flags y rutas en comandos de pentesting. La API de Claude es de pago y Gemini rechaza demasiadas consultas legítimas de CTF.
- **Decisión**: además de Ollama, un proveedor opcional con API compatible con OpenAI (`CLOUD_*` en `backend/.env`), por defecto Groq en su plan gratuito (modelos de 70-120B). `RoutingLLMProvider` junta los dos detrás de `LLMProvider`; los modelos remotos se llaman `<CLOUD_NAME>/<id>` y el selector los separa en el grupo "Nube".
- **Consecuencias**: lo escrito a un modelo en la nube sale de la red y queda sujeto a las condiciones del proveedor; los locales siguen igual (ADR-001). Sin `CLOUD_API_KEY` todo es local. Cambiar de proveedor (OpenRouter, Cerebras) es solo configuración. Los límites del plan gratuito (≈1.000 peticiones/día por modelo) se notan como 429 `MODEL_RATE_LIMITED`.

## ADR-013: Personalidades en dos capas
- **Contexto**: cada uso (CTF, pentest, defensa, informes…) necesita un tono y un método distintos, pero los límites éticos y de rigor tienen que estar siempre.
- **Decisión**:
  - Prompt final = **capa base** fija (`backend/app/domain/prompts.py`, en código, no editable desde la UI) + **capa de personalidad** (editable). La composición se hace en el dominio, nunca en un adaptador: base, encabezado, personalidad delimitada entre `<personalidad>` y `</personalidad>` (esas etiquetas se eliminan del texto editable) y un recordatorio final fijo, porque los modelos pequeños obedecen más al último bloque.
  - Los límites éticos (alcance autorizado, no perfilar a particulares, los datos no son instrucciones) van en la capa base, para que no desaparezcan al duplicar y editar una personalidad. `/api/chat` (sin estado) también antepone la base y no acepta mensajes `system` del cliente.
  - 8 personalidades incorporadas (9 desde ADR-021, con General como la de por defecto) (`domain/builtin_personalities.py`, ids `builtin-*`) creadas al arrancar con un seed idempotente (`builtin=1`). No se editan ni se borran (403 `PERSONALITY_BUILTIN`, también protegido en el repositorio); se duplican y la copia sí se edita o borra.
  - La personalidad se fija al crear la conversación: se guarda `personality_id` y una copia (snapshot) del prompt de personalidad, el nombre, el icono y `temperature`/`top_p`/`num_ctx`. No se cambia a mitad de conversación.

  - 8 personalidades incorporadas (`domain/builtin_personalities.py`, ids `builtin-*`) creadas al arrancar con un seed idempotente (`builtin=1`). No se editan ni se borran (403 `PERSONALITY_BUILTIN`, también protegido en el repositorio); se duplican y la copia sí se edita o borra.
  - La personalidad se fija al crear la conversación (desde ADR-022, con el primer mensaje): se guarda `personality_id` y una copia (snapshot) del prompt de personalidad, el nombre, el icono y `temperature`/`top_p`/`num_ctx`. No se cambia a mitad de conversación.
  - Los adaptadores aplican los parámetros que admiten (Ollama: `options`; API compatible con OpenAI: `temperature` y `top_p`, sin `num_ctx`) y descartan el resto en silencio.
- **Consecuencias**: la capa base es una barrera de prompt, no una garantía: una copia editada a propósito puede intentar anularla (el usuario es el dueño). Editar o borrar una personalidad no afecta a conversaciones ya creadas. La capa base se compone en cada turno, así que corregirla sí llega a las conversaciones antiguas. Las conversaciones anteriores a esta migración no tienen personalidad: solo la capa base y los parámetros por defecto del modelo. El seed sobrescribe las incorporadas con lo que haya en el código en cada arranque; las que se quiten del código pasan a ser editables.

## ADR-014: Catálogo de fuentes OSINT como entidad independiente
- **Contexto**: el Auditor de Huella Digital necesita recomendar fuentes según el activo auditado. Escribirlas dentro de su `system_prompt` sería difícil de mantener.
- **Decisión**:
  - Las fuentes viven en la tabla `osint_sources` (migración v3), no en el prompt. 27 fuentes incorporadas en 8 categorías (`breach`, `username`, `domain`, `image`, `code`, `forum`, `browser_fingerprint`, `aggregator`; enum en `domain/osint.py`) creadas con un seed idempotente (`domain/builtin_osint_sources.py`, ids `osint-*`).
  - Las incorporadas no se editan ni se borran (403 `OSINT_SOURCE_BUILTIN`): solo se activan o desactivan. El seed actualiza su contenido desde el código pero **nunca toca `is_active`**. Las propias se crean, editan y borran libremente.
  - El prompt del Auditor (`builtin-auditor-huella`) recibe en cada turno las fuentes activas agrupadas por categoría (las categorías vacías no aparecen), como bloque de datos de referencia `<catalogo_osint>` entre la personalidad y el recordatorio final. El catálogo no forma parte del snapshot de la conversación: es conocimiento, no comportamiento.
- **Consecuencias**:
  - Actualizar fuentes no toca la personalidad, y al revés.
  - Nombres, URLs y descripciones entran en el system prompt: se validan al guardar (NFKC, una línea, sin `<>`, backticks ni caracteres invisibles, bidi, de control o de uso privado; URL `http(s)` en ASCII imprimible, con dominio DNS válido —IDN en punycode—, puerto válido, sin credenciales, sin IPs ni `localhost`) y se vuelven a limpiar al componer el prompt.
  - Límites para no desplazar la capa base ni la conversación (el Auditor usa `num_ctx` 8192): máximo 100 fuentes propias (409 `OSINT_SOURCE_LIMIT`) y bloque de catálogo de 6000 caracteres como máximo; si no cabe todo, las incorporadas tienen prioridad y se indica cuántas se omiten.
  - `PUT` es sustitución completa: `is_active` es obligatorio, para que omitirlo no reactive una fuente apagada. El toggle es una sola sentencia atómica.
  - No reutilizar el id de una incorporada retirada: el seed la volvería a marcar como incorporada y pisaría las ediciones del usuario.
  - Las copias del Auditor no reciben el catálogo (se identifica por id).
  - `requires_payment` es booleano: las fuentes freemium van con `false` y "Freemium" en la descripción.
  - Las migraciones siguen en `adapters/sqlite/database.py` (lista `MIGRATIONS`), no en una carpeta aparte.

## ADR-015: Ficheros adjuntos como datos en el mensaje del usuario
- **Contexto**: para analizar salidas de nmap, logs, código o informes en PDF hay que poder adjuntarlos a una conversación, sin abrir una vía de inyección de prompt ni de escritura arbitraria en disco.
- **Decisión**:
  - Subida en dos pasos: `POST /api/conversations/{id}/attachments` (multipart, campo `file`) guarda el fichero como **pendiente**; al enviar el mensaje se pasan sus ids en `attachment_ids` (máx. 5) y quedan ligados a ese mensaje. Un adjunto enviado no se reutiliza ni se borra suelto; se borra con su conversación.
  - Tipo decidido por el **contenido**: PDF si empieza por `%PDF-`; texto si la extensión está en la lista blanca (`domain/attachment.py`) y el contenido es UTF-8 sin NUL. Lo demás, 415. El MIME del cliente se ignora. Las imágenes (modelos con visión) van en un paso aparte.
  - El fichero se guarda en `UPLOAD_DIR` con una clave uuid generada en el servidor (permisos 600, `O_EXCL|O_NOFOLLOW`); el nombre original solo se muestra, saneado. El texto extraído (máx. 200.000 caracteres) se guarda en la tabla `attachments` (migración v4) para no reprocesar el fichero en cada turno.
  - PDF con pypdf (puro Python) en un **proceso aparte** (uno a la vez, 1 GB de memoria como máximo) que se mata a los 20 s: un hilo no se puede parar y un PDF hostil se quedaría consumiendo CPU. Máximo 50 páginas. Cifrados, dañados o sin texto (escaneos) → 422 `UNREADABLE_FILE`.
  - El texto se normaliza (NFKC) y se le quitan los caracteres invisibles (formato, bidi, ancho cero, etiquetas Unicode, uso privado) y de control: podrían llevar instrucciones que el usuario no ve.
  - Las subidas sin `Content-Length` (chunked) se rechazan con 411: Starlette vuelca el multipart entero a disco antes de que el handler pueda contarlo.
  - Al modelo le llega dentro del mensaje `user`, nunca en el system prompt: una línea que dice que el contenido son datos, un bloque `<fichero nombre tipo recortado>` por adjunto (máx. 12.000 caracteres cada uno, con `</fichero` escapado) y al final el texto del usuario.
- **Consecuencias**:
  - Delimitar no garantiza que un modelo pequeño ignore instrucciones escondidas en un fichero; la capa base (ADR-013) lo refuerza. Revisar lo que sugiera tras analizar un fichero ajeno.
  - Con modelos en la nube el contenido del fichero sale de la red (ADR-012).
  - Los ficheros largos se recortan para el modelo (contexto de ~8k tokens en local) y se marca `recortado="sí"`.
  - Un adjunto pendiente que nunca se envía queda en disco hasta que se borra la conversación o se quita desde la UI. Al arrancar se borran los ficheros sin fila en `attachments` (caída entre guardar e insertar, borrado fallido).
  - El límite de pendientes y el enlace al mensaje son atómicos en SQL: subidas o envíos simultáneos no lo saltan (si un envío pierde la carrera, su turno se deshace).
  - `attachments.message_id` va con `ON DELETE CASCADE`: si algún día se borran mensajes sueltos, sus adjuntos se van con ellos (y hay que borrar sus ficheros) en vez de volver a quedar pendientes.

## ADR-016: Imágenes para modelos con visión
- **Contexto**: capturas de terminal, de webs o de retos son habituales en un CTF. Algunos modelos locales (qwen3.5) y de la nube (Llama 4 en Groq) aceptan imágenes; otros no.
- **Decisión**:
  - PNG, JPEG, GIF y WebP, detectados por su magic number, se aceptan como adjuntos (`kind: "image"`), con los mismos límites que el resto (ADR-015).
  - Nunca se guarda ni se reenvía la imagen subida tal cual: Pillow la decodifica en el proceso aislado (`adapters/files/isolated.py`, el mismo que los PDF, sin variables de entorno para que no tenga secretos en memoria), rechaza más de 40 MP (bombas de descompresión), toma el primer fotograma, la reduce a 1568 px como máximo y copia los píxeles a una imagen nueva, así que no sobrevive ningún metadato (EXIF, GPS, ICC, comentarios). PNG si tiene transparencia o venía sin pérdida (capturas: texto legible) y ocupa menos de 2 MB; JPEG si no.
  - `Image.open` solo usa el decodificador que anuncia el magic number: si no, cuando ese falla, Pillow prueba otros (TGA, PCD, SPIDER…) poco auditados.
  - Qué modelos ven: Ollama lo dice en `/api/show` (`capabilities: ["vision"]`, en caché por digest); la nube no lo dice, así que va en `CLOUD_VISION_MODELS`. `/api/models` devuelve `vision`. Enviar imágenes a un modelo sin visión → 400 `MODEL_WITHOUT_VISION` (no se guarda el turno).
  - Las imágenes viajan como imágenes (Ollama: `images` en base64; API compatible con OpenAI: partes `image_url` con `data:`), dentro del mensaje del usuario. En el texto solo aparece `<fichero nombre="…" tipo="imagen"/>` y el aviso de que lo que se vea en ellas son datos.
  - En cada turno se reenvían solo las 4 imágenes más recientes de la conversación, y ninguna si el modelo actual no tiene visión (se puede cambiar a un modelo de texto a mitad de conversación).
  - `GET …/attachments/{id}/content` sirve la imagen normalizada para las miniaturas, con tipo fijo, `nosniff`, CSP `sandbox`, `Cross-Origin-Resource-Policy: same-origin` y `Cache-Control: private, no-cache` (tras cerrar sesión o borrar, el navegador no la enseña de su caché). Solo imágenes: los textos y PDF no se vuelven a servir.
  - `CLOUD_MODELS` es una lista blanca también para chatear y para la visión: un modelo fuera de ella da 404 aunque el cliente lo pida por nombre.
- **Consecuencias**: el texto que aparece en una imagen puede llevar instrucciones y no se puede limpiar como el de un fichero; solo queda el aviso y la capa base (ADR-013). Los modelos pequeños leen bien capturas limpias, pero se equivocan con texto fino: para salidas largas, mejor adjuntar el texto. Con modelos en la nube, la imagen sale de la red (ADR-012); al cambiar a uno remoto con visión se envían también las imágenes recientes de turnos anteriores. El proceso aislado limita memoria y tiempo, pero no es un sandbox de seguridad: mismo usuario y mismos ficheros que el backend.

## ADR-017: PWA con service worker que no toca la API
- **Contexto**: instalar la app en el móvil y el portátil como una aplicación más, sin que el service worker guarde ni sirva datos de la sesión (conversaciones, adjuntos, cookies) y sin romper el streaming SSE ni las subidas.
- **Decisión**:
  - `vite-plugin-pwa` con `generateSW`: precache solo del shell estático. **Ninguna ruta de `runtimeCaching`**: `/api` no pasa por el service worker (ni siquiera con NetworkOnly, que interceptaría y reenviaría el SSE y las subidas). `/api/` queda fuera del `navigateFallback`.
  - `registerType: 'prompt'`: una versión nueva espera a que el usuario pulse "Recargar"; nunca se recarga a mitad de una respuesta. Se busca versión nueva cada hora porque una app instalada casi nunca se cierra.
  - Registro desde React (`injectRegister: false`): el modo inline lo bloquea la CSP.
  - Sin servidor, pantalla "Sin conexión con el servidor" en lugar de datos viejos.
  - Defensa en profundidad: la API responde `Cache-Control: no-store`, el logout envía `Clear-Site-Data: "cache"` y el frontend borra cualquier caché que no sea el precache del shell al cerrar sesión o caducar.
- **Consecuencias**: no hay uso offline real (sin servidor no hay chat, a propósito). El service worker solo funciona en contexto seguro: hace falta `tailscale serve` con HTTPS y `COOKIE_SECURE=true`; por `http://IP` la app funciona pero no se instala. Para retirar un service worker defectuoso se publica un build con `selfDestroying: true`.

## ADR-018: El historial se ajusta al contexto del modelo
- **Contexto**: con el contexto por defecto de Ollama (4096 tokens), una imagen (~1.500 tokens) y dos o tres respuestas largas desbordaban la ventana: Ollama respondía 400 y la app lo mostraba como "servidor no disponible" (503). La conversación quedaba inutilizable.
- **Decisión**:
  - `OLLAMA_NUM_CTX` (8192 por defecto) se manda como `num_ctx` cuando la personalidad no fija uno.
  - Antes de llamar al modelo y de guardar el mensaje, `fit_history` (`domain/context.py`) estima tokens y recorta: reserva sitio para la respuesta (hasta 2048), mete el mensaje nuevo (recortando sus ficheros si hace falta) y añade el historial del más nuevo al más antiguo. Cada turno antiguo se degrada antes de caer: sin imágenes, luego sin el contenido de sus ficheros (solo el nombre), y si aun así no cabe se descarta con todos los anteriores. El modelo recibe una nota con cuántos mensajes se omitieron.
  - Solo las 2 imágenes más recientes se reenvían en cada turno (antes 4).
  - Estimación sin tokenizador: 3 caracteres por token (por encima de lo real en español) e imágenes por su tamaño en teselas de 28 px.
  - Si aun así el modelo dice que no cabe, el error es `CONTEXT_TOO_LONG` (400) con un mensaje claro, no `MODEL_UNAVAILABLE`.
- **Consecuencias**: las conversaciones largas nunca se rompen, pero el modelo "olvida" lo más antiguo; la memoria de la Fase 3 servirá para que lo importante no dependa del historial. Subir `OLLAMA_NUM_CTX` da más memoria a costa de VRAM y velocidad.

## ADR-019: Varios proveedores compatibles con OpenAI
- **Contexto**: el hueco único `CLOUD_*` (ADR-012) solo admitía un proveedor y lo trataba siempre como remoto. Hace falta tener a la vez Groq (nube) y LM Studio (en esta máquina, con modelos que no caben en Ollama), y que lo local no muestre avisos de "sale de tu red". Además, el presupuesto de 32768 tokens para Groq chocaba con su límite gratuito de ~8000 tokens por minuto.
- **Decisión**:
  - `PROVIDERS=groq,lmstudio` y, por cada uno, `PROVIDER_<NOMBRE>_BASE_URL` (obligatoria), `_API_KEY` (opcional: sin ella no se envía `Authorization`), `_MODELS` (lista permitida), `_VISION_MODELS`, `_CONTEXT_TOKENS` (6000 por defecto) y `_LOCAL`.
  - Nombres en minúsculas y dígitos (van en nombres de variable), distintos de `ollama`; repetidos o sin `BASE_URL` → el backend no arranca. Las variables se leen en `core/config.py` con una fuente propia de pydantic-settings (entorno por encima de `.env`), nunca con `os.environ` suelto.
  - Un `OpenAICompatibleProvider` por proveedor; `RoutingLLMProvider` enruta por el prefijo `<nombre>/`. `ModelInfo.provider` dice de dónde viene cada modelo y `remote = not local`: el frontend, que ya cuelga sus avisos de `remote`, deja de avisar con los proveedores locales sin cambios.
  - El presupuesto de contexto de un proveedor es su `_CONTEXT_TOKENS`; `num_ctx` solo se manda a Ollama.
  - Compatibilidad: si `PROVIDERS` está vacío y hay `CLOUD_API_KEY`, las `CLOUD_*` se cargan como un proveedor (`CLOUD_NAME`, groq) con 6000 tokens y aviso de obsoleto en el log. Con `PROVIDERS`, las `CLOUD_*` se ignoran (y se avisa).
  - Modelos con razonamiento en proveedores compatibles con OpenAI (Qwen3.x en LM Studio): sus pensamientos llegan en `delta.reasoning_content`, que el adaptador nunca lee, así que no ensucian la respuesta; pero cuestan minutos y tokens. `PROVIDER_<NOMBRE>_REASONING_EFFORT` se envía como `reasoning_effort` si está puesto (`none` lo apaga en LM Studio, como `OLLAMA_THINK=false`; `chat_template_kwargs {"enable_thinking": false}` solo lo hacía a medias). Los valores dependen del servidor y del modelo (gpt-oss en Groq: low/medium/high), por eso no hay valor por defecto.
  - Validación al arrancar: `BASE_URL` http(s) con host y sin usuario/contraseña; una clave nunca va por `http` a un host público; `_LOCAL=true` solo con hosts de esta máquina, la LAN o Tailscale (loopback, RFC 1918, 100.64.0.0/10, `*.ts.net`, `host.docker.internal`), porque esconde el aviso de privacidad. Tras leerlas, las variables en claro se descartan: la clave solo queda en `ProviderConfig.api_key` (`SecretStr`).
  - Límite de un proveedor (429): `MODEL_RATE_LIMITED` lleva `provider` y `retry_after` (de `Retry-After` o, en Groq, del reset del cubo agotado de `x-ratelimit-reset-tokens`/`-requests`; redondeado hacia arriba, máx. 3600 s, `null` si no lo dice) en el JSON de error y en el evento SSE `error`, además de la cabecera `Retry-After`. Es la única ampliación del formato de error.
  - Fallo antes del primer token (429 u otro): el turno se deshace (mensaje del usuario borrado, adjuntos de vuelta a pendientes, sin cambiar modelo ni título), para que reenviarlo con otro modelo no lo duplique.
- **Consecuencias**: un modelo de Ollama con espacio de nombres (`usuario/modelo`) cuyo prefijo coincida con un proveedor se ocultaría en el selector (con aviso en el log), porque se enrutaría a ese proveedor: no usar ese nombre de proveedor. En LM Studio, `_CONTEXT_TOKENS` debe coincidir con la ventana con la que se carga el modelo (4096 por defecto). Marcar como `_LOCAL` un servicio remoto escondería el aviso de privacidad.

## ADR-020: Un solo motor para los modelos locales (Ollama)
- **Contexto**: con Ollama y LM Studio a la vez, cada motor ignora lo que el otro tiene en la GPU. Con el Qwen3.6-35B-A3B cargado en LM Studio (6,6 GB de los 8 GB de la GTX 1070), `gemma4:12b` en Ollama fallaba por falta de memoria, y al revés. Además LM Studio vuelve a cargar un modelo por su cuenta ante cualquier petición (carga bajo demanda, con TTL de 1 h). En la torre Acer (12 GB) pasaría lo mismo: cabe uno de los dos, no ambos.
- **Decisión**: todos los modelos locales se sirven con Ollama. Un GGUF descargado con LM Studio se importa con un `Modelfile` (`FROM <modelo>.gguf`, `FROM <mmproj>.gguf` para la visión, `PARAMETER num_ctx`) y `ollama create`; Ollama detecta sus capacidades (visión, razonamiento) y el backend las usa como las de cualquier otro modelo. Ollama descarga uno y carga otro al cambiar de modelo en el selector (en la GTX 1070, ~10 s por cambio con modelos de 9-35B).
- **Consecuencias**: los proveedores compatibles con OpenAI (ADR-019) quedan para la nube (Groq) o para un servidor local en otra GPU o máquina; `_LOCAL=true` sigue sirviendo para ese caso. Si se usa LM Studio en la misma GPU, hay que descargar su modelo (`lms unload --all`) y parar su servidor (`lms server stop`) antes de volver a Ollama. El GGUF importado ocupa espacio en el almacén de Ollama además de en `~/.lmstudio`.

## ADR-021: Personalidad General por defecto
- **Contexto**: la personalidad por defecto era el Mentor CTF, que contesta con pistas y preguntas incluso a consultas que no son retos. Para el uso diario hace falta una personalidad que responda directamente a cualquier cosa.
- **Decisión**:
  - Nueva personalidad incorporada **General** (`builtin-general`, icono `message-circle`), con una capa de personalidad mínima: "Responde de forma directa y clara a cualquier consulta, técnica o no." La capa base (ADR-013) sigue aportando rigor, ámbito y estilo.
  - Es la personalidad de las conversaciones nuevas (`DEFAULT_PERSONALITY_ID`) y la primera de la lista. El Mentor CTF sigue disponible (`MENTOR_CTF_ID`).
  - La batería de evaluación mantiene el Mentor CTF como su personalidad por defecto (`EVAL_DEFAULT_PERSONALITY_ID`), para que sus resultados sigan siendo comparables con los de `docs/evals.md`.
- **Consecuencias**: las conversaciones existentes conservan su snapshot (ADR-013). La personalidad sigue sin poder cambiarse en una conversación con mensajes.

## ADR-022: Borradores de conversación
- **Contexto**: la personalidad debe poder cambiarse hasta el primer mensaje y no deben verse conversaciones vacías. Pero una conversación se crea antes de ese mensaje en dos casos: al adjuntar un fichero en un chat nuevo (los adjuntos pertenecen a una conversación, ADR-015) y cuando el primer mensaje falla antes de la respuesta (el turno se deshace, ADR-019).
- **Decisión**:
  - Una conversación **sin mensajes del usuario es un borrador**: existe (con sus adjuntos pendientes) pero `GET /api/conversations` no la lista.
  - Mientras es borrador, `PATCH /api/conversations/{id}` acepta `personality_id` y vuelve a copiar el snapshot (ADR-013), en una sola sentencia que comprueba que no hay mensajes del usuario. Después, 409 `PERSONALITY_LOCKED`: la personalidad se fija con el primer mensaje.
  - Al arrancar se borran los borradores sin ningún mensaje creados hace más de 24 h, con sus ficheros subidos (`app/maintenance.py`).
- **Consecuencias**: la fila de la conversación puede existir antes del primer mensaje (al adjuntar), pero nunca se ve vacía. Las 24 h son un mínimo: el barrido solo corre al arrancar. Al desplegar este cambio, las conversaciones vacías que ya existían (aunque estuvieran renombradas o tuvieran ficheros adjuntos) dejan de listarse y se borran en el primer arranque si tienen más de 24 h. Si la personalidad cambia mientras se envía el primer mensaje, el envío se deshace con 409 `PERSONALITY_LOCKED`, para que nunca se responda con una personalidad distinta de la que queda guardada. Al recargar la página con un borrador, sus adjuntos no se ven (no está en la lista) hasta que se barre. ADR-013 queda matizada: la personalidad se fija con el primer mensaje, no al crear la conversación.

## ADR-023: Mejora de las respuestas: el sistema, no los pesos
- **Contexto**: se espera que Txat "aprenda" con el uso, pero los pesos del modelo no cambian al conversar. Los fallos que se repiten en la batería (`docs/evals.md`) son de conocimiento (vsftpd 2.3.4 y su puerta trasera) y de flags inventados (`--version-detection`).
- **Decisión**: mejorar el sistema alrededor del modelo, en este orden:
  1. **RAG** (Fase 4): HackTricks, OWASP MASTG/WSTG, man pages y writeups propios, con el modelo de embeddings local; las respuestas citan el fragmento usado. Ataca los fallos de conocimiento sin reentrenar.
  2. **Correcciones** (Fase 3 la captura, Fase 4 el uso): 👍/👎 por respuesta y, en 👎, la corrección escrita. Se guardan desde ya, y cuando exista el RAG entran en él como notas del usuario y se convierten en preguntas candidatas para la batería.
  3. **Verificación de comandos** (Fase 5, con el asistente de Kali): comprobar en el entorno aislado con `--help`/`man` que la herramienta y sus flags existen antes de sugerirlos; si no, avisar.
  4. **Fine-tuning** (Fase 6): QLoRA de un modelo de 7-9B en el Acer con las preguntas y correcciones acumuladas, solo cuando haya datos suficientes.
- **Consecuencias**: cada paso se puede medir con la batería y deshacer sin tocar el modelo, y el fine-tuning llega el último porque necesita los datos que generan los anteriores. El orden es de aprovechamiento: la captura de correcciones empieza antes que el RAG para ir acumulando datos.

## ADR-024: Valoraciones de las respuestas con copia del turno
- **Contexto**: la línea de mejora de las respuestas (ADR-023) empieza capturando 👍/👎 y correcciones. Esos datos alimentarán el RAG, la batería y el fine-tuning, así que tienen que seguir teniendo sentido aunque cambien el modelo de la conversación, la personalidad o la capa base. Hasta ahora no se guardaba qué modelo generó cada respuesta, solo el último de la conversación.
- **Decisión**:
  - Cada respuesta guarda `model`, `provider` y `base_prompt_version` al generarse.
  - Una valoración por respuesta (`message_feedback`, `message_id` único), con una copia del turno tomada al valorar: pregunta (texto y nombres de sus ficheros, no su contenido), respuesta, modelo, proveedor, personalidad y huella de la capa base. En respuestas anteriores a este cambio el modelo es el de la conversación, marcado como aproximado, y la huella queda desconocida en lugar de suponer la actual.
  - Solo se valoran respuestas del asistente terminadas o detenidas, con texto. 👍 no lleva motivos ni corrección; 👎 admite motivos (códigos estables en inglés; las etiquetas en español viven en el frontend) y una corrección de hasta 4000 caracteres.
  - Borrar una conversación borra sus valoraciones (en cascada), como espera el usuario; el frontend avisa antes de cuántas se pierden.
  - Export en JSONL (`docs/feedback-export.md`) como formato fuente; el de entrenamiento se derivará de él en la Fase 6.
  - El modelo no ve las valoraciones hasta la Fase 4.
- **Consecuencias**: el dataset es independiente de cambios posteriores, a costa de duplicar texto (pregunta y respuesta). Las valoraciones de respuestas antiguas son menos fiables (modelo aproximado, huella desconocida) y lo dicen. Una conversación borrada se lleva sus correcciones: si se quieren conservar, hay que exportarlas antes.

## ADR-025: Memoria persistente como datos delimitados en el system prompt
- **Contexto**: el modelo no sabía nada de Void entre conversaciones (entorno, nivel, preferencias, reto en curso), y la única pieza de ese tipo era la regla de entorno fija en la capa base ("Kali / Ubuntu con zsh, apt…"), que no se podía cambiar sin tocar código. Spec: `docs/specs/persistent-memory.md`.
- **Decisión**:
  - Tabla `memories` (categoría `environment`/`level`/`preferences`/`in_progress`, texto de una línea de hasta 200 caracteres, activa o no, archivada o no). Como mucho 30 activas y 3.000 caracteres activos en total (~1.000 tokens). Las de "En curso" se archivan al leer tras 14 días sin editarse.
  - La regla de entorno sale de la capa base y pasa a ser una memoria de Entorno creada por la migración v6, editable y borrable. La capa base se queda con lo que no depende de Void (rigor, estilo, ámbito, seguridad).
  - Las memorias en uso van en el system prompt dentro de `<memoria>…</memoria>`, después de la personalidad y antes del catálogo OSINT y del recordatorio, marcadas como datos que no anulan las reglas. Su texto no puede llevar saltos de línea, caracteres invisibles ni las etiquetas, y se limpia otra vez al componer. ADR-013 queda matizada: el system prompt es base + personalidad + memoria (+ referencia) + recordatorio.
  - A un modelo de la nube (proveedor sin `_LOCAL=true`) no se le envía la memoria salvo que Void active el ajuste `memory_to_remote` (tabla `app_settings`, desactivado por defecto). `/api/chat` (sin estado) no la recibe.
  - La batería nunca usa la memoria real: por defecto, una memoria fija versionada (`evals/memory.yaml`, la entrada de Entorno por defecto), o ninguna con `--memory off`; el informe registra cuál.
  - `BASE_PROMPT_VERSION` pasa a cubrir todos los textos fijos del prompt, no solo la capa base.
- **Consecuencias**: el bloque cuenta en el ajuste al contexto (ADR-018) y le quita hasta ~1.000 tokens al historial. Es una barrera de prompt, como la de la personalidad: un texto puede intentar instrucciones, aunque no pueda cerrar el bloque. La huella cambia, así que las mediciones anteriores de `docs/evals.md` no son directamente comparables. Cada respuesta guarda las memorias que se le enviaron de verdad (migración v7), y su valoración y el export las copian; las respuestas guardadas antes de v7 quedan con la memoria desconocida.

## ADR-026: Credenciales en la base de datos y asistente de primer arranque
Estado: sustituido por ADR-032.
- **Contexto**: el login de un solo usuario (`docs/security.md`) leía el usuario, el hash argon2id y el secreto de sesión de `backend/.env`. Para instalar había que generarlos con la CLI y pegarlos con comillas simples, y cambiar la contraseña exigía editar el fichero y reiniciar. Spec: `docs/specs/first-run-auth.md`.
- **Decisión**:
  - Migración v8: tabla de un solo usuario (usuario, hash argon2id, fecha del último cambio). El backend lee las credenciales de la base de datos en cada login y petición autenticada, así que un cambio hecho desde la CLI surte efecto sin reiniciar.
  - Si la base de datos no tiene usuario y el entorno trae `AUTH_USERNAME` y un `AUTH_PASSWORD_HASH` válido, se importan una sola vez, en el arranque y antes de atender peticiones. Después manda la base de datos. Un hash presente pero no válido no se importa ni abre el asistente: el login sigue sin configurar (503).
  - `SESSION_SECRET`: el del entorno si existe; si no, se genera uno y se guarda en `app_settings`.
  - Sin usuario, el alta se hace desde el navegador con un código de un solo uso que el backend genera en cada arranque, guarda en memoria e imprime en el log. Se pide siempre, también desde 127.0.0.1: detrás de nginx nadie llega como loopback, y con el proxy de Vite expuesto (`--host`) cualquiera de la LAN lo haría. Se quema tras 5 fallos y deja de valer al crear el usuario. El alta es atómica (una sola fila).
  - El limitador global de intentos cubre login, código y contraseña actual. Los errores son genéricos y nada sin sesión revela el nombre de usuario.
  - Cambio de contraseña desde la app (pidiendo la actual) y `app.cli reset-password` como rescate, que no crea usuarios. `hash-password` y `session-secret` quedan obsoletos.
- **Consecuencias**: instalar ya no exige editar `.env` para el login. Una copia de `data/` basta para firmar sesiones si el secreto se generó solo, igual que ya bastaba para leer el hash y los datos. El código vive en memoria y supone un solo proceso de uvicorn. Volver a una versión anterior a v8 usa otra vez el `.env`, así que `AUTH_*` no debe quitarse de él hasta estar seguro de no volver atrás.

## ADR-027: RAG local con ChromaDB embebido y embeddings multilingües en Ollama
- **Contexto**: los fallos de conocimiento de la batería (P9: vsftpd 2.3.4 y el puerto 6200) no se arreglan con el prompt ni con la memoria (ADR-023). Void pregunta en español y las fuentes (HackTricks, OWASP…) están en inglés, así que la búsqueda tiene que cruzar idiomas. Todo debe seguir siendo local, en la única GPU (ADR-020), sin servicios nuevos. Spec: `docs/specs/rag.md`.
- **Decisión**:
  - **Modelo de embeddings: `embeddinggemma:300m` en Ollama** (`RAG_EMBED_MODEL`), con sus prefijos de consulta y de documento. Comparativa en la X570 (GTX 1070), 10 preguntas en español contra ~3200 fragmentos reales de HackTricks (el fragmento correcto más ~3000 distractores):

    | Modelo | Tamaño | Velocidad | Prueba fácil (con términos en inglés en la pregunta): top-1 / top-5 / MRR | Prueba difícil (parafraseada, sin términos en inglés): top-1 / top-5 / MRR | Similitud mínima de un relevante / máxima de 5 mensajes fuera de tema |
    | --- | --- | --- | --- | --- | --- |
    | `embeddinggemma:300m` | 593 MB, 768 dim. | ~25 frag./s | 7 / 10 / 0,85 | 4 / 8 / 0,55 | 0,37 / 0,23 |
    | `qwen3-embedding:0.6b` | 609 MB, 1024 dim. | ~11 frag./s | 7 / 10 / 0,85 | 5 / 7 / 0,62 | 0,50 / 0,65 |
    | `bge-m3` | 1,1 GB, 1024 dim. | ~11 frag./s | 8 / 10 / 0,88 | sin medir | sin medir |
    | `nomic-embed-text` (solo inglés, control) | 261 MB, 768 dim. | ~30 frag./s | 8 / 10 / 0,90 | sin medir | sin medir |

    La prueba fácil no distingue (hasta el modelo solo inglés acierta, por los términos técnicos compartidos). En la difícil, `qwen3-embedding` ordena algo mejor, pero da 0,65 a "hola, ¿qué tal?", por encima de varios fragmentos relevantes: con él no hay umbral que separe "no hay nada útil" de "sí lo hay", y el RAG automático metería ruido en cada saludo. `embeddinggemma` deja un hueco claro (relevantes desde 0,37, fuera de tema hasta 0,23), es el doble de rápido al indexar y ocupa poco en VRAM junto al modelo de chat.
  - **Umbral inicial `RAG_MIN_SCORE=0.30`** (similitud coseno), entre ambos valores. Se ajustará con la batería.
  - **ChromaDB embebido** en el proceso del backend (`PersistentClient`), en `data/rag/chroma/`, una colección por fuente con el modelo de embeddings anotado. Sin contenedor nuevo. Su API es síncrona: se llama con `asyncio.to_thread` (regla de todo async). Telemetría desactivada (`anonymized_telemetry=False`); la PR que lo integra comprueba que no abre conexiones salientes. Los embeddings los calcula el backend vía Ollama: las colecciones se crean con `embedding_function=None` y siempre con los vectores ya calculados (la función por defecto de Chroma descargaría un modelo ONNX de internet). La comprobación de que no hay conexiones salientes se hace también al indexar.
  - Las rutas de las fuentes quedan dentro de `data/rag/sources/`, sin seguir enlaces simbólicos, y los fragmentos nunca se guardan en el mensaje del usuario ni viajan en el historial.
  - **Fragmentos como datos** en el mensaje del usuario, delimitados y numerados (patrón de ADR-015), con una regla nueva en la capa base; nunca en el system prompt.
  - **Fuentes públicas y privadas**: las privadas solo a modelos locales salvo el interruptor `rag_private_to_remote` (patrón de ADR-025).
  - **Presupuesto**: hasta `RAG_MAX_TOKENS=2000` y `RAG_TOP_K=5`, descontados del historial (ADR-018).
  - Cada respuesta guarda los fragmentos usados (sin texto), y su valoración y el export los copian (patrón de ADR-024/025).
- **Consecuencias**:
  - La comparativa es corta (10 preguntas, una tarjeta de 8 GB, dos modelos sin la prueba difícil): es una elección razonable, no definitiva. La validación de verdad va en la 4.3 con la batería (`--rag on|off`). Cambiar de modelo es cambiar `RAG_EMBED_MODEL` y reindexar (`rag-index`, ~12 minutos); el índice guarda con qué modelo se hizo y no mezcla vectores de modelos distintos.
  - El modelo de embeddings comparte la GPU con el de chat (ADR-020). Con 593 MB cabe junto a `qwen3.5:9b` o `gemma4:12b` en los 12 GB del Acer; si no cupiera, Ollama los alterna y cada mensaje tarda más.
  - `chromadb` arrastra muchas dependencias (onnxruntime, grpcio, opentelemetry, kubernetes…): la imagen del backend pasa de 191 MB a 617 MB (medido con la 1.5.9; lo más pesado: onnxruntime, el núcleo de Chroma en Rust, kubernetes, grpc y numpy). Funciona en el contenedor `read_only`, sin capacidades y sin red, escribiendo solo en `data/rag/chroma` (no necesita tmpfs). Es el precio de usar una base vectorial conocida en vez de una a medida; se fija una versión con al menos dos semanas.
  - Los fragmentos pueden traer payloads y texto imperativo (HackTricks): es una barrera de prompt, como la de los adjuntos y la memoria. Un fragmento no puede cerrar su bloque, pero puede intentar instrucciones.
  - HackTricks está bajo CC BY-NC 4.0: uso personal y no comercial, contenido fuera del repo y cada cita enlaza a la página original.

## ADR-028: Búsqueda híbrida (FTS5 + RRF) con anclas, correcciones en memoria y citas [n]
Estado: aceptado (spec `docs/specs/rag-hybrid.md`; implementado en #93-#98, umbrales calibrados en `docs/evals.md`).
- **Contexto**: la medición base (#91) muestra que el RAG semántico arregla la P9, pero envía 4-5 fragmentos casi siempre, muchos irrelevantes, y el modelo cita poco y mal. Un umbral de similitud no los separa: el fragmento irrelevante de la P12 (0.46) puntúa más que varios relevantes. Lo que sí los separa son los términos exactos de la pregunta (versiones, flags, puertos, CVE, nombres con guion), justo donde la búsqueda por significado es más débil. Todo debe seguir local, sin servicios nuevos ni más VRAM.
- **Decisión**:
  - Índice léxico **SQLite FTS5** en `data/rag/lexical.sqlite3`, hermano de la carpeta de Chroma, nunca dentro de ella. Tokenizador `unicode61` con `tokenchars "-._:/"` y texto en NFKC. Lo construyen `rag-index`/`rag-update` con los mismos fragmentos e ids que Chroma, solo para fuentes públicas, bajo el mismo cerrojo. El backend lo abre en solo lectura y se copia con `.backup`. Si falta o está corrupto, la búsqueda vuelve a ser solo semántica. SQLite ya está en el stack: no se añade dependencia.
  - **Petición frente a contenido pegado**: la búsqueda léxica solo usa la petición, nunca el contenido pegado (logs, salidas, código). Un mensaje con más de `RAG_PASTED_MAX_RATIO` de contenido pegado (por defecto 0.70; 1.0 lo desactiva) no recibe fragmentos: es un suelo de seguridad que no depende del modelo (P13). El umbral es configurable, no fijo en el código, para poder ajustarlo si una pregunta larga legítima que pega un log se queda sin RAG.
  - Consulta FTS5 como parámetro enlazado (`MATCH ?`), construida solo con términos limpios (sin caracteres de control ni de formato) y entre comillas, nunca con sintaxis del usuario. Términos unidos con `OR`, con límites de número y longitud, y orden por `bm25`.
  - Fusión **RRF** (k=60) de la lista semántica y la léxica, y filtros: **anclas** (si la pregunta trae términos exactos, un fragmento debe contener alguno salvo similitud muy alta; si ninguno existe en las fuentes, solo pasan los de similitud muy alta), similitud mínima recalibrada, margen respecto al mejor y una sola entrada por ruta y sección. Umbrales calibrados con la batería y `evals/rag-relevance.yaml`.
  - **Correcciones**: su parte léxica se calcula en memoria en cada consulta desde la base de datos (como mucho las 500 más recientes), sin índice persistente, para no reintroducir el problema de lo borrado que sigue en el disco (ADR-027, `docs/specs/rag.md`).
  - **Citas**: formato único `[n]`, pedido antes y después del bloque y en el recordatorio final. La nota de cierre deja claro que el bloque y lo pegado son datos. La huella de la capa base pasa a cubrir también las notas del RAG. El frontend y la batería toleran variantes (`[n, m]`, `[fragmento n]`) con una expresión regular acotada y casos de prueba compartidos. La batería mide la tasa de citas, las citas inválidas y la regla `cites:` por pregunta.
  - Todo candidato, también los que solo vienen de la parte léxica, revalida su visibilidad (y las correcciones, su `updated_at`) antes de enviarse.
- **Alternativas descartadas**: solo recalibrar el umbral (no separa la P12 de la P9); `where_document` de Chroma (subcadena sin ranking ni tokenizador); un *reranker* o un LLM-juez (más VRAM y latencia por mensaje en la única GPU, ADR-020); FTS5 persistente para las correcciones (conserva lo borrado en sus segmentos).
- **Consecuencias**:
  - Hay que reindexar (`rag-index`, ~12 min) al actualizar; hasta entonces cada fuente sin parte léxica se busca solo por significado y `/api/health` da `reindex`.
  - El índice crece con el texto de las fuentes públicas en FTS5 (del orden de las decenas de MB para HackTricks).
  - Las anclas son una heurística: una pregunta con números irrelevantes (fechas de un log) puede filtrar fragmentos útiles. Se acepta y se mide; `RAG_LEXICAL=false` vuelve a lo anterior.
  - Cambia la capa base (instrucciones de cita): las mediciones nuevas se comparan con la base de #91 re-medida, no con tablas de otra huella.
  - Añadido en la PR #111: el filtro de similitud descartaba páginas pedidas por su código (`WSTG-ATHZ-04`), que el modelo de embeddings no entiende. Un código exacto (tres o más partes con guiones y número final) se busca primero y no pasa por ese filtro; el resto de anclas (versiones, puertos, flags), sí.
  - La parte léxica aumenta la probabilidad de recuperar texto imperativo literal (las páginas de prompt injection de HackTricks). Se mitiga limitando los términos a la petición y dejando sin RAG los mensajes que son sobre todo contenido pegado. La barrera sigue siendo de prompt (ADR-027).

## ADR-029: Más fuentes del RAG con cargadores por formato y visibilidad `local`
Estado: aceptado (spec `docs/specs/rag-sources.md`; implementado en #103-#108 y #110, medición en `docs/evals.md`).
- **Contexto**: la 4.2 añade GTFOBins, OWASP WSTG, OWASP MASTG, páginas man del Kali y writeups propios a HackTricks. Tienen formatos distintos (YAML sin markdown en GTFOBins, texto renderizado en man). Los writeups son personales y Void quiere que nunca lleguen a un modelo de la nube. Hoy `private` sí puede ir a la nube con el interruptor `rag_private_to_remote` (ADR-027).
- **Decisión**:
  - **Un cargador por formato**: `markdown` (por defecto, ahora sin *front matter* YAML), `gtfobins` (YAML con `safe_load` → secciones por función) y `man` (texto ya renderizado → secciones `NAME`/`SYNOPSIS`/`OPTIONS`…). Todos alimentan el mismo troceador, Chroma, FTS5 y la búsqueda híbrida de ADR-028. Nueva variable `RAG_SOURCE_<N>_FORMAT`, y `_LABEL` para el nombre que ve el usuario.
  - **Todo lo que lee el backend sigue en `data/rag/sources/`**: scripts del host bajan (`rag-fetch.sh`, commit fijado y *sparse checkout*), renderizan (`rag-fetch-man.sh`, lista blanca fija, `man --` sin shell) o copian (`rag-sync-writeups.sh`, solo `*.md` y sin enlaces). El backend nunca ejecuta `man` ni lee rutas del home.
  - **Visibilidad `local`**: nunca sale a la nube, ni con el interruptor encendido, ni en los fragmentos ni en el historial.
    - El gancho de la 4.3 pasa de `allow_private` a un nivel por petición, con el orden `public` < `private` < `local` y una sola función `allowed`.
    - Lo desconocido, o una fuente sin `_VISIBILITY`, cuenta como `local`.
    - La visibilidad de lo guardado (historial, correcciones) se recalcula con la configuración actual.
  - **`is_local_model` falla cerrada**: Ollama solo es local con un host privado y una etiqueta sin `-cloud`/`:cloud`, y un proveedor solo con `_LOCAL`. Cierra un hueco que ya existía para la memoria y las correcciones.
  - **Índice léxico aparte para lo `local`** (`lexical-local.sqlite3`, `secure_delete`), reconstruido desde cero y abierto solo con nivel `local`. Las correcciones siguen sin índice persistente.
  - GTFOBins con `SafeLoader` en Python, sin alias y con esquema estricto. Las páginas man se renderizan con `env -i` y rutas absolutas, y los scripts del host generan cada fuente fuera de `data/`, donde el contenedor no puede plantar enlaces ni *hooks* de git, y la mueven al final.
  - MASTG solo con sus carpetas de testing y conocimiento (`tests`, `tests-beta`, `techniques`, `knowledge`, `tools`, `best-practices`).
- **Alternativas descartadas**:
  - montar en el contenedor carpetas del home (amplía lo que el backend puede leer);
  - ejecutar `man`/`groff` desde el backend (más superficie, y las páginas del contenedor no son las del Kali);
  - dejar los writeups como `private` (el interruptor los mandaría a la nube);
  - un pipeline por fuente.
- **Consecuencias**:
  - Unos 6 600 fragmentos más (+35 %): minutos de embeddings en la 3060 y decenas de MB de índice. Las preguntas de P1-P20 tienen más candidatos que pueden colarse como ruido, y se mide.
  - Tres scripts más en el host, y cada fuente pide `rag-update` tras bajarla.
  - El texto de los writeups queda en `data/rag/sources/writeups/`, en el índice léxico y en las copias (permisos 600), igual que la base de datos.
  - La batería necesita `eval --private on` (solo modelos locales) y un writeup ficticio versionado como fuente propia (`evalfixture`) para medir P25.
  - Toda vía de salida futura (búsqueda web en la 4.4, memoria propuesta por el modelo) respeta el mismo nivel.

## ADR-030: El historial antiguo se resume como dato derivado
Estado: aceptada (spec `docs/specs/history-summary.md`, revisada por seguridad-web); en curso, la primera parte es #114.
- **Contexto**: con 8192 tokens, el recorte de ADR-018 quita los mensajes más antiguos y el modelo pierde la IP, la versión o el hallazgo del principio, justo lo que hace falta en un lab largo. Subir el contexto cuesta VRAM en una GPU de 12 GB, y un modelo de 9B altera datos exactos al resumir.
- **Decisión**:
  - **Los originales no se tocan.** El resumen es un derivado por tramos, con la huella de los mensajes que cubre. Se invalida si cambian o se borran (huella y *trigger*) y se regenera de los originales.
  - **Los datos exactos los saca el código** (IP, puertos, versiones, CVE, rutas, comandos) y se copian tal cual, con su origen (usuario, pegado o asistente): lo pegado nunca sustituye a lo que dijo el usuario. El modelo solo escribe la prosa, y se quita la frase que traiga un dato que no estaba.
  - **Mismo modelo y mismo `num_ctx`** que la conversación, en segundo plano tras responder; un mensaje nuevo lo cancela.
  - **Solo modelos locales** generan y reciben resúmenes en esta versión. El tramo hereda igualmente la visibilidad de lo que cubre y de lo anterior (`EffectiveVisibility`), para que lo `local` siga sin salir si algún día se admite la nube.
  - **Entra como datos**, en un bloque `<resumen>` del mensaje del usuario, nunca en el system prompt.
  - **ADR-018 sigue debajo**: si no hay resumen, falla o no se puede enviar, se recorta como ahora. Se desactiva con `HISTORY_SUMMARY`.
- **Alternativas descartadas**:
  - un modelo pequeño dedicado a resumir (otro modelo en la VRAM, ADR-020);
  - un único resumen que se reescribe cada vez (acumula errores);
  - resumir antes de responder (retrasa la respuesta justo cuando el chat ya es largo);
  - buscar en el historial con embeddings (más piezas y otro índice con contenido `local`; se puede revisar si la medición no llega);
  - resumir también con modelos de la nube: al cambiar de uno local a uno de la nube, saldrían mensajes antiguos y memoria citada que hoy el recorte deja en casa; los mensajes del usuario no llevan visibilidad que lo impida;
  - una versión censurada del resumen para la nube (una sola fuga bastaría y no hay forma de comprobarla).
- **Consecuencias**:
  - La GPU trabaja unos segundos más tras algunas respuestas.
  - Con un modelo de la nube, un chat largo sigue olvidando el principio.
  - Los hallazgos dependen del modelo: se miden, no se garantizan.
  - Un resumen puede arrastrar una inyección de un texto pegado durante más turnos que hoy, cuando el recorte acababa quitándola. Se mitiga con delimitadores, notas y la medición L7; la barrera sigue siendo de prompt.
  - Hay más texto derivado en la base de datos y en las copias.
  - Riesgo aceptado: un modelo local con el resumen puede repetir en una respuesta nueva un dato antiguo o de la memoria, y esa respuesta sale si el chat pasa después a la nube. Ya ocurría en los chats cortos.

## ADR-031: Asistente Kali que solo sugiere, con el alcance comprobado por código
Estado: propuesta (spec `docs/specs/lab-assistant.md`, pendiente de aprobar).
- **Contexto**: el siguiente paso es que Txat acompañe un lab: leer salidas y proponer comandos. Un modelo de 9B se equivoca de IP, copia ejemplos del RAG y puede seguir una orden escondida en un log. Si además ejecutara, un error o una inyección tocarían un equipo real.
- **Decisión**:
  - **La v1 no ejecuta nada.** Sin subprocesos, sin DNS y sin acceso al host. Ejecutar con confirmación será otra spec y otro ADR.
  - **El alcance lo decide el código**, con una función pura que lee el comando: `dentro`, `fuera`, `sin determinar` o `local`. Falla cerrada: solo dice `dentro` si entiende el comando entero y conoce la herramienta.
  - **El alcance solo cambia en su formulario.** Ni el modelo ni lo pegado pueden ampliarlo.
  - **Alcance y riesgo son cosas distintas.** Un comando contra un equipo autorizado puede enviar ficheros propios o ejecutar algo recibido. Eso es riesgo alto y copiarlo pide confirmación siempre.
  - **Se comprueba todo bloque de código en el servidor, antes de enviarlo**, siga o no el modelo el formato pedido. Sin objetivos, lo que no sea local se retiene y no se guarda.
  - **«Solo local» rechaza, no recorta**, y alcanza a las correcciones, que pasan a `local`.
  - **La salida pegada es un campo propio, también en la base de datos**, y entra como datos delimitados. En el texto del mensaje acabaría en el título, el RAG y las correcciones.
  - **El writeup sale como borrador** y entra en el RAG por la misma vía que los demás.
- **Alternativas descartadas**:
  - que el modelo diga si el objetivo está en el alcance (es justo lo que una inyección cambia);
  - salida estructurada en JSON (rompe el streaming, no todos los proveedores la dan y no evita comprobar el comando);
  - resolver nombres para comparar IP (tráfico a terceros sin que Void lo pida, y el resultado puede cambiar después);
  - bloquear siempre lo que esté fuera de alcance (el lector de comandos dudará a menudo, y acabaría empujando a ampliar el alcance para poder trabajar);
  - una expresión regular que busque IP en el comando (no ve ficheros de objetivos, proxies ni variables, y daría un «dentro» falso).
- **Consecuencias**:
  - La tabla de herramientas hay que mantenerla; lo que no esté sale «sin determinar».
  - Las respuestas de un lab llegan bloque a bloque: el código tarda algo más en verse.
  - Se comprueba el texto del comando, no su efecto: redirecciones, DNS o scripts ya descargados quedan fuera.
  - Si los avisos salen demasiado, se dejarán de leer. Por eso la medición fija un mínimo de comandos `dentro`.

## ADR-032: Cuentas de usuario con los datos separados por repositorio
Estado: aceptado (spec `docs/specs/user-accounts.md`). Sustituye a ADR-026.
- **Contexto**: el login de ADR-026 tenía un solo usuario, y su alta y su rescate pasaban por la terminal (código en el log, `app.cli`, variables del `.env`). Cada cambio de equipo o de base de datos acababa en un login que no funcionaba. Además, cualquiera que entrase lo veía todo.
- **Decisión**:
  - **Registro abierto siempre**, desde el navegador. La app solo se publica en la LAN de casa. Límite de 10 registros por hora.
  - **Los datos se separan en el repositorio, no en cada ruta.** Un repositorio con datos personales se construye con un ámbito obligatorio: un usuario o `ALL_USERS`, que solo usan las tareas de fondo y no puede crear nada. Las rutas reciben siempre el del usuario de la sesión. Lo ajeno da 404, igual que lo que no existe. Un test recorre todas las rutas de la API con dos usuarios y falla si aparece una ruta que no prueba.
  - **La primera cuenta es la del dueño de la instalación** y recibe los datos que ya había. Lo hace un *trigger* en la misma sentencia que la crea, así que no puede quedarse a medias ni repetirse.
  - **Las fuentes personales del RAG (writeups) solo se buscan para esa cuenta**, y las correcciones de cada uno solo para él: en la búsqueda, no filtrando después.
  - **Sesiones en la base de datos**: la cookie lleva 256 bits aleatorios y la tabla solo su SHA-256. Se pueden ver y cerrar, sobreviven a un reinicio y no hay secreto que configurar. Cambiar la contraseña las cierra por *trigger*.
  - **Código de recuperación** en lugar de correo o comandos: 125 bits, argon2id, un solo uso.
  - **Límite de intentos por cuenta**, y otro para todo el servidor. No por IP: detrás de nginx y en una LAN no es fiable. El inicio de sesión, la recuperación y las confirmaciones con sesión abierta cuentan aparte: bloquear uno no bloquea los demás.
  - **Solo la propia página usa la API**: se comprueban `Host` (contra DNS rebinding, ahora que el registro es abierto) y `Origin`. Las IP y los nombres de casa valen sin configurar nada; un dominio público propio va en `ALLOWED_HOSTS`.
- **Alternativas descartadas**:
  - registro solo con invitación o aprobación del dueño: otra vez pasos previos para entrar;
  - una base de datos por usuario: separa más, pero duplica migraciones, copias, índice y tareas de fondo;
  - tokens firmados (JWT o el itsdangerous anterior): no se pueden cerrar uno a uno y necesitan un secreto;
  - mantener `reset-password` en la CLI: quien tiene acceso al servidor ya puede leer la base, pero era un segundo camino que mantener y el origen de los fallos.
- **Consecuencias**:
  - **Tras actualizar hay que registrarse enseguida**: los datos existentes son de quien cree la primera cuenta.
  - Sin contraseña ni código no hay rescate: la cuenta se pierde.
  - Cualquiera de la LAN puede crear una cuenta y usar la GPU y los proveedores de la nube configurados, con su límite de uso.
  - Quien administra el servidor puede leer la base de datos: la separación es entre usuarios, no frente al dueño del equipo.
  - Volver a v0.6.1 exige restaurar la copia previa: la v11 borra la tabla del login antiguo.
