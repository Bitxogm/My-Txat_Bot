# Seguridad

## Exposición
- Despliegue previsto: una sola máquina con todo dentro. La app se usa desde la red de casa.
- Nada se expone a internet: sin port forwarding, sin túneles públicos, sin cambios en el router, en ningún caso.
- Solo el frontend se publica en `BIND_ADDR` (la IP de LAN para usarla desde casa; `127.0.0.1` por defecto). Nunca `0.0.0.0` sin decidirlo. El backend y Ollama (perfil `ollama`) se publican siempre en `127.0.0.1`: el navegador llega a la API por el nginx del frontend.
- Ollama (11434) y LM Studio (1234) no tienen autenticación: escuchan solo en `127.0.0.1` ("Serve on Local Network" de LM Studio desactivado).
  - El backend en Docker los alcanza por `host.docker.internal` (`extra_hosts` en el compose): Docker Desktop reenvía ese nombre al loopback del host. Consecuencia: cualquier contenedor de esta máquina puede llegar a los servicios del host en `127.0.0.1`; no ejecutar contenedores de terceros no confiables junto a ellos.
  - Con Docker Engine nativo (sin Docker Desktop) ese reenvío no existe: ligar LM Studio a la IP de `docker0` (`lms server start --bind 172.17.0.1`), **nunca a `0.0.0.0`**.
- Tailscale es opcional, a decidir al desplegar: solo para acceso desde fuera de casa o HTTPS fácil para instalar la PWA en el móvil. Si se usa, solo `tailscale serve`, nunca `tailscale funnel`.

