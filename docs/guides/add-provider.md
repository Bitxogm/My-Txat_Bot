# Cómo añadir un proveedor

Un proveedor compatible con OpenAI (Groq, OpenRouter, un LM Studio o llama.cpp en otra máquina…) se
añade **solo con configuración**, sin tocar código (ADR-019). Sus modelos salen en el selector como
`<nombre>/<modelo>`. Los modelos locales que comparten la GPU con Ollama van en Ollama, no como
proveedor (ADR-020).

## Pasos

1. Elegir un nombre en minúsculas, solo letras y dígitos (va en el nombre de las variables). `ollama`
   está reservado. Ejemplo: `openrouter`.
2. Añadirlo a `PROVIDERS` en `backend/.env` (separados por comas):
   ```ini
   PROVIDERS=groq,openrouter
   ```
3. Configurarlo con sus variables `PROVIDER_<NOMBRE>_*` (en mayúsculas):
   ```ini
   PROVIDER_OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
   PROVIDER_OPENROUTER_API_KEY=...
   PROVIDER_OPENROUTER_MODELS=meta-llama/llama-4-scout,qwen/qwen3-32b
   PROVIDER_OPENROUTER_VISION_MODELS=meta-llama/llama-4-scout
   PROVIDER_OPENROUTER_CONTEXT_TOKENS=6000
   ```
   | Variable | Obligatoria | Para qué |
   | --- | --- | --- |
   | `_BASE_URL` | sí | URL de la API compatible con OpenAI, con `/v1` si el servidor lo usa |
   | `_API_KEY` | no | Sin ella no se envía la cabecera `Authorization` |
   | `_MODELS` | no | Lista permitida; vacía = todos los modelos de chat que liste el servidor |
   | `_VISION_MODELS` | no | Los que aceptan imágenes (la API no lo dice) |
   | `_CONTEXT_TOKENS` | no | Presupuesto para ajustar el historial (ADR-018); def. 6000. En un servidor local, el mismo contexto con el que carga el modelo; en uno gratuito, por debajo de su límite de tokens por minuto |
   | `_LOCAL` | no | `true` si corre en tu máquina, la LAN o Tailscale: sin avisos de "sale de tu red" y recibe la memoria (ADR-025). Solo se admite con un host privado |
   | `_REASONING_EFFORT` | no | Se envía como `reasoning_effort` (p. ej. `none` apaga el razonamiento en LM Studio) |
4. Reiniciar el backend (`docker compose up -d backend`, o el `uvicorn` de desarrollo) y comprobar
   que sus modelos aparecen:
   ```bash
   uv run python -m app.cli eval --list-models
   ```
   Si el proveedor falla al listar, se omite con un aviso en el log y los demás siguen funcionando.

## Antes de usarlo

- **Privacidad**: con un proveedor remoto, lo que escribes (mensajes, ficheros, imágenes) sale de tu red.
  La memoria no se le envía salvo que actives el interruptor en "Memoria".
- **Seguridad de la URL**: no puede llevar usuario ni contraseña (usa `_API_KEY`), y con clave a un host
  público tiene que ser `https`.
- **Límites**: un 429 del proveedor llega al chat como `MODEL_RATE_LIMITED`, con el tiempo de espera y
  la opción de seguir con el modelo local por defecto.
- **Medirlo**: `uv run python -m app.cli eval --models openrouter/<id>` y añadir la fila a
  `docs/evals.md` (ver [Cómo ampliar la batería](extend-evals.md)).

## Si necesita código

Solo si el servidor no es compatible con OpenAI (otra API de chat): se implementa el puerto
`LLMProvider` (`backend/app/ports/llm.py`) en un adaptador nuevo en `backend/app/adapters/`, se
registra en `backend/app/adapters/llm_factory.py` y se documenta con un ADR.
