# CLAUDE.md — Txat_bot

Chatbot personal sobre Ollama (local), con proveedores compatibles con OpenAI opcionales (Groq en la nube, LM Studio en local; ADR-012, ADR-019), personalidad configurable y orientado a ayudar en labs/CTF autorizados. App de navegador (PWA), totalmente dockerizada.

## Fase actual
**Fase 4 (conocimiento)**: RAG con citas. La 4.1 está cerrada en v0.3.0 (spec `docs/specs/rag.md`, ADR-027: correcciones y HackTricks, embeddings en Ollama, ChromaDB embebido), la 4.3 (búsqueda híbrida FTS5 + RRF y citas, ADR-028, `docs/specs/rag-hybrid.md`), la 4.2 (más fuentes y visibilidad `local`, ADR-029, `docs/specs/rag-sources.md`) y la 4.5 (compactar resumiendo, ADR-030, `docs/specs/history-summary.md`); queda la 4.4 (búsqueda web, opcional). Fases 0-3 cerradas salvo pendientes anotados en el roadmap (exportación para el fine-tuning, memoria propuesta por el modelo). Después: Kali y modelo propio. Detalle en `docs/roadmap.md`. Actualiza esta línea al cambiar de fase.

## Stack
- **Backend**: Python 3.12, FastAPI (async), pydantic-settings, Ruff, pytest. SQLite (aiosqlite); ChromaDB solo con RAG. pypdf y Pillow para adjuntos, siempre en el proceso aislado.
- **Frontend**: Vite, React, TypeScript (strict), Tailwind, shadcn/ui, Sonner, vite-plugin-pwa, ESLint, Prettier, Vitest.
- **Modelos**: Ollama, servicio aparte. El backend lo alcanza por `OLLAMA_BASE_URL` (puerto 11434, siempre en la misma máquina: en desarrollo (Ubuntu), el Ollama del host en `127.0.0.1`; en la instancia de uso (Kali), el del Compose en `http://ollama:11434`; `host.docker.internal` solo con Docker Desktop). Opcional: varios proveedores compatibles con OpenAI (`PROVIDERS` + `PROVIDER_<NOMBRE>_*`, ADR-019), p. ej. Groq gratuito y LM Studio local (`_LOCAL=true`). `CLOUD_*` está obsoleto.
- **Infra**: Docker Compose. Perfil `ollama` para levantar Ollama local con GPU NVIDIA.

## Estructura
- `backend/app/`: `core/` (config, logging, errores), `api/routes/`, `domain/`, `ports/`, `adapters/` (`ollama`, `openai_compat`, `routing.py`, `sqlite`, `files`). Hexagonal ligera + repository pattern.
- `frontend/src/`: `lib/api/` (cliente único), `components/ui/` (shadcn, generado), `components/`, `features/` (auth, chat, conversations, personalities, osint-sources).
- `ollama/`: `Modelfile` de los modelos importados de Hugging Face, con la plantilla de chat corregida (`docs/deploy.md`, sección 5).
- `docs/`: `architecture.md`, `roadmap.md`, `decisions.md` (ADR), `security.md`, `specs/`, `guides/` (tareas repetibles).
- `data/`: SQLite, uploads y backups. Montado como volumen. Fuera de git.