## Autenticación
- Cuentas de usuario con registro abierto (ADR-032, `docs/specs/user-accounts.md`). Contraseña y código de recuperación en la tabla `users`, con argon2id. Nada del login va en `.env`.
- Datos por usuario: los repositorios con datos personales exigen un `Scope`, y las rutas solo reciben el del usuario de la sesión. Lo ajeno da 404. `tests/test_user_isolation.py` prueba cada ruta con dos usuarios y falla si aparece una que no conoce.
- RAG: las fuentes `private` y `local` (writeups) solo se buscan para la primera cuenta, y las correcciones de cada usuario solo para él (el filtro va en la propia búsqueda).
- Primera cuenta: es la del dueño y recibe los datos que ya había, en la misma sentencia que la crea. Hasta entonces esos datos no los ve nadie.
- Sesión: cookie `txat_session` con 256 bits aleatorios, `httpOnly`, `SameSite=Strict`, `Path=/api` y `Secure` con `COOKIE_SECURE=true` (HTTPS). En la base solo está su SHA-256: una copia de `data/` no sirve para entrar. Del navegador se guarda una etiqueta ("Firefox en Linux"), no la cabecera.
- Caducidad: `SESSION_TTL_HOURS` (72 h), y la cookie se va al cerrar el navegador; con "Recordarme", `SESSION_REMEMBER_DAYS` (30 días).
- Revocación: "Cerrar sesión" cierra la actual; en "Cuenta" se cierran las demás. Cambiar la contraseña o recuperar la cuenta las cierra todas menos la que lo hace, con un *trigger*. Una sesión solo se crea si la contraseña verificada sigue siendo la actual.
- Código de recuperación: 125 bits, un solo uso. Al usarlo sale otro; en "Cuenta" se crea uno nuevo con la contraseña. Sin contraseña ni código no hay rescate.
- Límite de intentos: `LOGIN_MAX_FAILURES` fallos por cuenta en `LOGIN_WINDOW_SECONDS` y diez veces más para todo el servidor → 429 con `Retry-After`. Inicio de sesión, recuperación y confirmaciones desde una sesión abierta llevan cuentas separadas. Cada intento se reserva antes de verificar, así que las peticiones en paralelo no se lo saltan, y argon2 se calcula de uno en uno (acota memoria y CPU). 10 registros por hora en todo el servidor, y 60 intentos con un nombre ocupado.
- Un usuario que no existe y una contraseña mal dan el mismo error y calculan un hash igual. El registro sí dice si un nombre está ocupado: es inevitable y está limitado.
- Usuarios comparados sin mayúsculas ni variantes Unicode (NFKC), para que nadie se registre como otro cambiando la forma de una letra.
- Rutas públicas: `/api/health`, `/api/auth/status` (solo `has_accounts`), `/api/auth/sign-up`, `/api/auth/sign-in` y `/api/auth/recover`. El resto exige sesión.
- CSRF: cookie `SameSite=Strict` y, en todo lo que cambia datos, `Origin` igual al `Host` (o en `CORS_ORIGINS`), con su puerto: una app en otro puerto del mismo equipo es same-site y su petición llevaría la cookie. Si no coincide, 403 `ORIGIN_NOT_ALLOWED`. nginx pasa `$http_host`: con `$host` se perdería el puerto.
- DNS rebinding: una web pública puede hacer que su dominio apunte a la IP de la LAN y registrarse desde el navegador de alguien de casa. La API solo responde si el `Host` es una IP, un nombre sin dominio público (`localhost`, `kali`, `kali.local`…), uno de Tailscale o uno de `ALLOWED_HOSTS`. Si no, 403 `HOST_NOT_ALLOWED`.
- Varias pestañas: la cookie es común, así que cada petición dice de qué usuario es la página (`X-Txat-User`). Si en otra pestaña entró otra cuenta, 409 `SESSION_USER_CHANGED` y la página pasa a la nueva, sin guardar nada en la cuenta equivocada.
- Espacio: `UPLOAD_USER_QUOTA_MB` de adjuntos por usuario (2 GB), comprobado al insertar. Como mucho 20 sesiones abiertas por usuario.
- `localStorage` solo guarda preferencias de interfaz (`txat-theme`, `txat-sidebar`): nunca tokens, sesión ni datos de las conversaciones.
- Frontend: el estado de sesión sale siempre de `/api/auth/me`; cualquier 401 vuelve a "Iniciar sesión". Si cerrar sesión falla por red o 5xx, la app sigue dentro y avisa (la cookie es httpOnly y no se puede borrar desde JS). Contraseñas y códigos se borran del formulario tras cada intento.
- Contraseñas, códigos, tokens y hashes nunca se escriben en el log (aiosqlite queda en WARNING aunque `LOG_LEVEL=DEBUG`, porque escribiría los parámetros SQL).
- `PRAGMA secure_delete`: lo que se borra se sobrescribe en el fichero. La migración v11 quita así el hash del login anterior. Las copias de seguridad de antes lo siguen teniendo.

### Riesgos aceptados
- **Registro abierto**: cualquiera que llegue a `BIND_ADDR` puede crear una cuenta y usar la GPU y los proveedores de la nube configurados. No ve los datos de nadie.
- **Primera cuenta**: tras actualizar desde v0.6.1 o anterior, quien se registre primero se queda con los datos. Registrarse nada más actualizar, o hacer ese arranque con `BIND_ADDR=127.0.0.1`.
- **Bloqueo por cuenta**: quien conozca un nombre de usuario puede mantener bloqueado su inicio de sesión mientras siga fallando, y con muchos fallos el de todos; lo mismo con la recuperación, si la ataca aparte. Las sesiones abiertas no se ven afectadas y pueden cambiar la contraseña.
- **Respuesta en curso**: cerrar una sesión no corta la respuesta que ya se estuviera generando en ella; termina y se guarda en su cuenta.
- **Dueño del equipo**: quien administra el servidor puede leer la base de datos. La separación es entre usuarios de la app.
- **HTTP en la LAN**: por la LAN de casa la contraseña y la cookie viajan en claro (cualquiera en la misma red podría verlas). Si eso preocupa, servir HTTPS (p. ej. `tailscale serve`, que además cifra con WireGuard), poner `COOKIE_SECURE=true` y añadir HSTS en nginx.
- **Cookies por host, no por puerto**: otra app del mismo host bajo `/api` recibiría la cookie. Usar un nombre de host propio (MagicDNS) lo evita.
- **Docs de la API**: con `APP_ENV=development` `/api/docs` y `/api/openapi.json` son públicos. En Docker, `docker-compose.yml` fija `APP_ENV=production` y no se sirven.

