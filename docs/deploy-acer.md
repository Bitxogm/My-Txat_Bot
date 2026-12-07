# Despliegue en la torre Acer

Guía para montar Txat en la torre Acer (Kali, RTX 3060 12 GB, 16 GB de RAM) como **instancia de uso**:
la que se usa de verdad y donde se acumulan las valoraciones, la memoria y el dataset. La X570 (Ubuntu)
queda solo para desarrollo, con datos de prueba (`app.cli dev-login`).

Todo corre en el Acer en Docker: frontend, backend y Ollama (perfil `ollama` del Compose). Ollama va
en Docker y no instalado en el host porque, con Docker Engine nativo (no Docker Desktop),
`host.docker.internal` apunta a `docker0` y no al `127.0.0.1` del host. Con Ollama en el Compose, el
backend lo alcanza por la red interna (`http://ollama:11434`) y Ollama solo se publica en
`127.0.0.1`.

Los comandos con `sudo` los ejecuta Void en el Acer. Se dan desde la carpeta del repo
(`~/My-Txat_Bot`) salvo que se diga otra cosa.

## 1. Comprobaciones previas

1. Driver NVIDIA y GPU visibles. Debe salir la RTX 3060 con 12 GB y la versión del driver:
   ```bash
   nvidia-smi
   ```
   Si falla, ver [Problemas habituales](#problemas-habituales).
2. Docker instalado y el usuario en el grupo `docker`. Debe responder sin `sudo`:
   ```bash
   docker version
   ```
   Si no está: `sudo apt install -y docker.io` y `sudo usermod -aG docker $USER` (cerrar sesión y
   volver a entrar).
3. Compose v2 (subcomando `docker compose`, con espacio):
   ```bash
   docker compose version
   ```
   Si no existe, instalar el plugin: `sudo apt install -y docker-compose-plugin` (o `docker-compose`
   en Kali, según la versión de sus repos; lo que importa es que `docker compose version` responda).
4. NVIDIA Container Toolkit, para que Ollama use la GPU dentro de Docker. Prueba directa:
   ```bash
   docker run --rm --gpus all ubuntu nvidia-smi
   ```
   Si da `could not select device driver "nvidia"`, instalar el toolkit siguiendo la guía oficial de
   NVIDIA ("Installing the NVIDIA Container Toolkit", repositorio apt), configurarlo para Docker con
   `sudo nvidia-ctk runtime configure --runtime=docker`, reiniciar Docker y repetir la prueba.
5. Espacio en disco. Hacen falta unos 25 GB libres (imágenes ~3 GB, modelos ~15 GB, datos y copias):
   ```bash
   df -h ~
   ```

## 2. Clonar el repo

1. Clonar en el home del usuario:
   ```bash
   git clone https://github.com/Bitxogm/My-Txat_Bot.git ~/My-Txat_Bot && cd ~/My-Txat_Bot
   ```

## 3. Configuración

El usuario y la contraseña no van en ningún fichero: se crean desde la app en el primer arranque
(sección 4) y el secreto de sesión se genera solo (ADR-026). La clave de Groq sí puede ser la de la
X570.

1. Variables de Compose:
   ```bash
   cp .env.example .env
   ```
2. Variables del backend:
   ```bash
   cp backend/.env.example backend/.env
   ```
3. UID/GID del usuario del Acer, para que el contenedor pueda escribir en `data/`. Apuntar los dos
   números:
   ```bash
   id -u && id -g
   ```
   Y ponerlos en `.env` como `APP_UID=` y `APP_GID=` (en Kali el primer usuario suele ser 1000).
4. Crear `data/` con el usuario actual antes del primer arranque. Si no existe, Docker la crea como
   `root` y el backend no puede escribir en ella:
   ```bash
   mkdir -p data
   ```
5. Editar `backend/.env` y dejar al menos esto:
   ```bash
   nano backend/.env
   ```
   ```ini
   APP_ENV=production
   OLLAMA_BASE_URL=http://ollama:11434        # Ollama del Compose
   DEFAULT_MODEL=qwen3.5:9b
   OLLAMA_KEEP_ALIVE=30m                       # el modelo sigue cargado 30 min tras responder
   OLLAMA_NUM_CTX=8192                         # 16384 cabe en 12 GB con un 9B, a costa de VRAM
   COOKIE_SECURE=false                         # true solo con HTTPS
   # Groq (opcional; la clave puede ser la de la X570)
   PROVIDERS=groq
   PROVIDER_GROQ_BASE_URL=https://api.groq.com/openai/v1
   PROVIDER_GROQ_API_KEY=gsk_…
   PROVIDER_GROQ_CONTEXT_TOKENS=6000
   ```
   `AUTH_USERNAME`, `AUTH_PASSWORD_HASH` y `SESSION_SECRET` se dejan vacíos.
   `APP_ENV=production` desactiva `/api/docs` y la tarjeta de acceso rápido de desarrollo (en Docker,
   el Compose lo fuerza de todas formas). `CORS_ORIGINS` no hace falta tocarlo: el navegador habla
   con el nginx del frontend, que pasa `/api` al backend en el mismo origen.

   La memoria (ADR-025) no se configura en `.env`: se gestiona en la app, página "Memoria". El
   interruptor "Enviar la memoria a modelos de la nube" viene apagado: con un modelo `groq/...` el
   modelo responde sin tu memoria, y el chat lo avisa. Encenderlo manda tu memoria a Groq en cada
   mensaje.

## 4. Publicar en la LAN

1. IP de LAN del Acer (la de la interfaz con `UP`, p. ej. `192.168.1.x`):
   ```bash
   ip -br addr
   ```
2. Ponerla en `.env` como `BIND_ADDR=<IP de LAN>`. Nunca `0.0.0.0` sin decidirlo: publicaría la app
   en todas las interfaces (incluidas VPN o Docker). El backend y Ollama siguen solo en `127.0.0.1`.
   Conviene fijar esa IP en el router (reserva DHCP), si no puede cambiar.
3. Levantar todo, Ollama incluido:
   ```bash
   docker compose --profile ollama up -d --build
   ```
4. Estado de los servicios: `backend` y `frontend` deben salir `healthy` al cabo de unos segundos:
   ```bash
   docker compose --profile ollama ps
   ```
   En el primer arranque, el backend crea la base de datos y aplica todas las migraciones
   (`Applying database migration 1` … `8` en `docker compose logs backend`). Entre ellas, la que crea
   la memoria con una entrada de Entorno por defecto ("Uso Kali Linux / Ubuntu con zsh…"), que se
   puede editar desde la página "Memoria".
5. Crear el usuario **en cuanto arranque**. Mientras no exista, cualquiera de la LAN podría
   gastar el código de un solo uso (5 intentos fallidos lo anulan, ver "Problemas habituales").
   Para evitarlo del todo, este primer arranque se puede hacer con `BIND_ADDR=127.0.0.1` y pasar a
   la IP de LAN después.
   1. Copiar el código del log del backend:
      ```bash
      docker compose logs backend | grep "SETUP CODE" | tail -n 1
      ```
   2. Abrir la app (`http://<IP de LAN>:5173`, o `http://127.0.0.1:5173` en el propio Acer). Sale
      "Crear usuario y contraseña": pegar el código y elegir usuario y contraseña (mínimo 12
      caracteres). Al crearlo, entra directamente.
   3. A partir de aquí, la app pide el login normal. La contraseña se cambia en la página "Cuenta"
      (grupo "Configuración" de la barra lateral).
6. Desde otro equipo de casa (portátil, móvil en la misma Wi-Fi), abrir `http://<IP de LAN>:5173`.
   Desde un terminal de otro equipo:
   ```bash
   curl -sI http://<IP de LAN>:5173 | head -1
   ```
   Debe responder `HTTP/1.1 200 OK`. El puerto no se abre en el router: la app es solo para la red de
   casa (Tailscale es opcional, si algún día se quiere acceso desde fuera o HTTPS para la PWA).

## 5. Modelos

Con 12 GB de VRAM caben enteros `qwen3.5:9b` (~6,6 GB) y `gemma4:12b` (~8 GB), uno cargado a la vez.
El Qwen3.6 MoE (`qwen3.6:35b-a3b`, 22 GB) deja los expertos en la RAM: con 16 GB no cabe con holgura
junto al sistema y Docker. Solo tras ampliar a 32 GB (`docs/roadmap.md`, "Despliegue en el Acer").

1. Descargar el modelo por defecto:
   ```bash
   docker compose --profile ollama exec ollama ollama pull qwen3.5:9b
   ```
2. Descargar el segundo:
   ```bash
   docker compose --profile ollama exec ollama ollama pull gemma4:12b
   ```
3. Comprobar que están y que el backend los ve (debe responder `"ollama":"up"`):
   ```bash
   curl -s http://127.0.0.1:8000/api/health
   ```
4. Con una pregunta ya enviada desde la app, comprobar que el modelo está en la GPU (columna
   `PROCESSOR`: `100% GPU`) y cuánto tiempo seguirá cargado (`UNTIL`, por `OLLAMA_KEEP_ALIVE`):
   ```bash
   docker compose --profile ollama exec ollama ollama ps
   ```

## 6. Traer los datos de la X570 (opcional, una sola vez)

Solo si se quieren conservar en el Acer las conversaciones, valoraciones y ficheros de la X570. Si no,
el Acer empieza limpio. Después de esto, la X570 vuelve a datos de prueba.

1. En la **X570**, parar el backend para que SQLite no esté escribiendo mientras se copia (Ctrl+C en el
   `uvicorn` de desarrollo, o esto si corre en Docker):
   ```bash
   docker compose stop backend
   ```
2. En el **Acer**, parar el backend también:
   ```bash
   docker compose --profile ollama stop backend
   ```
3. Desde la **X570**, copiar `data/` al Acer. Es la carpeta `data/` de la raíz del repo; si el
   `backend/.env` de la X570 apunta `DATABASE_URL` a otra ruta, usar esa (`acer` = nombre o IP del Acer en la LAN, usuario el del
   Acer):
   ```bash
   rsync -av --delete ~/Desktop/My-Txat_Bot/data/ <usuario>@<acer>:~/My-Txat_Bot/data/
   ```
   `--delete` deja `data/` del Acer igual que el de la X570: solo sirve si el Acer no tiene datos
   propios todavía.
4. En el **Acer**, que el dueño de `data/` sea el usuario de `APP_UID`/`APP_GID`:
   ```bash
   ls -ln data data/uploads | head
   ```
   Si no coincide: `sudo chown -R $(id -u):$(id -g) data`.
5. Arrancar y comprobar en el log que aplica las migraciones pendientes (si las hay) y arranca sin
   errores:
   ```bash
   docker compose --profile ollama up -d backend && docker compose logs --tail 30 backend
   ```
   Después, abrir la app: las conversaciones de la X570 están en la barra lateral, la página
   "Correcciones" muestra sus valoraciones y la página "Memoria", sus memorias. Si la base de la X570
   era anterior a la memoria, el Acer le aplica aquí las migraciones que falten (crea la entrada de
   Entorno por defecto); las respuestas anteriores quedan con la memoria "desconocida" en el
   dataset, como en la X570.
6. **Justo después del paso 5**: la base de la X570 trae su usuario de desarrollo (el de
   `dev-login`, cuya contraseña está en claro en el `frontend/.env.local` de la X570) y sustituye al
   que se creó en la sección 4. Hasta cambiarla, el Acer acepta en la LAN esa contraseña. Poner una
   nueva solo del Acer (sin `-T`, para que no se vea al escribirla):
   ```bash
   docker compose exec backend python -m app.cli reset-password --username <usuario>
   ```
   Esto quita además la marca de `dev-login` y cierra todas las sesiones. Si en cambio la app muestra
   "Crear usuario y contraseña" (la base de la X570 no tenía usuario), `reset-password` responde "No
   hay usuario": repetir el paso 5 de la sección 4 con el código nuevo del log.

   Secreto de sesión: si la X570 no tenía `SESSION_SECRET` en su `.env`, la base trae también su
   secreto generado. Para no compartirlo, antes del paso 5 (con el backend parado) poner un
   `SESSION_SECRET` propio en el `backend/.env` del Acer (32 caracteres o más, p. ej. `openssl rand
   -base64 48`), que tiene prioridad sobre el guardado. Si se pone con el backend ya levantado, hay
   que recrearlo para que lo lea (`docker compose --profile ollama up -d backend`, cierra todas las
   sesiones). No quitarlo después: sin él, el backend vuelve a usar el de la X570 que sigue en la
   base.
7. Los permisos de `data/` vienen de la X570 con el `rsync -a`, y guarda el hash de la contraseña y
   quizá el secreto: dejarla solo para el usuario del Acer (el contenedor corre con su mismo UID):
   ```bash
   chmod 700 data
   ```

## 7. Copias de seguridad de `data/`

`data/` es el dataset (conversaciones, valoraciones, memoria, ficheros): no está en git, ni debe
estarlo. La base se copia con `.backup` de SQLite, nunca copiando el fichero en caliente (con WAL, una
copia directa puede salir incompleta). Las copias van fuera del repo y, mejor, a otro disco.

1. Instalar el cliente de SQLite en el host:
   ```bash
   sudo apt install -y sqlite3
   ```
2. Crear el script de copia en `~/bin/txat-backup.sh`:
   ```bash
   mkdir -p ~/bin ~/txat-backups && nano ~/bin/txat-backup.sh
   ```
   ```bash
   #!/usr/bin/env bash
   # Copia diaria de Txat: base SQLite consistente (.backup) + uploads; guarda las 14 últimas.
   set -euo pipefail
   umask 077   # la base guarda el hash de la contraseña y puede guardar el secreto de sesión
   repo="$HOME/My-Txat_Bot"
   dest="$HOME/txat-backups/$(date +%F)"
   mkdir -p "$dest"
   sqlite3 "$repo/data/txatbot.db" ".backup '$dest/txatbot.db'"
   sqlite3 "$dest/txatbot.db" "PRAGMA integrity_check;" | grep -qx ok
   if [ -d "$repo/data/uploads" ]; then tar -C "$repo/data" -czf "$dest/uploads.tar.gz" uploads; fi
   ls -1d "$HOME"/txat-backups/????-??-?? | head -n -14 | xargs -r rm -r
   ```
3. Hacerlo ejecutable y cerrar los permisos de la carpeta de copias (el `umask 077` del script solo
   protege las copias nuevas):
   ```bash
   chmod +x ~/bin/txat-backup.sh && chmod 700 ~/txat-backups && chmod -R go-rwx ~/txat-backups
   ```
4. Probarlo una vez a mano y ver que crea la carpeta del día con `txatbot.db` (y `uploads.tar.gz` si
   ya hay ficheros subidos):
   ```bash
   ~/bin/txat-backup.sh && ls -l ~/txat-backups/$(date +%F)
   ```
5. Programarlo cada día a las 04:00 (añadir la línea `0 4 * * * $HOME/bin/txat-backup.sh` al editor
   que se abre):
   ```bash
   crontab -e
   ```
6. Llevar `~/txat-backups` a otro disco o equipo de vez en cuando (un disco USB, la X570): una copia en
   el mismo disco no sirve si el disco falla. Las copias llevan el hash de la contraseña y quizá el
   secreto de sesión: en un disco FAT/exFAT pierden los permisos 600, así que mejor ext4 o un disco
   cifrado.

**Restaurar una copia** (p. ej. la del 2026-12-01):

1. Parar el backend:
   ```bash
   docker compose --profile ollama stop backend
   ```
2. Sustituir la base y quitar los ficheros WAL de la anterior:
   ```bash
   cp ~/txat-backups/2026-12-01/txatbot.db data/txatbot.db && rm -f data/txatbot.db-wal data/txatbot.db-shm
   ```
3. Restaurar los ficheros subidos:
   ```bash
   rm -rf data/uploads && tar -C data -xzf ~/txat-backups/2026-12-01/uploads.tar.gz
   ```
4. Arrancar y comprobar en la app:
   ```bash
   docker compose --profile ollama up -d backend
   ```

## 8. Actualizar

El Acer solo se actualiza a **etiquetas de versión** (`vX.Y.Z`, ver `CHANGELOG.md`), nunca a `main`.
Las crea Void cuando quiere llevar una versión al Acer.

1. Ver qué cambia en la versión nueva:
   ```bash
   git fetch --tags && git tag -l 'v*' && less CHANGELOG.md
   ```
2. Actualizar con el script. Hace una copia de `data/` (SQLite con `.backup` y los ficheros subidos)
   en `~/txat-backups/<fecha>-antes-de-<etiqueta>/`, pasa a la etiqueta, reconstruye los
   contenedores y espera a que `/api/health` responda:
   ```bash
   scripts/update.sh v0.2.0
   ```
   Las migraciones de SQLite se aplican solas al arrancar el backend. El script nunca borra copias.
3. Si falla (etiqueta inexistente, cambios locales, contenedores que no levantan o healthcheck que no
   responde), se para sin deshacer nada y explica cómo volver a la versión anterior y restaurar la copia.
4. Revisar las variables nuevas de los ejemplos de configuración y añadirlas a mano si hace falta:
   ```bash
   git diff <etiqueta anterior> -- .env.example backend/.env.example
   ```
5. Instalaciones de antes de v0.2.0 (credenciales en `backend/.env`): al actualizar, el backend
   importa `AUTH_USERNAME` y `AUTH_PASSWORD_HASH` a la base de datos y el log avisa de que ya se pueden
   quitar. Se entra con la contraseña de siempre. No quitarlas hasta estar seguro de no volver a
   v0.1.0, que solo las lee del `.env` (y no conoce una contraseña cambiada desde la app).
6. De vez en cuando, actualizar la imagen de Ollama:
   ```bash
   docker compose --profile ollama pull ollama && docker compose --profile ollama up -d ollama
   ```

## 9. Lista de verificación final

Desde otro equipo de casa, en `http://<IP de LAN>:5173`:

- [ ] Al recargar, la app pide login (no el asistente), y entra con el usuario y la contraseña
  creados en la sección 4 (no aparece la tarjeta de acceso rápido).
- [ ] "Cuenta": cambiar la contraseña con la actual mal (error genérico) y luego bien; otro navegador
  con sesión abierta vuelve al login.
- [ ] Rescate: `docker compose exec backend python -m app.cli reset-password` cambia la contraseña sin
  reiniciar y cierra la sesión del navegador.
- [ ] Chat con `qwen3.5:9b`: la primera respuesta tarda un poco (carga en GPU) y la segunda no.
- [ ] Chat con un modelo `groq/...`: responde y avisa de que el contenido sale de la red.
- [ ] Subir una imagen a un modelo con visión (o comprobar que con uno sin visión se bloquea el envío).
- [ ] 👍 y 👎 con corrección en una respuesta; aparecen en "Correcciones".
- [ ] Memoria: en la página "Memoria" está la entrada de Entorno. Crear una de prueba (p. ej. Nivel:
  "Empezando con Active Directory"), preguntar a `qwen3.5:9b` "¿qué sabes de mi nivel?" y comprobar
  que la tiene en cuenta. Desactivarla y repetir: ya no la menciona. Borrarla al acabar.
- [ ] Con un modelo `groq/...`, sobre el cuadro de mensaje sale "responde sin tu memoria".
- [ ] "Recordar" bajo un mensaje propio abre el formulario de memoria con su texto.
- [ ] "Exportar JSONL" en "Correcciones" descarga el fichero, y cada línea lleva `memories` con las
  memorias que tenía esa respuesta.
- [ ] `docker compose --profile ollama ps`: los tres servicios `Up`, backend y frontend `healthy`.
- [ ] La primera copia de seguridad existe en `~/txat-backups/`.

## Problemas habituales

- **`nvidia-smi` no existe o falla en Kali.** Falta el driver propietario:
  `sudo apt install -y nvidia-driver nvidia-cuda-toolkit` y reiniciar. Con Secure Boot activado el
  módulo no carga: desactivarlo en la BIOS o firmar el módulo (MOK). Si tras instalar sigue cargando
  `nouveau`, `lsmod | grep -E 'nvidia|nouveau'` lo muestra; el paquete lo bloquea, pero hace falta
  reiniciar.
- **Ollama corre en la CPU** (`ollama ps` dice `CPU`, respuestas muy lentas). El contenedor no ve la
  GPU: repetir la prueba `docker run --rm --gpus all ubuntu nvidia-smi` del paso 1.4. Otra causa: un
  modelo que no cabe en 12 GB, o `OLLAMA_NUM_CTX` muy alto.
- **El backend no arranca: `unable to open database file` o `readonly database`.** `data/` no es del
  usuario de `APP_UID`/`APP_GID`. Ver con `ls -ln data` y corregir con
  `sudo chown -R $(id -u):$(id -g) data`; luego `docker compose --profile ollama up -d backend`.
- **`MODEL_UNAVAILABLE` / `"ollama":"down"`.** `OLLAMA_BASE_URL` no es `http://ollama:11434`, o se
  levantó el Compose sin `--profile ollama`.
- **`port is already allocated` al levantar.** Otro proceso usa el puerto (5173, 8000 u 11434). Ver
  cuál con `ss -ltnp | grep -E ':(5173|8000|11434)'`. Si es un Ollama instalado en el host, pararlo
  (o cambiar `OLLAMA_PORT` en `.env`); para la app, cambiar `FRONTEND_PORT`.
- **No carga desde otro equipo, pero sí en el Acer.** `BIND_ADDR` sigue en `127.0.0.1`, la IP de LAN
  cambió (fijarla en el router) o hay un cortafuegos en el Acer (`sudo ufw status` si se usa ufw).
- **El login funciona pero vuelve a pedirlo enseguida.** `COOKIE_SECURE=true` con HTTP: el navegador
  descarta la cookie. Dejarlo en `false` mientras no haya HTTPS.
- **Olvidé la contraseña.** Desde el Acer, sin `-T` (con `-T` la contraseña se vería al escribirla):
  `docker compose exec backend python -m app.cli reset-password`. Cierra todas las sesiones.
- **"Código incorrecto" con el código bueno, o no recuerdo el código.** Tras 5 fallos el código deja
  de valer. Reiniciar el backend saca uno nuevo: `docker compose restart backend` y
  `docker compose logs backend | grep "SETUP CODE" | tail -n 1` (el log conserva los códigos de
  arranques anteriores: vale el último). Si no sale ningún código y la app pide login, ya
  hay usuario: usar `reset-password`.
- **La API responde 503 `AUTH_NOT_CONFIGURED` y no sale el asistente.** El log del backend dice por
  qué: un `AUTH_PASSWORD_HASH` roto o sin `AUTH_USERNAME` en `backend/.env` (dejar los dos vacíos para
  usar el asistente) o un `SESSION_SECRET` de menos de 32 caracteres.
- **Groq responde `MODEL_RATE_LIMITED`.** Es el límite del plan gratuito; la app ofrece seguir con el
  modelo local. No es un fallo del despliegue.
- **El modelo no tiene en cuenta la memoria.** En "Memoria", que la entrada esté activa y no
  archivada (las de "En curso" se archivan solas a los 14 días sin editarse). Con un modelo
  `groq/...`, el interruptor de la nube está apagado por defecto: responde sin memoria a propósito.
  Si es un modelo local, los modelos pequeños a veces la ignoran: probar con otra pregunta o con
  `gemma4:12b`.