## Comandos
```bash
docker compose up -d                    # backend + frontend (Ollama remoto)
docker compose --profile ollama up -d   # + Ollama local con GPU
docker compose logs -f backend
docker compose config                   # validar el compose

# backend (desde backend/)
uv sync --extra dev                     # entorno en backend/.venv desde uv.lock
uv run uvicorn app.main:app --reload    # desarrollo local (reiniciar cierra las sesiones)
uv run ruff check . && uv run ruff format --check .
uv run pytest
uv run python -m app.cli reset-password [--username X]  # rescate de la contraseña (en Docker: docker compose exec backend ..., sin -T)
uv run python -m app.cli dev-login      # solo local: usuario aleatorio en la BD + tarjeta de acceso rápido
uv run python -m app.cli eval --models qwen3.5:9b [--think on|off] [--personality Pentester] [--memory fixed|off] [--rag on|off] [--private on] [--relevance-file F]  # batería evals/questions.yaml (+ memoria fija evals/memory.yaml; con RAG, métricas con evals/rag-relevance.yaml) -> evals/reports/ (no va en CI)
uv run python -m app.cli eval --recheck ../evals/reports/<informe>.md [--only 1 2 ...]  # re-corrige sin llamar al modelo (--only: solo resume, no reescribe)
uv run python -m app.cli eval --long --models qwen3.5:9b --personality Pentester --summary on|off  # resumen del historial: evals/long-conversations.yaml (solo locales)
uv run python -m app.cli eval --list-models                            # ids de modelos de todos los proveedores
uv run python -m app.cli rag-search "<pregunta>" [--lexical on|off] [--private on]  # RAG: candidatos y por qué pasan o caen (backend parado; --show-text para ver el texto)
uv run python -m app.cli rag-index [--source X]   # RAG: reconstruye las fuentes y las correcciones (rag-update: solo lo cambiado). Con el backend parado: cerrojo data/rag/chroma.lock
../scripts/rag-fetch.sh hacktricks|gtfobins|wstg|mastg  # en el host: baja una fuente pública al commit fijado, en data/rag/sources (después, rag-update)
../scripts/rag-fetch-man.sh [--dry-run]           # en el host: páginas man de una lista fija, a texto, en data/rag/sources/man
../scripts/rag-sync-writeups.sh <carpeta>         # en el host: copia los writeups propios (visibilidad local: nunca a la nube)

# frontend (desde frontend/)
npm run dev                             # :5173, proxy /api -> VITE_DEV_BACKEND_URL (def. :8000)
npm run lint && npm run format:check && npx tsc -b
npm run test -- --run
npm run build
```
Dependencias Python con uv (`uv add`), siempre con `uv.lock` commiteado.

## Reglas de código
- Backend: todo async; tipado completo; nada de `print`, usar el logger. Config solo vía `core/config.py` (pydantic-settings), nunca `os.environ` suelto.
- El modelo se usa a través del puerto `LLMProvider` (`RoutingLLMProvider` reparte entre Ollama y los proveedores por el prefijo `<nombre>/`). Nada de llamar a Ollama fuera de `adapters/ollama` ni a un proveedor fuera de `adapters/openai_compat`.
- Frontend: prohibido `fetch` fuera de `src/lib/api` (lo bloquea ESLint). Componentes de `components/ui/` no se editan a mano salvo necesidad.
- Sin `any` en TypeScript. Sin secretos ni URLs fijas en el código.
- Docstrings (google) en módulos, clases y funciones públicas del backend (Ruff D100-D104; exentos los métodos de adaptadores, los modelos y conversores de las rutas y los errores) y TSDoc en lo exportado de `src/lib` (ESLint `jsdoc/require-jsdoc`).
- Las decisiones de arquitectura nuevas se registran como ADR en `docs/decisions.md`.
- Prompts (ADR-013, ADR-025): la capa base (`domain/prompts.py`) lleva los límites éticos y no es editable desde la UI. No mover esos límites a una personalidad ni a la memoria. La memoria del usuario va en su bloque `<memoria>` delimitado; nunca a un modelo de la nube sin `send_to_remote`.

## Manejo de errores (convención obligatoria)
- Formato único de error: `{ "error": { "code", "message", "request_id" } }`. Solo `MODEL_RATE_LIMITED` (429) añade `provider` y `retry_after` (segundos o `null`), también en el evento SSE `error` (ADR-019).
- FastAPI: handler global para `HTTPException`, validación y excepciones no controladas. Nunca se devuelve una traza al cliente.
- Middleware de `request_id` (respeta `X-Request-ID`), presente en logs y cabecera de respuesta.
- `GET /api/health`: estado del backend y de Ollama. Lo usa el healthcheck de Docker.
- Frontend: el cliente API mapea 400/422, 401 (a login), 403, 404, 413, 415, 429 y 5xx/red a errores tipados; los errores genéricos salen en un toast de Sonner con el `request_id`.
- Docker: log rotation `json-file` 10 MB x 3 en todos los servicios (anchor `x-logging`).