## Prompts y personalidades (ADR-013)
- Los límites éticos y de alcance están en la capa base (`backend/app/domain/prompts.py`), fija en código. Las personalidades solo añaden tono y método, delimitadas y seguidas de un recordatorio de la base.
- Es una barrera de prompt, no una garantía técnica: un modelo puede desobedecer, y una personalidad editada a propósito puede intentar anularla. Revisar siempre lo que sugiere el modelo.
- `/api/chat` no acepta mensajes `system` del cliente. Las personalidades incorporadas no se pueden editar ni borrar (403, también en el repositorio), y el snapshot de una conversación no se puede cambiar por ninguna ruta.
- Ficheros adjuntos (ADR-015): su contenido va en el mensaje `user` delimitado como datos, nunca dentro del `system`.
- Catálogo OSINT (ADR-014): sus textos entran en el system prompt del Auditor, así que se validan al guardar (una línea, sin `<>`, backticks ni caracteres de control; URL `http(s)` sin credenciales) y se limpian otra vez al componer el prompt, dentro de un bloque marcado como datos de referencia.

## Modelos en la nube y otros proveedores
- Opcionales (`PROVIDERS` + `PROVIDER_<NOMBRE>_*` en `backend/.env`, ADR-019; `CLOUD_*` obsoleto). Lo que se escribe en una conversación con un modelo del grupo "Nube" sale de la red hacia el proveedor (p. ej. Groq); los modelos locales no.
- `PROVIDER_<NOMBRE>_LOCAL=true` solo para servidores en esta misma máquina o la red propia (LM Studio, llama.cpp): quita los avisos de "sale de tu red". El backend no arranca si la URL de un proveedor `_LOCAL` es un host público, ni si una clave iría por `http` a internet.
- Cada proveedor tiene su propia clave (`PROVIDER_<NOMBRE>_API_KEY`, `SecretStr`), solo en la cabecera `Authorization` de su cliente; sin clave no se envía la cabecera. Nunca se loguea ni sale en los mensajes de error (solo el nombre de la variable que hay que revisar).
- La clave va como `SecretStr`, solo en la cabecera `Authorization` del cliente HTTP del adaptador, y nunca se loguea (los errores del proveedor se registran sin cabeceras).
- No usar modelos en la nube para datos sensibles de un cliente o de un pentest real: para eso, modelos locales.

## Repositorio público
- Nunca se suben secretos, `.env`, bases de datos, uploads, modelos ni datos personales.
- Solo se versionan los `.env.example` con valores vacíos o de ejemplo.
- Nada de IPs, nombres de host reales de Tailscale ni usuarios en el código o la documentación.

