# Spec: login sin tocar ficheros

Estado: sustituida por `docs/specs/user-accounts.md` (ADR-032). Se implementó en #67-#73 y ya no está en el código.

## Objetivo

Hoy, para poder entrar hay que generar el hash de la contraseña y el secreto de sesión con la CLI y
pegarlos en `backend/.env`. Un error con las comillas simples basta para que el login no funcione.
Con esta funcionalidad, la primera vez que se abre la app se crean el usuario y la contraseña desde
el navegador. La contraseña se cambia desde la página "Cuenta", y si se pierde hay un comando de
rescate. Las instalaciones que ya funcionan (Kali, X570) siguen igual sin tocar nada.

## Fuera de alcance

- Varios usuarios, roles o registro abierto: sigue habiendo un solo usuario.
- Recuperar la contraseña por correo o con preguntas: el rescate es `reset-password` en la máquina.
- 2FA, passkeys o WebAuthn.
- Sesiones guardadas en la base de datos o "cerrar esta sesión concreta": el logout sigue siendo
  global y un reinicio sigue cerrando las sesiones.
- Política de contraseñas más allá de la longitud mínima: sin comprobar contra listas de
  contraseñas filtradas.
- Más ajustes en la página "Cuenta": por ahora solo cambiar la contraseña.

## Criterios de aceptación

1. **Asistente de primer arranque.**
   - **Dado** una instalación sin usuario en la base de datos y sin `AUTH_PASSWORD_HASH` en el
     entorno, **cuando** arranca el backend, **entonces** imprime en sus logs un código de un solo
     uso.
   - **Cuando** abro la app, **entonces** muestra "Crear usuario y contraseña", con un campo para ese
     código.
   - **Cuando** envío el código correcto, un usuario y una contraseña de al menos 12 caracteres
     (repetida), **entonces** el usuario se guarda en la base de datos (contraseña como hash
     argon2id) y entro directamente.
   - **Cuando** el usuario ya existe, **entonces** el asistente deja de estar disponible: la app
     muestra el login, y `POST /api/auth/setup` responde 409 aunque se le dé el código.
   - Con un código erróneo, la respuesta es un error genérico. Tras 5 fallos el código deja de valer
     y hay que reiniciar el backend para que salga otro.
2. **Cambiar contraseña.**
   - **Dado** una sesión abierta, **cuando** en "Cuenta" cambio la contraseña dando la actual
     y la nueva (repetida, de al menos 12 caracteres), **entonces** la nueva queda guardada y mi
     sesión sigue abierta.
   - Las demás sesiones (otro navegador, el móvil) quedan cerradas.
   - Si la actual es incorrecta, sale un error genérico, y el intento cuenta para el bloqueo por
     intentos igual que un login fallido.
3. **Comando de rescate.**
   - **Dado** una instalación con usuario, **cuando** ejecuto
     `docker compose exec backend python -m app.cli reset-password` (o `uv run python -m app.cli
     reset-password` en `backend/`), **entonces** me pide la contraseña nueva dos veces sin
     mostrarla y la guarda.
   - Con `--username <nombre>` cambia también el usuario.
   - El backend en marcha la usa desde la siguiente petición, sin reiniciar, y todas las sesiones
     abiertas quedan cerradas.
   - Sin usuario en la base de datos, el comando no crea ninguno: termina con error e indica que se
     use el asistente.
4. **Instalaciones existentes.**
   - **Dado** un `backend/.env` con `AUTH_USERNAME` y un `AUTH_PASSWORD_HASH` válido, y una base de
     datos sin usuario, **cuando** arranca la versión nueva, **entonces**:
     - el usuario se importa a la base de datos en ese mismo arranque, antes de atender peticiones;
     - el login sigue funcionando con la misma contraseña;
     - no se genera ningún código;
     - el log avisa de que esas variables ya se pueden quitar del `.env`.
   - En los arranques siguientes manda la base de datos. Mientras las variables sigan en el `.env`,
     el log repite el aviso de que se ignoran.
   - **Dado** un `AUTH_PASSWORD_HASH` presente pero no válido (por ejemplo, sin comillas simples) y
     ningún usuario en la base de datos, **entonces**:
     - no se importa nada;
     - no aparece el asistente ni se genera código;
     - las rutas protegidas responden 503, como hoy;
     - el log explica el problema.