## Flujo de trabajo
- Una tarea = una rama = una PR. Nada directo a `main`.
- Antes de abrir PR: lint y tests en verde. Usar la skill `/pre-pr`. La CI (`.github/workflows/ci.yml`) repite lo mismo y escanea secretos con gitleaks.
- Reglas por carpeta en `.claude/rules/` (backend, frontend); se cargan solas al tocar esos ficheros.
- Ramas, commits y títulos de PR en inglés. Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`). Ramas `feat/...`, `fix/...`, `chore/...`, `docs/...`.
- Descripciones de PR en español, siguiendo `.github/pull_request_template.md`.
- Funcionalidades nuevas (no fixes ni lo ya hecho): antes de implementar, su spec ligera en `docs/specs/<nombre>.md` (plantilla `docs/specs/_template.md`), enlazada desde el roadmap. `testing-qa` valida contra sus criterios de aceptación además de los tests, y la PR los repasa en "Cómo probarlo".
- Cerrar una tarea o una fase incluye actualizar en la MISMA PR la documentación que afecte: marcar la línea en `docs/roadmap.md` (y la fase "(actual)" si cambia), `docs/architecture.md` si cambió la arquitectura, los ADR si hubo decisión, y `CLAUDE.md` si cambió el stack, los comandos o las reglas. Una PR no se cierra con la documentación desfasada. `testing-qa` y `revisor-pr` lo comprueban como parte de su revisión.

### Ciclo de tarea (automático)
Claude hace ramas, commits, push y PRs sin pedir permiso. Void revisa y mergea; Claude **nunca** mergea.
1. `git switch main && git pull`
2. Crear rama `feat/|fix/|chore/|docs/...` en inglés.
3. Implementar con commits pequeños (Conventional Commits, en inglés).
4. Ejecutar `/pre-pr`. Si algo falla, corregir y volver a ejecutarlo.
5. `git push -u origin <rama>`
6. `gh pr create` con título en inglés y descripción en español según `.github/pull_request_template.md`.
7. `gh run watch` hasta que termine la CI. Si falla, corregir, push y repetir.
8. Avisar a Void con el enlace de la PR y el estado de la CI.
9. Cuando Void diga que ha mergeado: `git switch main && git pull`, borrar la rama local (`git branch -D <rama>`: con squash merge git no la ve como mergeada; comprobar antes que la PR está en `MERGED`) y actualizar "Fase actual" si aplica.

### Versiones
- Etiquetas semánticas `vMAJOR.MINOR.PATCH` en `main`. Antes de 1.0: MINOR para funcionalidades o migraciones de base de datos, PATCH para fixes y documentación. La instancia de uso (Kali del Aorus) solo se actualiza a etiquetas, con `scripts/update.sh <etiqueta>` (`docs/deploy.md`).
- Cada PR añade su línea en `CHANGELOG.md`, sección `[Sin publicar]`, con su número.
- **Las releases las hace Claude enteras** cuando Void pide una versión:
  1. PR `chore(release): vX.Y.Z` (rama `chore/release-vX.Y.Z`) que pasa `[Sin publicar]` a `[vX.Y.Z] - fecha`; el número sale de lo que contiene.
  2. Avisar a Void y esperar a que la mergee (Claude nunca mergea).
  3. Tras el merge, comprobar que la PR está en `MERGED` y: `git switch main && git pull && git tag -a vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z`. La etiqueta va sobre el commit de la release en `main`; nunca se mueve ni se borra una ya publicada.
  4. Dar a Void el resumen para actualizar la Kali: `scripts/update.sh vX.Y.Z` y lo propio de la versión (variables nuevas, pasos manuales, cómo comprobarlo).

`main` está protegida en GitHub (PR obligatoria, checks "Secret scan" y "Backend (Ruff + pytest)", historial lineal, solo squash merge).

## Agentes
| Agente | Se encarga de |
| --- | --- |
| `lider` | Divide cada fase en tareas, delega y reporta |
| `backend` | FastAPI, adaptadores (Ollama, SQLite, Chroma), Dockerfile del backend. En este proyecto el stack es Python, no Express/Prisma |
| `frontend` | Vite + React + shadcn/ui, cliente API, PWA. Aquí no hay Next.js ni Zustand salvo que se decida |
| `seguridad-web` | Obligatorio en login/sesión, subida de ficheros y asistente Kali |
| `testing-qa` | Gate antes de cerrar tarea: pytest + Ruff en backend, Vitest + tsc + ESLint en frontend |
| `revisor-pr` | Revisión de PR en solo lectura |
| `sistemas-linux` | Docker, NVIDIA Container Toolkit, Tailscale, problemas de host |

`mobile` y `telefonia-ia` no aplican a este proyecto.

## Despliegue y hardware
- Un solo equipo, el **Aorus (X570)**: una RTX 3060 de 12 GB y 64 GB de RAM, con arranque dual. La misma 3060 sirve al sistema arrancado; nunca corren los dos a la vez.
  - **Kali** (SSD propio): pruebas y uso. Instancia de uso con todo en Docker (frontend, backend y Ollama con el perfil `ollama`); aquí se acumulan los datos de aprendizaje. Guía: `docs/deploy.md`.
  - **Ubuntu**: desarrollo y diseño, con datos de prueba (`dev-login`) y Ollama en el host en `127.0.0.1`.
- Techo práctico de la GPU: modelos 7-14B cuantizados (Q4/Q5) enteros en la VRAM, un modelo cargado a la vez, contexto moderado. Los MoE grandes (`qwen3.6:35b-a3b`) van a medias con CPU: los 64 GB de RAM les dan sitio, pero son más lentos.
- Todos los modelos locales en **un solo motor, Ollama**, porque comparten la única GPU. Ollama decide qué modelo ocupa la VRAM y cambia entre ellos solo; dos motores (Ollama + LM Studio) no se ven entre sí y el segundo falla por falta de memoria (ADR-020). Un GGUF descargado con LM Studio se importa con un `Modelfile` (`FROM <modelo>.gguf` + `FROM <mmproj>.gguf` para la visión) y `ollama create`.
- La torre **Acer está parada** (sin GPU discreta) y ya no es el host de despliegue. La GTX 1070 de la X570 murió: las medidas de tiempos con ella en `docs/evals.md` y `docs/research/` son de esa GPU.
- Acceso: la LAN de casa (`BIND_ADDR` = IP de LAN). Tailscale es opcional y se decide al desplegar: solo si se quiere acceso desde fuera de casa o HTTPS fácil para instalar la PWA en el móvil.

## Seguridad (trampas activas)
- Repo **público**: nunca commitear `.env`, bases de datos, uploads, modelos, IPs, nombres de host Tailscale reales ni datos personales. Solo `.env.example` con valores vacíos.
- Acceso por la LAN de casa: el frontend se publica en `BIND_ADDR` (IP de LAN), nunca `0.0.0.0` sin decidirlo. Backend y Ollama solo en `127.0.0.1`. Tailscale opcional. Sin puertos abiertos en el router ni túneles públicos en ningún caso.
- Ollama y LM Studio no tienen auth: escuchan solo en `127.0.0.1` (Docker Desktop los alcanza por `host.docker.internal`); nunca en `0.0.0.0` ni con "Serve on Local Network".
- Con un modelo `groq/...` el contenido (mensajes, ficheros, imágenes) sale a un tercero: nada de datos reales ni de clientes; para eso, modelos locales.
- RAG (ADR-029): qué puede ver cada modelo lo decide solo `allowed(visibilidad, nivel)`, y lo guardado pasa antes por `EffectiveVisibility`. Nada de comparar con `"private"` a mano: lo `local` (writeups) no sale nunca a la nube, tampoco por el historial, las correcciones o una vía nueva.
- PWA (ADR-017): el service worker nunca maneja `/api` (sin `runtimeCaching`, `/api` fuera del `navigateFallback`). Solo funciona con HTTPS (p. ej. `tailscale serve` si se adopta Tailscale; nunca `funnel`). La API responde `Cache-Control: no-store` por defecto.
- Login de un usuario (ADR-026): credenciales en la BD (tabla `auth_user`), alta por el asistente con el código `SETUP CODE` del log, hash argon2id, cookie `httpOnly` + `SameSite=Strict`, nada en `localStorage`. La huella del hash se recalcula en cada petición: no cachear credenciales en memoria. Los errores de auth que el usuario debe ver en un formulario son 403/409, nunca 401 (el cliente trata 401 como sesión caducada).
- Asistente Kali: sugiere comandos, **nunca ejecuta sin confirmación explícita**. Uso solo en entornos propios o autorizados.
- Ficheros subidos: límite de tamaño, tipo por contenido (no por el MIME del cliente), nombre generado en el servidor. PDF e imágenes se parsean solo en el proceso aislado (`adapters/files/isolated.py`); las imágenes se recodifican sin metadatos. Su contenido va al modelo como datos en el mensaje del usuario, nunca en el system prompt.
- Contenedores `read_only`, sin capacidades y con `mem_limit` (`docker-compose.yml`): si algo necesita escribir fuera de `/app/data` y `/tmp`, se añade un tmpfs concreto, nunca se quita `read_only`.
