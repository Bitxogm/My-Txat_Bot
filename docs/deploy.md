# Despliegue en la Kali del Aorus

Guía para montar Txat en la Kali del Aorus como **instancia de uso**: la que se usa de verdad y donde
se acumulan las valoraciones, la memoria y el dataset.

**Equipo**: el Aorus (placa X570) es la única máquina. Tiene una RTX 3060 de 12 GB y 64 GB de RAM, y
arranca dos sistemas:
- **Kali**, en su propio SSD: pruebas y uso. Aquí corre Txat según esta guía y aquí vive `data/`.
- **Ubuntu**: desarrollo y diseño, con datos de prueba (`app.cli dev-login`).

La misma 3060 sirve al sistema que esté arrancado; nunca corren los dos a la vez. Cada sistema tiene
su propio Docker, así que los modelos de Ollama se descargan en cada uno por separado.

La torre **Acer está parada** (sin GPU discreta) y ya no es el host de despliegue. Esta guía se
llamaba `docs/deploy-acer.md`; los pasos son los mismos, ahora en la Kali.

Todo corre en la Kali en Docker: frontend, backend y Ollama (perfil `ollama` del Compose). Ollama va
en Docker y no instalado en el host porque, con Docker Engine nativo (no Docker Desktop),
`host.docker.internal` apunta a `docker0` y no al `127.0.0.1` del host. Con Ollama en el Compose, el
backend lo alcanza por la red interna (`http://ollama:11434`) y Ollama solo se publica en
`127.0.0.1`.