## Decisiones

- **Credenciales en la base de datos.** La migración v8 crea una tabla de un solo usuario (una
  fila como mucho): usuario, hash argon2id y fecha del último cambio de contraseña.
  - El backend lee las credenciales de la base de datos en cada login y en cada petición
    autenticada, no de `Settings`. Así, un `reset-password` hecho desde fuera surte efecto sin
    reiniciar.
- **La importación del `.env`** se hace una sola vez, cuando la base de datos no tiene usuario.
  Después manda la base de datos y el `.env` no se vuelve a leer para esto.
  - Si el `.env` mandase, un cambio de contraseña hecho desde la app se desharía al reiniciar.
  - Si el `.env` tiene `DEV_LOGIN=1`, el usuario importado queda marcado como creado por `dev-login`.
- **`SESSION_SECRET`.** Si viene del entorno, se usa ese. Si no, el backend genera uno aleatorio
  (al menos 48 bytes) en el primer arranque y lo guarda en la base de datos (`app_settings`).
  - Solo se genera si la variable está ausente o vacía. Si está definida con menos de 32
    caracteres, no se genera otro: las rutas protegidas responden 503 y el log lo explica, como hoy.
  - El generado se crea con `INSERT … ON CONFLICT DO NOTHING` y se vuelve a leer; nunca se
    sobrescribe y ningún endpoint lo expone.
  - Quien tenga una copia de `data/` (o de `~/txat-backups/`) podría firmar sesiones. Es aceptable,
    porque esa copia ya contiene el hash y todos los datos; las copias se guardan con permisos 600 o
    700 y fuera de carpetas compartidas.
- **Orden del arranque.** Importar el `.env`, cargar o generar el secreto y decidir si hace falta el
  asistente (y por tanto el código) se hace dentro del `lifespan`, después de las migraciones y antes
  de atender peticiones, no al construir la app.
- **Código de un solo uso.**
  - Solo existe mientras no hay usuario y no hay credenciales válidas en el entorno.
  - Es aleatorio (unos 128 bits, `secrets.token_urlsafe`), se genera en cada arranque y se guarda
    solo en memoria.
  - Se registra en nivel WARNING (visible con cualquier `LOG_LEVEL` razonable), en una sola línea
    con un prefijo fijo (`SETUP CODE:`), una vez por arranque. Nunca aparece en logs de petición,
    errores ni respuestas. Se envía en el cuerpo JSON, nunca en la URL.
  - Se compara en tiempo constante, con una longitud máxima fija (64 caracteres).
  - No caduca: solo se ve en los logs locales, y leer `docker compose logs` ya exige el grupo
    `docker` (equivale a root). Los códigos de arranques anteriores que queden en los logs rotados
    no valen nada.
  - Deja de valer al crear el usuario o tras 5 intentos fallidos; después hace falta reiniciar.
  - Supone un solo proceso de uvicorn (es lo que arranca el Dockerfile). Con varios workers, cada
    uno tendría su propio código.
  - Sin código activo (hay usuario, el hash del `.env` está roto o el código está quemado),
    `POST /api/auth/setup` responde sin comparar nada: 409 si hay usuario y, si no, el mismo
    "Código incorrecto".
  - **Riesgo aceptado**: mientras no hay usuario, cualquiera que llegue a `BIND_ADDR` puede quemar
    el código con 5 fallos (y, con el limitador global, frenar el login) y obligar a reiniciar.
    Mitigación: hacer el alta en cuanto se levanta la instalación, o arrancar la primera vez con
    `BIND_ADDR=127.0.0.1`.
- **Sin excepción para 127.0.0.1: el código se pide siempre.**
  - Void pidió permitir el alta desde 127.0.0.1 sin código, pero en Docker el backend recibe todas
    las peticiones desde nginx y nunca llegan como 127.0.0.1.
  - En desarrollo, con `npm run dev --host`, el proxy de Vite hace que cualquier equipo de la LAN
    llegue como 127.0.0.1, así que la excepción dejaría crear el usuario sin código.
  - En desarrollo el código sale en la terminal de uvicorn, así que pedirlo no cuesta nada.