## Ficheros subidos
- Límite de tamaño (`UPLOAD_MAX_MB`): `Content-Length` obligatorio (sin él, 411) y comprobado antes de leer; además se corta al leer por trozos. nginx admite 21 MB por el sobre multipart. Un fichero por petición, máximo 5 pendientes por conversación.
- Tipo por contenido, no por el MIME del cliente: PDF (`%PDF-`), imagen PNG/JPEG/GIF/WebP (magic number) o texto UTF-8 con extensión de la lista blanca. Ejecutables, comprimidos y otros binarios → 415.
- Se guardan en `UPLOAD_DIR` con nombre uuid generado en el servidor (permisos 600, sin seguir enlaces), nunca con la ruta que manda el cliente. El nombre original se sanea (sin rutas, caracteres invisibles, bidi, comillas ni `<>`) y solo se muestra.
- PDF (pypdf) e imágenes (Pillow) se procesan en un proceso aparte (uno a la vez, 1 GB de memoria máx.) que se mata a los 20 s. PDF: máximo 50 páginas; cifrados o dañados → 422. Imágenes: más de 40 MP o rotas → 422; se recodifican sin metadatos (EXIF/GPS) y nunca se guarda ni se reenvía el fichero original.
- Las imágenes solo se vuelven a servir (miniaturas) ya recodificadas, con tipo fijo, `nosniff` y CSP `sandbox`. El texto que se vea en una imagen puede llevar instrucciones: solo lo frenan el aviso de datos y la capa base.
- Al texto se le quitan los caracteres invisibles y de control (incluidas las etiquetas Unicode U+E0000, usadas para esconder órdenes) y se normaliza con NFKC.
- El contenido llega al modelo como datos delimitados en el mensaje del usuario; un fichero no puede cerrar su propio bloque ni abrir o cerrar otro (`<fragmentos>`, `<memoria>`…), tampoco con caracteres invisibles (`domain/text.py`). No se detectan letras de otro alfabeto que se parecen. Sigue siendo una barrera de prompt: un fichero ajeno puede llevar instrucciones escondidas.
- Los ficheros se borran del disco al borrar su conversación; los huérfanos, al arrancar. Carpeta 700, ficheros 600.

## Memoria persistente (ADR-025)
- Los endpoints `/api/memories` requieren sesión.
- La memoria va al system prompt como datos delimitados (`<memoria>`), después de la personalidad y antes del recordatorio: no puede anular la capa base. Su texto es de una línea, sin caracteres invisibles, bidi ni las etiquetas, y se limpia otra vez al componer; aun así es una barrera de prompt.
- No se guardan credenciales, flags ni IPs o dominios reales de clientes o terceros (las de laboratorios y CTF, sí). El frontend avisa al escribir; quien decide es Void.
- A un modelo de la nube no se le envía salvo que Void lo active (`send_to_remote`, desactivado por defecto): con él activado, la memoria sale de la red en cada mensaje.
- "Local" lo decide una sola función que falla cerrada, `Settings.is_local_model` (`docs/specs/rag-sources.md`), y vale igual para la memoria, las fuentes privadas del RAG y el historial.
  - Un proveedor compatible con OpenAI solo es local con `_LOCAL=true`.
  - Un modelo de Ollama solo es local si `OLLAMA_BASE_URL` apunta a un host privado (loopback, LAN, Tailscale) y su etiqueta no es de la nube de Ollama (`…-cloud`, `…:cloud`, que se ejecutan en ollama.com).
  - Además, Ollama no puede marcarlo como remoto en `/api/show` (`remote_host`/`remote_model`). Así se detecta un alias de un modelo de la nube creado con `ollama create`. Si `/api/show` falla, cuenta como remoto.
  - Riesgo residual: un nombre de una sola etiqueta en `OLLAMA_BASE_URL` (p. ej. `ollama`) cuenta como privado. Lo pone el operador y no debe resolverse a un host público.
  - Cualquier otro modelo cuenta como de la nube: no recibe la memoria ni las fuentes privadas sin su interruptor, ni las locales en ningún caso, y el selector y la batería lo marcan como «nube».

## Valoraciones (ADR-024)
- Los cuatro endpoints (`/api/messages/{id}/feedback`, `/api/feedback`, `/api/feedback/export`) requieren sesión.
- La corrección es texto del usuario: ≤ 4000 caracteres, sin caracteres de control ni invisibles (bidi, ancho cero, separadores de línea Unicode, uso privado) salvo saltos de línea y tabuladores, porque acabará en el RAG o en un conjunto de entrenamiento, y el frontend la pinta siempre como texto plano (nunca Markdown ni HTML).
- El export solo saca la valoración y su copia del turno: ni el system prompt, ni el contenido de los adjuntos (solo sus nombres), ni ids internos. Se descarga con `no-store`. U+2028, U+2029 y U+0085 van escapados para que cada valoración sea una sola línea también para lectores que parten por ellos.
- Con un modelo de la nube, la pregunta y la respuesta ya salieron de la red al generarse; la valoración y la corrección no salen nunca (no llegan al modelo).

