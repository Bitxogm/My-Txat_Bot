# Spec: sesiones de lab (Fase 5, PR 2A)

Estado: aprobada por Void (2026-12-29)

Desarrolla una parte de `docs/specs/lab-assistant.md`, que sigue mandando en lo que aquí no se diga. Depende de la
PR #126: usa su validación de objetivos (`domain/lab/targets.py`).

## Objetivo

Que cada usuario pueda crear por API labs con sus objetivos autorizados y abrir chats dentro de ellos, sin que esos
chats se envíen nunca a un modelo de la nube.

## Fuera de alcance

- **PR 2B**: permitir la nube en un lab (quitar «solo local»), cambiar la marca con una respuesta en curso, cancelar las
  respuestas al borrar un lab, y las correcciones de un lab como `local`.
- **PR 3**: bloques `<laboratorio>` y `<salida>`, retención y tarjetas. Hasta entonces, el modelo no recibe ni los
  objetivos ni las notas, y **un chat de lab no comprueba los comandos**.
- **PR 4**: la interfaz. En esta PR no cambia el frontend.
- Mover un chat a un lab, o sacarlo de él.

## Datos (migración v12)

Cada PR trae solo las tablas y columnas que usa. `local_only` llega en la 2B, la salida pegada y las sugerencias en la 3,
y los borradores en la 5.

```sql
CREATE TABLE labs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_labs_user ON labs (user_id, updated_at DESC);
CREATE TABLE lab_hosts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_id TEXT NOT NULL REFERENCES labs (id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('target', 'own')),
    kind TEXT NOT NULL CHECK (kind IN ('ip', 'range', 'domain')),
    value TEXT NOT NULL,
    CHECK (role = 'target' OR kind = 'ip'),
    UNIQUE (lab_id, role, value)
);
CREATE VIEW lab_saves AS
    SELECT id, user_id, name, notes, created_at, updated_at, '[]' AS hosts FROM labs;
CREATE TRIGGER lab_saves_insert INSTEAD OF INSERT ON lab_saves BEGIN
    INSERT INTO labs (id, user_id, name, notes, created_at, updated_at)
        VALUES (NEW.id, NEW.user_id, NEW.name, NEW.notes, NEW.created_at, NEW.updated_at);
    INSERT INTO lab_hosts (lab_id, role, kind, value)
        SELECT NEW.id, value ->> 'role', value ->> 'kind', value ->> 'value'
        FROM json_each(NEW.hosts) ORDER BY key;
END;
CREATE TRIGGER lab_saves_update INSTEAD OF UPDATE ON lab_saves BEGIN
    UPDATE labs SET name = NEW.name, notes = NEW.notes, updated_at = NEW.updated_at
        WHERE id = OLD.id;
    DELETE FROM lab_hosts WHERE lab_id = OLD.id;
    INSERT INTO lab_hosts (lab_id, role, kind, value)
        SELECT OLD.id, value ->> 'role', value ->> 'kind', value ->> 'value'
        FROM json_each(NEW.hosts) ORDER BY key;
END;
ALTER TABLE conversations ADD COLUMN lab_id TEXT REFERENCES labs (id) ON DELETE CASCADE;
CREATE INDEX idx_conversations_lab ON conversations (lab_id);
CREATE TRIGGER conversation_lab_is_fixed BEFORE UPDATE OF lab_id ON conversations
WHEN NEW.lab_id IS NOT OLD.lab_id BEGIN
    SELECT RAISE(ABORT, 'lab_id is fixed');
END;
CREATE TRIGGER conversation_lab_same_user BEFORE INSERT ON conversations
WHEN NEW.lab_id IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM labs WHERE id = NEW.lab_id AND user_id = NEW.user_id) BEGIN
    SELECT RAISE(ABORT, 'the lab belongs to another user');
END;
```

La vista `lab_saves` se añadió al implementar. Las peticiones comparten una conexión: con varias sentencias, otra podría ver o
confirmar un alcance a medias. Guardar en la vista es una sola sentencia, y sus *triggers* escriben los objetivos.

## API

Todas las rutas piden sesión. Un lab ajeno da 404, igual que uno que no existe.

| Ruta | Qué hace |
| --- | --- |
| `GET /api/labs` | Los labs del usuario, con cuántos chats tiene cada uno |
| `POST /api/labs` | Crea uno. Puede no tener objetivos |
| `GET /api/labs/{id}` | El lab con sus objetivos, sus direcciones y sus chats |
| `PUT /api/labs/{id}` | Sustituye nombre, notas, objetivos y direcciones, todo a la vez |
| `DELETE /api/labs/{id}?conversations=N` | Lo borra con sus chats. `N` es el número que se confirmó |
| `POST /api/conversations` | Admite `lab_id` |
| `GET /api/conversations` | Incluye los chats de lab, con el id y el nombre del lab |