- **Alta atómica.** La comprobación de que no hay usuario y la escritura van juntas
  (`INSERT … WHERE NOT EXISTS` y la restricción de una sola fila), para que dos altas a la vez no
  creen dos usuarios.
  - Orden en `/setup`: validar la entrada, reservar el intento en el limitador, comprobar que el
    código está activo, compararlo y, si falla, sumar el fallo a su contador sin ningún `await` entre
    comprobar y sumar. Solo después se calcula el hash argon2 de la contraseña nueva, dentro del
    mismo turno de hash que el login.
  - La cookie solo se emite si el `INSERT` creó la fila. La petición que pierde la carrera recibe
    409 sin cookie.
  - El código se anula en cuanto el alta se confirma.
  - El contador de fallos del código es independiente del limitador: un login correcto no lo
    reinicia.
- **Mensajes y enumeración.**
  - Login, código y contraseña actual fallan con mensajes genéricos ("Credenciales incorrectas",
    "Código incorrecto"). Nunca se dice si lo que falló fue el usuario o la contraseña, y el nombre
    de usuario nunca sale en una respuesta sin sesión.
  - `GET /api/auth/status` no necesita sesión. Solo devuelve si hace falta el asistente
    (`needs_setup`), sin más datos.
  - Los mensajes de validación nunca incluyen el valor recibido.
- **Límites de la entrada.**
  - Contraseña: de 12 a 1024 caracteres, sin recortar (como el login).
  - Código: como mucho 64 caracteres.
  - Usuario: de 1 a 100 caracteres, sin espacios al principio ni al final y sin caracteres de
    control ni invisibles (bidi, ancho cero); se normaliza a NFC al guardarlo. `reset-password
    --username` aplica las mismas reglas.
- **Bloqueo por intentos.** El limitador global actual (5 fallos en 5 minutos, `docs/security.md`)
  cubre también el código del asistente y la contraseña actual al cambiarla. Además, el código se
  quema tras 5 fallos.
  - Cada intento se reserva antes de comprobar nada, como hoy, para que las peticiones simultáneas
    no puedan colarse.
- **Invalidación de sesiones.** Cada token lleva una huella del hash de la contraseña, como hoy,
  pero ya no se calcula al arrancar.
  - En cada petición autenticada, la huella (HMAC con el secreto de sesión) se recalcula con el hash
    leído de la base de datos en esa petición, y el usuario del token se compara con el de la base
    de datos.
  - Cada hash argon2 lleva una sal nueva, así que cualquier cambio (desde la app o la CLI, aunque la
    contraseña sea la misma, y también `--username`) cierra todas las sesiones.
  - La sesión que hizo el cambio recibe una cookie nueva en la misma respuesta.
- **Página "Cuenta"**, una entrada del grupo "Configuración" de la barra lateral, junto a Memoria y
  Correcciones (Void eligió "Cuenta" para no repetir el nombre del grupo). Por ahora solo
  tiene "Cambiar contraseña".
- **Formularios del asistente y de "Cuenta"**: campos con `autocomplete` `one-time-code`
  (código), `username`, `new-password` y `current-password`. Ni el código ni las contraseñas van a
  estado persistente, a la URL ni a `localStorage`, y el formulario se limpia al terminar o al
  fallar.
- **Comandos de la CLI.**
  - `reset-password`: interactivo, con `getpass`. Cambia la contraseña y, con `--username`, el
    usuario. No crea usuarios, para que no haya una segunda vía de alta.
  - `dev-login`: pasa a escribir el usuario en la base de datos local, marcado como suyo. Solo
    sustituye a un usuario que no creó él con `--force`. Sigue escribiendo `frontend/.env.local`,
    sigue negándose con `APP_ENV=production` y sigue siendo solo para el host (en el contenedor no
    puede escribir el `.env`).
  - Ojo: en el Acer, `./data` del host es la misma carpeta que usa Docker, así que `dev-login` en el
    host escribiría en la base de datos de uso. Por eso se niega si la base de datos ya tiene un
    usuario que no es suyo (salvo `--force`) o si el `.env` dice `APP_ENV=production`. Es la única vía
    de alta sin código y se documenta como solo para desarrollo.
  - `hash-password` y `session-secret` quedan obsoletos durante una versión, con un aviso al
    usarlos, y se borran en la siguiente.