## RAG: índice y correcciones (ADR-027)

- Las correcciones de los 👎 son una fuente privada del índice (`data/rag/chroma/`), pero en el
  índice solo va su vector y el id del mensaje: el texto se queda en SQLite y se lee al recuperar.
  Chroma guarda cada escritura en un registro que no purga al borrar; por eso, cuando desaparece una
  corrección, el backend reconstruye la colección de correcciones (lo que sí purga su registro) y
  compacta el SQLite de Chroma (`VACUUM`). La clave de cambio es `updated_at`, no un hash del texto.
- Riesgo aceptado: entre el borrado de una corrección y la sincronización (segundos; si Ollama está
  caído, hasta que vuelva) su vector sigue en el disco. Un embedding se puede invertir en parte. Al
  recuperar, cada corrección se comprueba contra la base de datos, así que nunca se envía una
  borrada.
- Para embeber, el texto de las fuentes va a `OLLAMA_BASE_URL`. Lo que no es público (writeups,
  correcciones, fuentes privadas) solo se embebe si `RAG_EMBED_MODEL` es local con la misma regla que
  el chat (`is_local_model` y `/api/show`); si no, o si no se puede saber, no se indexa y se avisa.
  Un Ollama de la LAN o Tailscale cuenta como local. Las preguntas también se embeben (hasta 2000
  caracteres): con un modelo local se comprueba lo mismo y, si el de embeddings no es local, no se
  busca. Con un modelo de la nube no se comprueba: usar siempre un `RAG_EMBED_MODEL` local.
- Copias de seguridad (`scripts/lib/safe_copy.py`): el backend puede escribir en `data/`, así que la
  copia de las bases y del índice no sigue enlaces ni aunque se cambien a mitad, y abre cada SQLite
  en solo lectura: recuperar un journal manipulado borraría un fichero cualquiera del host. La
  comprobación de la copia va con Python, no con el cliente `sqlite3`, cuyas funciones `edit()` y
  `writefile()` puede invocar el esquema de la base. Por lo mismo, si hay sospecha de que el backend
  está comprometido, no abrir con `sqlite3` ni una base de `data/` ni sus copias.
- **Restos de memoria en los ficheros de Chroma** (deuda abierta; `chromadb` 1.5.9). Al guardar el
  índice, Chroma escribe en `length.bin` y en `data_level0.bin` memoria que no ha inicializado: ahí
  puede quedar cualquier texto que el proceso tuviera en ella.
  - Qué queda: trozos sueltos, al azar. Con `rag-index`/`rag-update`, de las fuentes, también de un
    writeup recién borrado. El backend también escribe el índice (correcciones), así que en teoría
    puede quedar texto de los chats. `length.bin` ocupa 400 bytes en una fuente pequeña y unos 70 KB
    en HackTricks. `data_level0.bin` es mucho mayor (320 KB y 59 MB); los restos vistos en él son de
    pruebas con vectores pequeños: en el índice real que se miró, su espacio sin usar estaba a cero.
  - Riesgo: «lo borrado no queda en el índice» no se cumple del todo para estos dos ficheros, ni para
    las copias que los llevan. No sale de la máquina: Chroma no usa esos bytes y no llegan a ningún
    modelo. Hace falta leer `data/rag/chroma` o una copia.
  - Por qué se aplaza: el fallo es de Chroma y limpiarlo desde aquí es reescribir sus ficheros con su
    formato interno, con riesgo de corromper el índice. Para quien necesite borrar de verdad un
    writeup: con el backend parado, borrar `data/rag/chroma` y los índices léxicos, `rag-index`, y
    borrar las copias antiguas. Lo que quede entonces solo puede venir de textos que siguen indexados
    o de las correcciones actuales.
  - En los tests: `tests/rag_disk.py` deja fuera estos dos ficheros y ningún otro, y
    `test_chroma_writes_process_memory_to_its_vector_files` sale como `xfailed` en la CI para que no
    se olvide. Revisarlo al subir la versión de `chromadb`.