- **Objetivos por confirmar** (IP públicas y dominios que no son de laboratorio): cada uno se envía con `confirmed: true`. Si
  falta, 400 `LAB_TARGET_UNCONFIRMED`, que dice su posición en la lista. No se vuelve a pedir para los ya guardados.
- **Dirección no válida**: 400 `LAB_HOST_INVALID`, también con su posición. Más de 100 labs: 409 `LAB_LIMIT`.
- **Red privada**, la única que no pide confirmar: rangos enteros dentro de `10/8`, `172.16/12`, `192.168/16` o `fc00::/7`.
- **Borrar**: si el número de chats ya no es `N`, 409 `LAB_CHANGED` y no se borra nada. `N` cuenta todos los chats, también los
  borradores sin mensajes. Se borran también los ficheros del disco, se cancela el resumen en curso y se sincronizan las correcciones.
- **Nube**: 409 `LAB_LOCAL_ONLY` al crear el chat y al enviar cada mensaje, antes de guardar o enviar nada. Se decide con las dos
  reglas de siempre (`is_local_model` e `is_remote`), así que un alias de un modelo de la nube también se rechaza.
- **Logs**: ni nombres, ni notas, ni objetivos. Solo números y resultados.

## Pasos

Cada uno deja la app funcionando.

1. Migración v12 y repositorio de labs, con su ámbito de usuario (ADR-032).
2. API de labs: alta, lista, lectura y edición.
3. `lab_id` en los chats: crear, listar y leer.
4. Rechazo de modelos de la nube en los chats de lab.
5. Borrado del lab con sus chats y ficheros.
6. Documentación: arquitectura, seguridad, roadmap y changelog.

## Criterios de aceptación

1. **Dado** un lab con `10.10.11.0/24`, **cuando** se guarda una lista nueva con un objetivo no válido o sin confirmar,
   **entonces** la API lo rechaza y el lab conserva entera la lista anterior.
2. **Dado** un chat de un lab, **cuando** se intenta crear o enviar un mensaje con un modelo de la nube (también un alias),
   **entonces** responde 409 `LAB_LOCAL_ONLY`, el proveedor no recibe el mensaje y no se guarda nada.
3. **Dados** dos usuarios, **cuando** uno usa el lab del otro por cualquier ruta, **entonces** recibe 404 y no cambia nada.
   Tampoco puede crear un chat con su `lab_id`.
4. **Dado** un lab con dos chats y un fichero, **cuando** se borra confirmando 2, **entonces** no quedan chats, mensajes ni
   ficheros en el disco. Si se confirmó otro número, no se borra nada.

Además, un chat sin lab no cambia: mismo mensaje al modelo, mismos eventos y mismo texto guardado. Las rutas nuevas van
en `CASES` de `tests/test_user_isolation.py`, y la migración se prueba sobre una base v11 con datos.

## Riesgos

- **Una corrección hecha en un chat de lab aún puede ir a la nube** desde otro chat, si está encendido el interruptor de
  fuentes privadas. Se cierra en la 2B. Hasta entonces, sin datos reales en los labs de desarrollo.
- **Los labs están a medias hasta la PR 4**: no se publica ninguna versión para la Kali antes. Un arreglo urgente se decide
  en ese momento.
- La v12 es automática e irreversible: hace falta una copia antes de actualizar.

## Provisional

Valores que propone esta spec, porque no estaban decididos:

- 100 labs por usuario, nombre de 80 caracteres, notas de 4000 y 10 direcciones propias.
- Si la personalidad elegida trae un modelo de la nube, crear el chat en el lab falla con 409 y hay que elegir uno local.
  No se cambia de modelo sin avisar.

## ADRs relacionados

- ADR-031: asistente Kali que solo sugiere.
- ADR-032: datos separados por usuario en el repositorio.
- Sin ADR nuevo.

## Cómo probarlo a mano

Con la app de desarrollo y la sesión iniciada, desde `http://localhost:5173/api/docs`:

1. Crear un lab con `10.10.11.0/24` y leerlo.
2. Repetir con `8.8.8.8` sin confirmar: 400. Con `confirmed: true`, se guarda.
3. Crear un chat con ese `lab_id` y enviar un mensaje con un modelo local: responde. El chat sale en la barra lateral.
4. Enviar otro con un modelo de la nube: 409.
5. Borrar el lab confirmando 1 chat: el chat desaparece de la barra lateral.