- **Sin usuario configurado**, todas las rutas protegidas responden 503 (`AUTH_NOT_CONFIGURED`),
  como hoy. El frontend consulta `/api/auth/status` antes de decidir entre el asistente y el login.
- **Volver a una versión anterior** con `scripts/update.sh`: la versión anterior vuelve a leer el
  `.env`.
  - No hay que quitar `AUTH_USERNAME` ni `AUTH_PASSWORD_HASH` del `.env` hasta estar seguro de no
    volver atrás. Lo avisará el CHANGELOG.
  - Una contraseña cambiada desde la app no existe para la versión anterior.

## ADRs relacionados

- ADR-026 (credenciales en la base de datos y asistente de primer arranque): registra esta
  decisión.
- No había ADR del login de un solo usuario (está descrito en `docs/security.md`): ADR-026 lo
  registra también.
- ADR-017 (PWA) y `docs/security.md`: nada nuevo se guarda en el navegador; la sesión sigue en la
  cookie `httpOnly`.

## Reparto en PRs

1. Esta spec y ADR-026.
2. Credenciales en la base de datos (backend): migración v8, importación del `.env`, secreto de
   sesión y lectura desde la base de datos. Sin cambios de API.
3. Asistente (backend): `GET /api/auth/status`, `POST /api/auth/setup` y el código de un solo uso.
4. Asistente (frontend): pantalla "Crear usuario y contraseña".
5. Cambio de contraseña: endpoint y página "Cuenta".
6. CLI: `reset-password`, `dev-login` sobre la base de datos y aviso de obsoletos.
7. Documentación: `docs/deploy-acer.md` (desaparecen `hash-password` y `session-secret`; primer
   acceso por el asistente), `docs/security.md`, `.env.example`, README y CLAUDE.md.

La revisión de `seguridad-web` es obligatoria en las PR 2, 3, 5 y 6, y ligera en la 4.

En la PR 7, la sección "Autenticación" de `docs/security.md` recoge: credenciales en la base de
datos leídas en cada petición; las copias de `data/` incluyen el secreto si se generó solo; el código
(dónde sale, nivel de log, quemado, un solo worker y el riesgo aceptado); las tres formas de cerrar
sesiones (logout, cambio de contraseña desde la app o la CLI, reinicio); `/api/auth/status` y
`/api/auth/setup` como rutas públicas; por qué `/setup` y `/password` no son vulnerables a CSRF
(JSON y `SameSite=Strict`; una app en otro puerto del mismo host es same-site, riesgo ya aceptado, y
`/password` pide la contraseña actual); y `reset-password` como rescate.

## Cómo probarlo a mano

1. **Instalación nueva.**
   - Con `data/` vacía y sin `AUTH_*` en el `.env`, `docker compose up -d`.
   - La app muestra "Crear usuario y contraseña".
   - Probar un código erróneo: error genérico.
   - Copiar el código de `docker compose logs backend`, crear el usuario: entro al chat.
   - Recargar: la app pide login, no el asistente.
2. **Código quemado.** Sin usuario, fallar el código 5 veces: deja de valer aunque luego se ponga el
   bueno. `docker compose restart backend` saca uno nuevo.
3. **Cambio de contraseña.**
   - Abrir sesión en dos navegadores.
   - En uno, "Cuenta" > cambiar la contraseña con la actual mal (error genérico) y luego
     bien: ese navegador sigue dentro y el otro vuelve al login.
   - La contraseña nueva funciona y la vieja no.
4. **Rescate.** Con el backend en marcha, `docker compose exec backend python -m app.cli reset-password`:
   - la contraseña no se ve al escribirla;
   - la nueva funciona sin reiniciar y todas las sesiones se cierran.
   - Con `data/` sin usuario, el comando termina con error.
5. **Instalación existente** (copia de `data/` y del `.env` del Kali o de la X570):
   - Actualizar: se entra con la contraseña de siempre, el log dice que `AUTH_*` ya se puede quitar
     del `.env` y no aparece ningún código.
   - Quitar las variables y reiniciar: sigue funcionando.
6. **Hash roto.** `AUTH_PASSWORD_HASH` sin comillas y `data/` sin usuario: rutas protegidas con 503,
   error en el log, sin asistente y sin código.