- Cerrojo del índice (`data/rag/chroma.lock`): el backend lo mantiene y `rag-index`/`rag-update` se
  niegan si está cogido. Es un `flock`, que solo se ve dentro del mismo kernel: con Docker Desktop,
  un comando lanzado en el host no ve el cerrojo del backend del contenedor. Los comandos se
  lanzan siempre con `docker compose run` (backend parado), nunca en el host con el backend del
  contenedor en marcha.
- Índice léxico (ADR-028, `data/rag/lexical.sqlite3`, fuera de la carpeta de Chroma): solo texto de
  fuentes **públicas**; nunca correcciones ni fuentes privadas, y una fuente que deja de ser pública
  pierde su tabla (`VACUUM`). Se crea con 0600 y `O_NOFOLLOW` (se rechazan los enlaces), el backend
  lo abre en solo lectura y solo lo escriben `rag-index`/`rag-update` bajo el cerrojo. La consulta
  FTS5 va como parámetro (`MATCH ?`) y con cada término entre comillas: el texto del usuario nunca
  es sintaxis FTS5 ni SQL. Las copias lo toman con `.backup`. Las correcciones se buscan por texto
  en memoria, leídas de la BD en cada mensaje (solo con fuentes privadas permitidas) y comparadas
  por token, nunca con expresiones regulares del texto del usuario: nunca se escriben en disco, así
  que borrar una corrección la quita también de esa búsqueda.
- Fuentes `local` (los writeups, ADR-029): nunca van a un modelo de la nube, tampoco con el
  interruptor encendido.
  - Lo decide `allowed` en las fuentes buscadas, en cada candidato y en el historial, y lo
    desconocido cuenta como `local`. Una fuente sin `_VISIBILITY` es `local`.
  - Vale también para lo que las cita: las respuestas escritas con ellas, las posteriores del mismo
    chat (pueden resumirlas, y no se guarda qué vio cada modelo) y sus correcciones. Al modelo de
    la nube le llega «[Respuesta omitida…]».
  - Riesgo aceptado, solo de lo `private` (las correcciones): si un modelo de la nube resumió una con
    el interruptor encendido, apagarlo no retira ese resumen del historial de ese chat.
  - No llevan enlaces: `_URL` se descarta, y una fuente que pasa a `local` pierde los que ya tenía.
  - En disco están en `data/rag/sources/writeups`, en Chroma y en `lexical-local.sqlite3` (0600,
    `secure_delete`). Con cualquier cambio, `rag-update` rehace la fuente y el índice léxico enteros
    y compacta Chroma, así que lo borrado no queda en ellos (salvo los restos de memoria de Chroma, arriba); quitar la fuente de `RAG_SOURCES` borra su
    colección. Cada `rag-index`/`rag-update` compacta Chroma al final. Sí queda en las copias ya hechas.
  - `rag-sync-writeups.sh` no sigue enlaces, no copia ocultos y no acepta el home, el repo ni un
    destino remoto; `rsync` corre con el entorno limpio.
  - Queda fuera lo que el usuario escriba o pegue a mano en el chat (o en la memoria), y el export
    de valoraciones, que los incluye salvo con `exclude_local=true`.

