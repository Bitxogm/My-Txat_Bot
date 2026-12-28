# Spec: cuentas de usuario

Estado: implementada (#124). Sustituye a `docs/specs/first-run-auth.md`.

## Objetivo

Entrar en Txat_bot como en cualquier aplicación: registrarse, iniciar sesión y recuperar la cuenta
desde el navegador, sin terminal, `.env` ni códigos en los logs. Cada instalación nueva o cambio de
equipo volvía a tropezar con el login anterior. Además, cada persona de la casa tiene sus datos.

## Fuera de alcance

- Correo electrónico, enlaces de recuperación y segundo factor.
- Administrar cuentas: una cuenta no puede ver, bloquear ni borrar las de otros.
- Borrar la propia cuenta desde la app.
- Compartir conversaciones entre cuentas.

## Pantallas

- **Iniciar sesión**: usuario, contraseña con botón de mostrar, "Recordarme", "He olvidado la
  contraseña" y "¿No tienes cuenta? Regístrate".
- **Crear cuenta**: usuario, contraseña y repetirla. Siempre disponible. Si aún no hay cuentas, la app
  se abre aquí y avisa de que la primera se queda con lo que ya hubiera.
- **Código de recuperación**: sale una vez al registrarse y al recuperar la cuenta, para copiarlo o
  descargarlo.
- **Recuperar la cuenta**: usuario, código y contraseña nueva. El código se gasta y sale otro.
- **Cuenta** (ajustes): cambiar la contraseña, crear otro código, ver y cerrar sesiones, y salir.

## Reglas

| Dato | Regla |
| --- | --- |
| Usuario | 3-32 letras, números, `.`, `_` o `-`. "Ana" y "ANA" son el mismo |
| Contraseña | 12-1024 caracteres |
| Código de recuperación | 25 caracteres (125 bits), un solo uso; valen minúsculas, espacios y sin guiones |
| Sesión | 72 h (`SESSION_TTL_HOURS`) y se va al cerrar el navegador; con "Recordarme", 30 días (`SESSION_REMEMBER_DAYS`) |
| Intentos | 5 fallos por cuenta en 5 minutos, y 10 veces más para todo el servidor. Inicio de sesión, recuperación y confirmaciones cuentan aparte |
| Adjuntos | 2 GB por usuario (`UPLOAD_USER_QUOTA_MB`) |
| Sesiones | 20 abiertas como mucho; al pasar, se cierra la que lleve más tiempo sin usarse |
| Registros | 10 por hora en todo el servidor |

De cada usuario: conversaciones, adjuntos, memoria, valoraciones y correcciones, personalidades y
fuentes OSINT propias, qué fuentes OSINT incorporadas tiene apagadas y los interruptores de envío a
la nube. Comunes a todos: los modelos y sus claves, las personalidades y fuentes incorporadas y las
fuentes públicas del RAG. Las fuentes personales del RAG (los writeups) solo se buscan para la
primera cuenta.

## API

| Ruta | Para qué |
| --- | --- |
| `GET /api/auth/status` | `{ has_accounts }` (pública) |
| `POST /api/auth/sign-up` | crea la cuenta y entra; 201 `{ username, recovery_code }` (pública) |
| `POST /api/auth/sign-in` | entra; 204 (pública) |
| `POST /api/auth/recover` | contraseña nueva con el código; 200 `{ username, recovery_code }` (pública) |
| `GET /api/auth/me` | `{ id, username }` |
| `POST /api/auth/sign-out` | cierra esta sesión |
| `POST /api/auth/password` | cambia la contraseña y cierra las demás sesiones |
| `POST /api/auth/recovery-code` | código nuevo, confirmando la contraseña |
| `GET`, `DELETE /api/auth/sessions` y `DELETE /api/auth/sessions/{id}` | ver y cerrar sesiones |

## Datos (migración v11)

Automática al arrancar; el SQL está en `backend/app/adapters/sqlite/database.py`.

- Tablas nuevas: `users`, `sessions`, `user_settings` y `osint_source_states`.
- Columna `user_id` en `conversations`, `memories`, `personalities` y `osint_sources`. Lo demás
  (mensajes, adjuntos, valoraciones, resúmenes) es de quien sea su conversación.
- Se borran `auth_user` (la contraseña antigua) y el secreto de sesión, también del fichero en disco.
- Lo que ya había queda sin dueño y no lo ve nadie hasta que se crea la primera cuenta, que se lo
  queda en la misma operación que la crea.

## Criterios de aceptación

1. **Dado** que no hay sesión, **cuando** alguien se registra, **entonces** entra sin tocar terminal ni
   ficheros y recibe su código de recuperación.
2. **Dado** que hay dos cuentas, **cuando** una pide cualquier cosa de la otra por cualquier ruta de la
   API, **entonces** recibe un 404 o solo lo suyo, y nada de la otra cambia.
3. **Dada** una base de datos de v0.6.1, **cuando** se actualiza y se registra la primera cuenta,
   **entonces** ve todo lo que había; la segunda no ve nada y la contraseña antigua ya no existe.
4. **Dada** una contraseña olvidada, **cuando** se usa el código, **entonces** se entra con una nueva, se
   cierran las demás sesiones y ese código deja de valer.

## ADRs relacionados

- ADR-032: cuentas de usuario con los datos separados por repositorio (`docs/decisions.md`).

## Cómo probarlo a mano

1. Tras actualizar, abrir la app: sale "Crear cuenta" con el aviso. Registrarse y guardar el código. Las
   conversaciones de antes están en la barra lateral.
2. Cerrar sesión, entrar con la contraseña mal (error en el formulario) y luego bien.
3. En otro navegador, registrar una segunda cuenta: no ve conversaciones, memoria ni correcciones.
4. Cerrar sesión, "He olvidado la contraseña", usar el código y comprobar que el otro navegador vuelve a
   "Iniciar sesión".
5. En "Cuenta": cambiar la contraseña y cerrar una sesión.