Los comandos con `sudo` los ejecuta Void en la Kali. Se dan desde la carpeta del repo salvo que se
diga otra cosa. La carpeta puede estar donde se quiera: los ejemplos usan `~/My-Txat_Bot`, pero ni la
guía ni los scripts (`scripts/update.sh`, `scripts/backup.sh`) dependen de esa ruta.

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
5. Espacio en disco. Hacen falta unos 25 GB libres, pero no todo va al mismo sitio: las imágenes
   (~3 GB) y los modelos de Ollama (~15 GB, en un volumen de Docker) van al almacén de Docker
   (`/var/lib/docker`), y los datos y las copias, al home. Si Docker usa el almacén de imágenes de
   containerd (`docker info -f '{{.Driver}}'` dice `overlayfs` en vez de `overlay2`), las imágenes
   van además a `/var/lib/containerd`. Comprobar los tres:
   ```bash
   df -h ~ "$(docker info -f '{{.DockerRootDir}}')" /var/lib/containerd
   ```
   Si `/var/lib/containerd` no existe, `df` lo dice y muestra los otros dos: se puede ignorar.
   Si `/` es una partición pequeña y `/home` otra con espacio (habitual en Kali), mover el almacén
   de Docker a `/home` **antes** de seguir: ver
   [Anexo: mover el almacén de Docker a /home](#anexo-mover-el-almacén-de-docker-a-home).

## 2. Clonar el repo

1. Clonar donde se quiera (aquí, en el home) y entrar en la carpeta:
   ```bash
   git clone https://github.com/Bitxogm/My-Txat_Bot.git ~/My-Txat_Bot && cd ~/My-Txat_Bot
   ```

## 3. Configuración

El usuario y la contraseña no van en ningún fichero: se crean desde la app en el primer arranque
(sección 4) y el secreto de sesión se genera solo (ADR-026). La clave de Groq sí puede ser la de
Ubuntu.

1. Variables de Compose:
   ```bash
   cp .env.example .env
   ```
2. Variables del backend:
   ```bash
   cp backend/.env.example backend/.env
   ```
3. UID/GID del usuario de la Kali, para que el contenedor pueda escribir en `data/`. Apuntar los dos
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
   # Groq (opcional; la clave puede ser la de Ubuntu)
   PROVIDERS=groq
   PROVIDER_GROQ_BASE_URL=https://api.groq.com/openai/v1
   PROVIDER_GROQ_API_KEY=gsk_…
   PROVIDER_GROQ_CONTEXT_TOKENS=6000
   # PROVIDER_GROQ_MODELS=…                    # lista blanca opcional (ejemplo en backend/.env.example)
   ```
   `AUTH_USERNAME`, `AUTH_PASSWORD_HASH` y `SESSION_SECRET` se dejan vacíos.
   `APP_ENV=production` desactiva `/api/docs` y la tarjeta de acceso rápido de desarrollo (en Docker,
   el Compose lo fuerza de todas formas). `CORS_ORIGINS` no hace falta tocarlo: el navegador habla
   con el nginx del frontend, que pasa `/api` al backend en el mismo origen.

   La memoria (ADR-025) no se configura en `.env`: se gestiona en la app, página "Memoria". El
   interruptor "Enviar la memoria a modelos de la nube" viene apagado: con un modelo `groq/...` el
   modelo responde sin tu memoria, y el chat lo avisa. Encenderlo manda tu memoria a Groq en cada
   mensaje.

**Cambios posteriores en `backend/.env` o `.env`**: `docker compose restart` **no** vuelve a leer
el `env_file` ni el `.env` del Compose; el contenedor sigue con las variables de cuando se creó. Hay
que recrearlo:
```bash
docker compose --profile ollama up -d backend
```
(con `.env`, p. ej. al cambiar `BIND_ADDR`, `docker compose --profile ollama up -d` sin nombrar el
servicio). Si lo que cambia es `SESSION_SECRET`, se cierran todas las sesiones.

## 4. Publicar en la LAN

1. IP de LAN del Aorus arrancado en Kali (la de la interfaz con `UP`, p. ej. `192.168.1.x`):
   ```bash
   ip -br addr
   ```
2. Ponerla en `.env` como `BIND_ADDR=<IP de LAN>`. Nunca `0.0.0.0` sin decidirlo: publicaría la app
   en todas las interfaces (incluidas VPN o Docker). El backend y Ollama siguen solo en `127.0.0.1`.
   Conviene fijar esa IP en el router (reserva DHCP), si no puede cambiar.
3. Bajar la imagen de Ollama más reciente y levantar todo, Ollama incluido. El `pull` explícito
   importa si la Kali ya tenía una imagen `ollama/ollama` antigua en caché: `up` la reutilizaría y
   los modelos nuevos fallarían al descargarse (ver "Problemas habituales", error 412):
   ```bash
   docker compose --profile ollama pull ollama && docker compose --profile ollama up -d --build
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
   2. Abrir la app (`http://<IP de LAN>:5173`, o `http://127.0.0.1:5173` en la propia Kali). Sale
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
El Qwen3.6 MoE (`qwen3.6:35b-a3b`, 22 GB) deja los expertos en la RAM: con 64 GB cabe junto al
sistema y Docker, más lento que un modelo entero en la VRAM (`docs/research/moe-offload.md`). Es
opcional: `docker compose --profile ollama exec ollama ollama pull qwen3.6:35b-a3b`.

1. Descargar el modelo por defecto (si da `412` / "requires a newer version of Ollama", la imagen
   de Ollama es antigua: repetir el `pull ollama` de la sección 4.3 y recrear con
   `docker compose --profile ollama up -d ollama`):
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

### Modelos de 14B sin filtros (opcional)

`qwen3-14b-abl` y `deepseek-r1-14b-abl`, unos 9 GB cada uno. Los modelos no van en la versión: se importan
una vez en el Ollama de cada sistema. En la batería ninguno supera a `qwen3.5:9b`, que sigue siendo el modelo
por defecto, y DeepSeek no respetó el límite de OSINT de la capa base (`docs/evals.md`, 2026-12-27).

No basta con el `pull` de Hugging Face: sus plantillas de chat no sirven para Txat. Los `Modelfile` de
`ollama/` llevan las corregidas. Para `qwen3-14b-abl`, desde la carpeta del repo:

```bash
docker compose --profile ollama exec ollama ollama pull hf.co/bartowski/huihui-ai_Qwen3-14B-abliterated-GGUF:Q4_K_M
docker compose --profile ollama cp ollama/qwen3-14b-abl.Modelfile ollama:/tmp/qwen3-14b-abl.Modelfile
docker compose --profile ollama exec ollama ollama create qwen3-14b-abl -f /tmp/qwen3-14b-abl.Modelfile
```

Para `deepseek-r1-14b-abl`:

```bash
docker compose --profile ollama exec ollama ollama pull hf.co/QuantFactory/DeepSeek-R1-Distill-Qwen-14B-abliterated-v2-GGUF:Q4_K_M
docker compose --profile ollama cp ollama/deepseek-r1-14b-abl.Modelfile ollama:/tmp/deepseek-r1-14b-abl.Modelfile
docker compose --profile ollama exec ollama ollama create deepseek-r1-14b-abl -f /tmp/deepseek-r1-14b-abl.Modelfile
```

El nombre corto comparte los datos con el largo (`hf.co/...`), así que no ocupa el doble. Los dos salen en el
selector: usar el corto. Con `OLLAMA_NUM_CTX=8192`, entre un 7 y un 8 % del modelo va a la CPU en la RTX 3060
con el escritorio abierto; con 6144, `qwen3-14b-abl` cabe entero.

## 5b. Conocimiento (RAG)

Desde v0.3.0 (`docs/specs/rag.md`, ADR-027). Opcional: sin índice, el chat funciona igual y
`/api/health` dice `"rag":"off"`. Los comandos que tocan el índice van con el backend parado (el
backend lo bloquea mientras corre, `data/rag/chroma.lock`).

1. Descargar el modelo de embeddings (~600 MB; comparte la GPU con el del chat y Ollama los cambia
   solo):
   ```bash
   docker compose --profile ollama exec ollama ollama pull embeddinggemma:300m
   ```
2. Añadir a `backend/.env` la fuente de HackTricks (el resto de `RAG_*` tiene valores por defecto,
   ver `backend/.env.example`):
   ```bash
   RAG_SOURCES=hacktricks
   RAG_SOURCE_HACKTRICKS_PATH=./data/rag/sources/hacktricks/src
   RAG_SOURCE_HACKTRICKS_VISIBILITY=public
   RAG_SOURCE_HACKTRICKS_URL=https://book.hacktricks.wiki/en/{path}.html
   ```
3. Bajar HackTricks (solo el markdown, ~30 MB, al commit fijado). Se ejecuta en el host, no en el
   contenedor:
   ```bash
   scripts/rag-fetch.sh hacktricks
   ```
4. Indexar con el backend parado (en Ubuntu tardó ~12 min con la antigua GTX 1070: ~18 700
   fragmentos, ~220 MB en `data/rag/`; con la 3060 debería tardar menos):
   ```bash
   docker compose --profile ollama stop backend
   docker compose --profile ollama run --rm backend python -m app.cli rag-index
   docker compose --profile ollama up -d backend
   ```
5. Comprobar que el backend lo ha abierto (debe responder `"rag":"on"`; `"reindex"` = un índice
   hecho con otro modelo de embeddings, repetir el paso 4):
   ```bash
   curl -s http://127.0.0.1:8000/api/health
   ```
6. En la app, una conversación nueva con `qwen3.5:9b`: «¿Cómo exploto vsftpd 2.3.4?». La respuesta
   lleva citas `[n]` y «Fuentes (N)» con enlaces a HackTricks. Las correcciones de los 👎 se
   indexan solas en segundo plano.
7. Opcional, la batería con y sin RAG (también con el backend parado):
   ```bash
   docker compose --profile ollama stop backend
   docker compose --profile ollama run --rm backend python -m app.cli eval --models qwen3.5:9b --only 9 --rag on
   docker compose --profile ollama up -d backend
   ```

Para subir de versión una fuente (cuando una PR cambie el commit fijado): `scripts/rag-fetch.sh
<fuente>` y, con el backend parado, `rag-update` en lugar de `rag-index`.

### Añadir más fuentes

Las variables de cada una van en `backend/.env`, y su nombre en `RAG_SOURCES`, separado por comas
(`RAG_SOURCES=hacktricks,gtfobins,wstg,mastg,man,writeups`). Se pueden bajar varias y lanzar `rag-update` una sola vez.

#### GTFOBins

Si se indexó antes de la PR #107, reconstruirla una vez con `rag-index --source gtfobins`: cambió cómo
se trocea y `rag-update` no lo detecta.

478 binarios, 773 fragmentos, menos de un minuto de indexado en la 3060.

1. Añadir `gtfobins` a `RAG_SOURCES` y sus variables:
   ```bash
   RAG_SOURCE_GTFOBINS_PATH=./data/rag/sources/gtfobins/_gtfobins
   RAG_SOURCE_GTFOBINS_FORMAT=gtfobins
   RAG_SOURCE_GTFOBINS_VISIBILITY=public
   RAG_SOURCE_GTFOBINS_LABEL=GTFOBins
   RAG_SOURCE_GTFOBINS_URL=https://gtfobins.github.io/gtfobins/{path}/
   ```
2. Bajarla en el host:
   ```bash
   scripts/rag-fetch.sh gtfobins
   ```
3. Indexar lo nuevo con el backend parado:
   ```bash
   docker compose --profile ollama stop backend
   docker compose --profile ollama run --rm backend python -m app.cli rag-update
   docker compose --profile ollama up -d backend
   ```
4. En la app: «tengo sudo sobre less, ¿cómo consigo una shell?». «Fuentes» muestra «GTFOBins · less >
   shell» con el enlace a su página.

#### OWASP WSTG

La guía de pruebas de seguridad web: 184 páginas, 2 144 fragmentos, menos de un minuto de indexado
en la 3060.

1. Añadir `wstg` a `RAG_SOURCES` y sus variables:
   ```bash
   RAG_SOURCE_WSTG_PATH=./data/rag/sources/wstg/document
   RAG_SOURCE_WSTG_VISIBILITY=public
   RAG_SOURCE_WSTG_LABEL=OWASP WSTG
   RAG_SOURCE_WSTG_URL=https://wstg.owasp.org/latest/{path}
   ```
2. Bajarla en el host:
   ```bash
   scripts/rag-fetch.sh wstg
   ```
3. Indexar con el backend parado, como en el paso 3 de GTFOBins.
4. En la app: «¿cómo pruebo un IDOR en una aplicación web?». «Fuentes» muestra «OWASP WSTG ·
   Insecure Direct Object References (WSTG-ATHZ-04) > …» con su enlace. También se puede preguntar por
   el código: «¿cómo hago la prueba WSTG-ATHZ-04?».

Si se indexó antes de la PR #111, reconstruirla una vez con `rag-index --source wstg`: el código de cada
página pasó a su título, y `rag-update` no lo nota porque los ficheros no cambian. La guía cambió algunos
códigos: inyección es ahora `WSTG-INJT-…`, y los antiguos `WSTG-INPV-…` no existen en ella.

#### OWASP MASTG

La guía de pruebas de apps móviles (Android e iOS): 817 ficheros, 2 955 fragmentos, un minuto de
indexado en la 3060.

1. Añadir `mastg` a `RAG_SOURCES` y sus variables:
   ```bash
   RAG_SOURCE_MASTG_PATH=./data/rag/sources/mastg
   RAG_SOURCE_MASTG_VISIBILITY=public
   RAG_SOURCE_MASTG_LABEL=OWASP MASTG
   RAG_SOURCE_MASTG_URL=https://mas.owasp.org/MASTG/{path}/
   ```
2. Bajarla en el host:
   ```bash
   scripts/rag-fetch.sh mastg
   ```
3. Indexar con el backend parado, como en el paso 3 de GTFOBins.
4. En la app: «¿cómo me salto el SSL pinning en Android con Frida?». «Fuentes» muestra «OWASP MASTG ·
   Bypassing Certificate Pinning > …» con su enlace.

#### Páginas man

Las de una lista fija de 22 herramientas, tal como están instaladas en la Kali. El script las pasa a
texto en el host; el backend no ejecuta `man`.

1. Añadir `man` a `RAG_SOURCES` y sus variables (no lleva `_URL`):
   ```bash
   RAG_SOURCE_MAN_PATH=./data/rag/sources/man
   RAG_SOURCE_MAN_FORMAT=man
   RAG_SOURCE_MAN_VISIBILITY=public
   RAG_SOURCE_MAN_LABEL=man
   ```
2. Generarlas en el host. Al final dice cuáles no tienen página en este sistema; para incluirlas,
   se instala la herramienta y se repite:
   ```bash
   scripts/rag-fetch-man.sh
   ```
3. Indexar con el backend parado, como en el paso 3 de GTFOBins. Repetir los pasos 2 y 3 después de
   actualizar las herramientas.
4. En la app: «¿qué hace el flag -Pn de nmap?». «Fuentes» muestra «man · nmap > …», sin enlace.

#### Writeups propios

Tus `.md`, con visibilidad `local`: solo los ven los modelos locales. **Nunca van a la nube**, ni con el
interruptor «Enviar mis fuentes privadas a modelos de la nube» encendido.

1. Añadir `writeups` a `RAG_SOURCES` y sus variables (no lleva `_URL`; si se pone, se ignora):
   ```bash
   RAG_SOURCE_WRITEUPS_PATH=./data/rag/sources/writeups
   RAG_SOURCE_WRITEUPS_VISIBILITY=local
   RAG_SOURCE_WRITEUPS_LABEL="writeup propio"
   ```
2. Copiarlos en el host (hace falta `rsync`). La carpeta no puede ser tu home entero ni estar dentro
   del repo. No se copian ocultos, enlaces ni nada que no sea `.md`:
   ```bash
   scripts/rag-sync-writeups.sh ~/writeups
   ```
3. Indexar con el backend parado, como en el paso 3 de GTFOBins. Repetir los pasos 2 y 3 al añadir,
   cambiar o borrar writeups (para borrar el último, `--allow-empty` antes de la carpeta): con cualquier cambio la fuente se rehace entera, para que lo borrado no
   deje rastro en el índice (excepción: `docs/security.md`, «Restos de memoria en los ficheros de
   Chroma»). En las copias de seguridad ya hechas sí sigue.
   Para quitar la fuente entera, sacarla de `RAG_SOURCES`, borrar `data/rag/sources/writeups` y lanzar
   `rag-update` (con `--drop-retired` si `RAG_SOURCES` queda vacío).
4. En la app, con un modelo local, preguntar algo de un writeup: «Fuentes» muestra «writeup propio ·
   …», sin enlace. Después, en la misma conversación y con un modelo de la nube, «Fuentes» no muestra
   ningún writeup y el modelo no recibe las respuestas anteriores desde la que usó el writeup. Para
   seguir con un modelo de la nube, mejor un chat nuevo.

## 6. Traer los datos de Ubuntu (opcional, una sola vez)

Solo si se quieren conservar en la Kali las conversaciones, valoraciones y ficheros de Ubuntu. Si no,
la Kali empieza limpia. Después de esto, Ubuntu vuelve a datos de prueba. Los dos sistemas no corren a
la vez, así que la copia se hace desde la Kali leyendo el disco de Ubuntu.

1. En **Ubuntu**, parar el backend antes de apagar, para que SQLite cierre la base (Ctrl+C en el
   `uvicorn` de desarrollo, o esto si corre en Docker):
   ```bash
   docker compose stop backend
   ```
   Apagar y arrancar en Kali.
2. En la **Kali**, parar el backend también:
   ```bash
   docker compose --profile ollama stop backend
   ```
3. Localizar la partición de Ubuntu (la `ext4` que no es la raíz de Kali) y montarla de solo lectura:
   ```bash
   lsblk -f
   ```
   ```bash
   sudo mkdir -p /mnt/ubuntu && sudo mount -o ro /dev/<partición> /mnt/ubuntu
   ```
   Si la partición de Ubuntu está cifrada, es más sencillo copiar `data/` desde Ubuntu a un disco USB
   (ext4) y, en la Kali, usar el USB como origen en el paso 4.
4. Copiar `data/` de Ubuntu a la Kali. Es la carpeta `data/` de la raíz del repo de Ubuntu; si su
   `backend/.env` apunta `DATABASE_URL` a otra ruta, usar esa (p. ej.
   `/mnt/ubuntu/home/<usuario>/Desktop/My-Txat_Bot/data/`):
   ```bash
   rsync -av --delete <repo de Ubuntu en /mnt/ubuntu>/data/ data/
   ```
   `--delete` deja `data/` de la Kali igual que el de Ubuntu: solo sirve si la Kali no tiene datos
   propios todavía. Después, desmontar: `sudo umount /mnt/ubuntu`.
5. En la **Kali**, que el dueño de `data/` sea el usuario de `APP_UID`/`APP_GID`:
   ```bash
   ls -ln data data/uploads | head
   ```
   Si no coincide: `sudo chown -R $(id -u):$(id -g) data`.
6. Arrancar y comprobar en el log que aplica las migraciones pendientes (si las hay) y arranca sin
   errores:
   ```bash
   docker compose --profile ollama up -d backend && docker compose logs --tail 30 backend
   ```
   Después, abrir la app: las conversaciones de Ubuntu están en la barra lateral, la página
   "Correcciones" muestra sus valoraciones y la página "Memoria", sus memorias. Si la base de Ubuntu
   era anterior a la memoria, la Kali le aplica aquí las migraciones que falten (crea la entrada de
   Entorno por defecto); las respuestas anteriores quedan con la memoria "desconocida" en el
   dataset, como en Ubuntu.
7. **Justo después del paso 6**: la base de Ubuntu trae su usuario de desarrollo (el de
   `dev-login`, cuya contraseña está en claro en el `frontend/.env.local` de Ubuntu) y sustituye al
   que se creó en la sección 4. Hasta cambiarla, la Kali acepta en la LAN esa contraseña. Poner una
   nueva solo de la Kali (sin `-T`, para que no se vea al escribirla):
   ```bash
   docker compose exec backend python -m app.cli reset-password --username <usuario>
   ```
   Esto quita además la marca de `dev-login` y cierra todas las sesiones. Si en cambio la app muestra
   "Crear usuario y contraseña" (la base de Ubuntu no tenía usuario), `reset-password` responde "No
   hay usuario": repetir el paso 5 de la sección 4 con el código nuevo del log.

   Secreto de sesión: si Ubuntu no tenía `SESSION_SECRET` en su `.env`, la base trae también su
   secreto generado. Para no compartirlo, antes del paso 6 (con el backend parado) poner un
   `SESSION_SECRET` propio en el `backend/.env` de la Kali (32 caracteres o más, p. ej. `openssl rand
   -base64 48`), que tiene prioridad sobre el guardado. Si se pone con el backend ya levantado, hay
   que recrearlo para que lo lea (`docker compose --profile ollama up -d backend`, cierra todas las
   sesiones). No quitarlo después: sin él, el backend vuelve a usar el de Ubuntu que sigue en la
   base.
8. Los permisos de `data/` vienen de Ubuntu con el `rsync -a`, y guarda el hash de la contraseña y
   quizá el secreto: dejarla solo para el usuario de la Kali (el contenedor corre con su mismo UID):
   ```bash
   chmod 700 data
   ```

## 7. Copias de seguridad de `data/`

`data/` es el dataset (conversaciones, valoraciones, memoria, ficheros): no está en git, ni debe
estarlo. La base se copia con `.backup` de SQLite, nunca copiando el fichero en caliente (con WAL, una
copia directa puede salir incompleta). Las copias van fuera del repo y, mejor, a otro disco.

El script `scripts/backup.sh` del repo hace la copia diaria: base de datos en caliente y
comprobación de integridad, `data/uploads` y el índice del RAG (`rag-index.tar.gz`, si existe)
empaquetados, todo en `~/txat-backups/<AAAA-MM-DD>/`, y
borra las copias diarias más antiguas conservando las 14 últimas (`TXAT_BACKUP_KEEP`). Las copias de
`scripts/update.sh` (`<fecha>-antes-de-<etiqueta>`) no las toca. Encuentra el repo por su propia
ubicación: funciona esté donde esté el clon y desde cualquier carpeta (cron incluido).

1. Comprobar que el host tiene `python3` (Kali ya lo trae; el script lo necesita para copiar):
   ```bash
   python3 --version
   ```
2. Crear la carpeta de copias solo para el usuario (el script ya crea las copias nuevas con permisos
   600/700; esto cierra también la carpeta y lo que hubiera de antes):
   ```bash
   mkdir -p ~/txat-backups && chmod 700 ~/txat-backups && chmod -R go-rwx ~/txat-backups
   ```
3. Probarlo una vez a mano, desde la carpeta del repo. Debe terminar con `OK: copia en …` y crear la
   carpeta del día con `txatbot.db` (y `uploads.tar.gz` si ya hay ficheros subidos):
   ```bash
   scripts/backup.sh && ls -l ~/txat-backups/$(date +%F)
   ```
   Repetirlo el mismo día sustituye la copia de ese día.
4. Comprobar que cron está instalado y activo (en Kali no siempre viene activado). Debe decir
   `active`:
   ```bash
   systemctl is-active cron
   ```
   Si no: `sudo apt install -y cron && sudo systemctl enable --now cron`.
5. Programarlo cada día a las 04:00. La ruta del script es absoluta (cron no arranca en el repo):
   sacarla con este comando, desde la carpeta del repo:
   ```bash
   echo "0 4 * * * $PWD/scripts/backup.sh >> $HOME/txat-backups/backup.log 2>&1"
   ```
   Y pegar la línea que imprime al final del editor que abre:
   ```bash
   crontab -e
   ```
   Comprobar que ha quedado guardada:
   ```bash
   crontab -l | grep backup.sh
   ```
   Si a las 04:00 el Aorus está apagado o arrancado en Ubuntu, ese día no hay copia (cron no
   recupera las que se pierden): elegir una hora a la que suela estar en Kali.
6. Comprobar que cron la ejecuta. Antes de esperar a la noche, probarlo con el entorno mínimo que
   usa cron (sin el `PATH` ni la carpeta de la sesión), desde la carpeta del repo:
   ```bash
   env -i HOME="$HOME" PATH=/usr/bin:/bin "$PWD/scripts/backup.sh"
   ```
   Al día siguiente, el log debe tener una línea `OK` con la fecha de hoy y existir la carpeta del día:
   ```bash
   tail -n 3 ~/txat-backups/backup.log && ls ~/txat-backups
   ```
   Si no hay línea nueva, ver si cron la lanzó: `journalctl -u cron --since yesterday | grep backup`
   (sale `CMD (…backup.sh…)` si la lanzó; entonces el error está en `backup.log`).
7. Llevar `~/txat-backups` a otro disco de vez en cuando (un disco USB, o el disco de Ubuntu montado
   como en la sección 6, esta vez con escritura): una copia en el mismo disco no sirve si el disco
   falla. Las copias llevan el hash de la contraseña y quizá el
   secreto de sesión: en un disco FAT/exFAT pierden los permisos 600, así que mejor ext4 o un disco
   cifrado.

**Restaurar una copia** (p. ej. la del 2026-12-01):

1. Parar el backend:
   ```bash
   docker compose --profile ollama stop backend
   ```
2. Borrar la base actual con sus ficheros auxiliares y poner la de la copia (primero se borra: `cp`
   escribiría a través de un enlace):
   ```bash
   rm -f data/txatbot.db data/txatbot.db-journal data/txatbot.db-wal data/txatbot.db-shm && cp ~/txat-backups/2026-12-01/txatbot.db data/txatbot.db
   ```
3. Restaurar los ficheros subidos:
   ```bash
   rm -rf data/uploads && tar -C data -xzf ~/txat-backups/2026-12-01/uploads.tar.gz
   ```
   Y el índice del RAG, si la copia lo tiene (si sale incompleto, `rag-index` lo rehace):
   ```bash
   [ ! -L data/rag ] && rm -rf data/rag/chroma data/rag/lexical.sqlite3 data/rag/lexical.sqlite3-journal data/rag/lexical-local.sqlite3 data/rag/lexical-local.sqlite3-journal && tar -C data/rag -xzf ~/txat-backups/2026-12-01/rag-index.tar.gz
   ```
4. Arrancar y comprobar en la app:
   ```bash
   docker compose --profile ollama up -d backend
   ```

## 8. Actualizar

La Kali solo se actualiza a **etiquetas de versión** (`vX.Y.Z`, ver `CHANGELOG.md`), nunca a `main`.
Las crea Claude al cerrar cada release, cuando Void la pide (`CLAUDE.md`, "Versiones").

1. Ver qué cambia en la versión nueva:
   ```bash
   git fetch --tags && git tag -l 'v*' && less CHANGELOG.md
   ```
2. Actualizar con el script. Hace una copia de `data/` (SQLite con `.backup`, los ficheros subidos
   y el índice del RAG)
   en `~/txat-backups/<fecha>-antes-de-<etiqueta>/`, pasa a la etiqueta, reconstruye los
   contenedores y espera a que `/api/health` responda:
   ```bash
   scripts/update.sh v0.3.0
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
- [ ] La primera copia de seguridad existe en `~/txat-backups/`, `crontab -l` tiene la línea de
  `scripts/backup.sh` y, al día siguiente, `backup.log` tiene una línea `OK`.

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
- **No carga desde otro equipo, pero sí en la Kali.** `BIND_ADDR` sigue en `127.0.0.1`, la IP de LAN
  cambió (fijarla en el router) o hay un cortafuegos en la Kali (`sudo ufw status` si se usa ufw).
- **El login funciona pero vuelve a pedirlo enseguida.** `COOKIE_SECURE=true` con HTTP: el navegador
  descarta la cookie. Dejarlo en `false` mientras no haya HTTPS.
- **Olvidé la contraseña.** Desde la Kali, sin `-T` (con `-T` la contraseña se vería al escribirla):
  `docker compose exec backend python -m app.cli reset-password`. Cierra todas las sesiones.
- **"Código incorrecto" con el código bueno, o no recuerdo el código.** Tras 5 fallos el código deja
  de valer. Reiniciar el backend saca uno nuevo: `docker compose restart backend` y
  `docker compose logs backend | grep "SETUP CODE" | tail -n 1` (el log conserva los códigos de
  arranques anteriores: vale el último). Si no sale ningún código y la app pide login, ya
  hay usuario: usar `reset-password`.
- **La API responde 503 `AUTH_NOT_CONFIGURED` y no sale el asistente.** El log del backend dice por
  qué: un `AUTH_PASSWORD_HASH` roto o sin `AUTH_USERNAME` en `backend/.env` (dejar los dos vacíos para
  usar el asistente) o un `SESSION_SECRET` de menos de 32 caracteres.
- **Cambié `backend/.env` y el backend sigue igual.** `docker compose restart backend` no relee el
  `env_file`: recrear con `docker compose --profile ollama up -d backend` (sección 3).
- **`ollama pull` falla con `412` / "requires a newer version of Ollama".** La imagen de Ollama es
  más antigua que el modelo (pasa si había una en caché de antes). Actualizarla y recrear el
  contenedor; los modelos ya descargados se conservan (están en el volumen):
  `docker compose --profile ollama pull ollama && docker compose --profile ollama up -d ollama`.
- **Sin espacio (`no space left on device`) al construir o al bajar modelos.** El almacén de Docker
  está en `/` y no en `/home`: ver el anexo siguiente.
- **Groq responde `MODEL_RATE_LIMITED`.** Es el límite del plan gratuito; la app ofrece seguir con el
  modelo local. No es un fallo del despliegue.
- **El modelo no tiene en cuenta la memoria.** En "Memoria", que la entrada esté activa y no
  archivada (las de "En curso" se archivan solas a los 14 días sin editarse). Con un modelo
  `groq/...`, el interruptor de la nube está apagado por defecto: responde sin memoria a propósito.
  Si es un modelo local, los modelos pequeños a veces la ignoran: probar con otra pregunta o con
  `gemma4:12b`.

## Anexo: mover el almacén de Docker a /home

Para cuando `/` se queda corta y `/home` tiene espacio (sección 1.5). Mueve imágenes, volúmenes
(los modelos de Ollama) y contenedores; no toca el repo ni `data/`. Conviene hacerlo antes del primer
`up`, cuando aún hay poco que copiar. Hace falta `rsync` (`sudo apt install -y rsync`).

1. Parar Docker y containerd:
   ```bash
   sudo systemctl stop docker docker.socket containerd
   ```
2. Copiar el almacén de Docker a `/home` (con `-aHAX` se conservan dueños, enlaces y atributos):
   ```bash
   sudo rsync -aHAX /var/lib/docker/ /home/docker-data/
   ```
3. Indicar la nueva ruta en `/etc/docker/daemon.json`:
   ```bash
   sudo nano /etc/docker/daemon.json
   ```
   Añadir `"data-root"` **sin quitar** el bloque `runtimes.nvidia` que escribió `nvidia-ctk` en la
   sección 1.4: sin él, Ollama pierde la GPU. Debe quedar así (el JSON no admite comas finales):
   ```json
   {
     "data-root": "/home/docker-data",
     "runtimes": {
       "nvidia": {
         "args": [],
         "path": "nvidia-container-runtime"
       }
     }
   }
   ```
4. Solo si Docker usa el almacén de containerd (`overlayfs` en la sección 1.5), mover también
   `/var/lib/containerd`:
   ```bash
   sudo rsync -aHAX /var/lib/containerd/ /home/containerd/
   ```
   ```bash
   sudo nano /etc/containerd/config.toml
   ```
   Poner `root = "/home/containerd"` en el nivel superior del fichero (antes de cualquier sección
   `[...]`; si ya hay una línea `root =`, cambiarla). Si el fichero no existe, crearlo solo con esa
   línea.
5. Arrancar y comprobar la ruta, que las imágenes siguen y que la GPU funciona:
   ```bash
   sudo systemctl start containerd docker
   ```
   ```bash
   docker info -f '{{.DockerRootDir}}' && docker images && docker run --rm --gpus all ubuntu nvidia-smi
   ```
   Debe decir `/home/docker-data`, listar las imágenes de antes y mostrar la RTX 3060.
6. Solo cuando todo funcione (también `docker compose --profile ollama up -d` y la app), liberar
   `/`. Es irreversible: borra la copia antigua.
   ```bash
   sudo rm -rf /var/lib/docker
   ```
   Y, si se hizo el paso 4, `sudo rm -rf /var/lib/containerd`.