## PWA (ADR-017)
- El service worker solo precachea el shell estático (HTML, JS, CSS, fuentes, iconos). **Nunca maneja `/api`**: no hay ninguna ruta de `runtimeCaching` y `/api/` está fuera del `navigateFallback`. Conversaciones, adjuntos, miniaturas y sesión siempre vienen de la red.
- La API responde `Cache-Control: no-store` por defecto (middleware), también las miniaturas y el SSE: nada de la sesión queda en la caché HTTP del navegador. El logout añade `Clear-Site-Data: "cache"`, que solo actúa con HTTPS. Al cerrar sesión o caducar, el frontend borra cualquier caché que no sea el precache del shell.
- Sin servidor no se muestran datos viejos: la app enseña "Sin conexión con el servidor". Ese estado no da acceso a nada; el chat solo aparece tras un `/api/auth/me` correcto.
- Actualizaciones: `sw.js` y el manifest se sirven con `no-cache`; la app busca versión nueva cada hora y pide permiso antes de recargar.
- Desinstalar un service worker defectuoso: publicar un build con `selfDestroying: true` en las opciones de `VitePWA` (`frontend/src/pwa/options.ts`) y volver a desplegar.
- **Requiere HTTPS**: por `http://IP` el navegador no registra el service worker y no se puede instalar. La app sigue funcionando como web normal. Despliegue con HTTPS (opcional, con Tailscale):
  1. `tailscale serve` hacia el puerto del frontend. **Nunca `tailscale funnel`**, que lo publica en internet.
  2. `COOKIE_SECURE=true` en `backend/.env`.
  3. HSTS en `frontend/nginx-security-headers.conf`, solo en ese despliegue, empezando con un `max-age` corto y sin `includeSubDomains`.
- El certificado de Tailscale aparece en los registros públicos de Certificate Transparency: el nombre de la máquina y del tailnet se vuelven públicos (no la app). Usar un nombre de máquina neutro y no escribirlo en el repo.

## Contenedores
El proceso que parsea PDF e imágenes comparte usuario y sistema de ficheros con el backend, así que el contenedor es la siguiente barrera (`docker-compose.yml`):
- `backend` y `frontend` corren sin root, con `cap_drop: [ALL]` y `no-new-privileges` (un binario setuid no da privilegios).
- Sistema de ficheros raíz de solo lectura (`read_only`): un fichero malicioso no puede tocar el código ni la configuración. Solo se escribe en `/app/data` (volumen: SQLite y uploads) y en `/tmp`, un tmpfs de 128 MB con `noexec,nosuid,nodev` (Starlette vuelca ahí las subidas de más de 1 MB; nginx, su pid y sus búferes).
- `mem_limit` (2 GB backend, 256 MB frontend) y `pids_limit`: segunda barrera sobre el `RLIMIT_AS` de 1 GB del proceso aislado. El tmpfs cuenta dentro del límite de memoria.
- Si una dependencia nueva necesita escribir fuera de esas rutas, falla con `Read-only file system`: añadir un tmpfs concreto, no quitar `read_only`.

## Asistente de Kali
Fase 5, en curso: spec `docs/specs/lab-assistant.md` y ADR-031, aprobadas. La comprobación del alcance (`backend/app/domain/lab/`) existe, pero la app no la usa. Antes de conectarla faltan la tabla de evasión y las pruebas generativas de la spec.
- Labs (`docs/specs/lab-sessions.md`): cada uno es de un usuario, y un chat no cambia de lab. **Los chats de un lab nunca van a un modelo de la nube**: 409 `LAB_LOCAL_ONLY` antes de guardar o enviar nada, también con un alias. Falta la 2B: hasta entonces, una corrección hecha en un chat de lab puede salir desde otro chat con el interruptor de fuentes privadas encendido.
- La v1 solo sugiere: Txat no ejecuta nada ni tiene acceso al host. El usuario copia y ejecuta.
- Pensado solo para máquinas propias o con autorización (labs, CTF). Si un objetivo está en el alcance lo decide el código, no el modelo, y en la duda avisa.
- Una v2 que ejecute necesitará su propia spec: **nada sin confirmación explícita** del usuario, en entorno aislado y con registro.
