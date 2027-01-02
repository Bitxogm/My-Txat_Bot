# Roadmap

Cada fase se divide en tareas pequeñas. Una tarea = una rama = una PR.

## Fase 0: Fundaciones (cerrada)
- [x] Estructura de carpetas
- [x] Ficheros base: .gitignore, .editorconfig, .env.example, configs de lint/format
- [x] Esqueleto de Docker Compose (log rotation, perfil ollama con GPU)
- [x] README, CLAUDE.md y docs (arquitectura, roadmap, decisiones, seguridad)

## Fase 1: Chat mínimo (cerrada)
- [x] Backend FastAPI: config, logging, request id, handler global de errores, `/api/health`
- [x] Dockerfile del backend
- [x] Proveedor Ollama: listar modelos y chat con streaming (SSE)
- [x] Scaffold frontend (Vite + React + TS + Tailwind + shadcn/ui + Sonner)
- [x] Cliente API único con mapeo de errores
- [x] Pantalla de chat con selector de modelo
- [x] Dockerfile del frontend (build + nginx)
- [x] Login de un solo usuario (cookie httpOnly)
- [x] Persistencia de conversaciones en SQLite

## Fase 2: Personalidad y ficheros (cerrada)
- [x] Personalidades editables (system prompt + parámetros)
- [x] Catálogo de fuentes OSINT para el Auditor de Huella Digital (ADR-014)
- [x] Ficheros adjuntos de texto y PDF (ADR-015)
- [x] Imágenes para modelos con visión (ADR-016)
- [x] PWA instalable con shell offline (ADR-017)

## Fase 3: Personalización (memoria y valoraciones)
Objetivo: un modelo que "aprende" de Void con el uso. Orden acordado: memoria → conocimiento → entrenamiento.

**Mejora de las respuestas** (ADR-023): los pesos del modelo no cambian con el uso; lo que mejora es el sistema alrededor. Orden: RAG → correcciones → verificación de comandos → fine-tuning. Las tareas marcadas *(mejora)* en esta fase y las siguientes forman esta línea.

- [x] Aviso de límite de uso (429) de un proveedor, con el tiempo de espera y la opción de seguir con el modelo local (probado a mano con Groq)
- [x] Memoria persistente ([spec](specs/persistent-memory.md)): datos sobre el usuario, su entorno, nivel, preferencias y reto en curso que se inyectan en cada conversación. Primera versión manual: página "Memoria", botón "Recordar" y avisos con modelos de la nube (nada se guarda sin visto bueno)
  - [ ] Segunda versión: el modelo propone recuerdos y Void los aprueba, edita o descarta (fuera del alcance de la primera)
- [x] *(mejora)* Valoraciones 👍/👎 por respuesta; en 👎, motivos y la corrección escrita, con la página "Correcciones" y el export JSONL ([formato](feedback-export.md), ADR-024). Se guardan desde ya; se aprovechan en la Fase 4
- [ ] Exportación del dataset (respuestas buenas y corregidas) para el fine-tuning: el formato de entrenamiento (pares instrucción/respuesta) se derivará del JSONL de las valoraciones

- [x] Cuentas de usuario ([spec](specs/user-accounts.md), ADR-032): registro, inicio de sesión, código de recuperación y sesiones desde el navegador, y datos separados por usuario. Sustituye al login anterior (PR #124)
- [x] (sustituido) Login sin tocar ficheros ([spec](specs/first-run-auth.md), ADR-026): asistente de primer arranque con código de un solo uso, cambio de contraseña en la página "Cuenta", `app.cli reset-password` como rescate e importación de las credenciales del `.env`

### Pendientes de UX
Spec: [ux-sidebar-contrast](specs/ux-sidebar-contrast.md).
- [x] Barra lateral colapsable (botón y Ctrl+B en escritorio, se recuerda; panel superpuesto en móvil)
- [x] Revisión de contraste de colores WCAG AA, en modo claro y oscuro (comprobada en CI por `theme-contrast.test.ts`)

## Fase 4: Conocimiento
Objetivo: respuestas basadas en documentación real, con citas de los fragmentos usados (ADR-023, ADR-027).

- [x] **4.1 Base** (v0.3.0) ([spec](specs/rag.md)): embeddings locales con `embeddinggemma:300m` en Ollama, ChromaDB embebido en `data/rag/`, RAG automático en cada mensaje por encima de un umbral (con interruptor por conversación en el compositor), como mucho ~2000 tokens de fragmentos descontados del historial, fragmentos como datos en el mensaje del usuario, fuentes públicas/privadas (las privadas solo a modelos locales salvo interruptor), citas [n] con lista de fuentes desplegable, fragmentos usados guardados en cada respuesta, su valoración y el export, y `eval --rag on|off` con la P9 como pregunta testigo. Fuentes: *(mejora)* las correcciones de los 👎 (privadas) y HackTricks (pública, fijada a un commit). Comandos `app.cli rag-index` y `rag-update`
- [x] **4.2 Más fuentes** ([spec](specs/rag-sources.md), ADR-029): GTFOBins, OWASP WSTG/MASTG, páginas man (lista blanca) y writeups propios (visibilidad `local`, nunca a la nube), con un cargador por formato; scripts del host dejan cada fuente en `data/rag/sources/`. PR #103-#108 y batería P21-P25 (PR #110): sin regresiones en P1-P20, irrelevantes de 17 a 13, y las cinco preguntas nuevas correctas, aunque solo 2 o 3 citan su fuente en cada pasada (`docs/evals.md`, 2026-12-26)
- [x] **4.3 Búsqueda híbrida** ([spec](specs/rag-hybrid.md), ADR-028): semántica + palabras exactas (flags, puertos, CVE) con FTS5 y RRF, anclas, suelo de contenido pegado, correcciones léxicas en memoria y citas [n] consistentes (cierra el criterio 1 de la 4.1). Irrelevantes de 40 a 15 frente a #91, citas del 33 % al 71 %, umbrales calibrados (`docs/evals.md`, 2026-12-18)
- [ ] **4.4 Búsqueda web** (opcional, **aparcada** el 2026-12-27 para pasar al asistente Kali): SearXNG como servicio propio en el Compose
- [x] **4.5 Compactar resumiendo** ([spec](specs/history-summary.md), ADR-030): al recortar el historial (ADR-018), resumir lo antiguo en lugar de descartarlo. PR #113-#119. En conversaciones que no caben, el modelo recuerda lo del principio en 16 y 17 de 18 respuestas, frente a 0 sin resumen (`docs/evals.md`, 2026-12-27)
- [x] *(mejora)* Búsqueda: encontrar una página de WSTG por su código (`WSTG-ATHZ-04`) (PR #111)
- [ ] *(mejora)* Búsqueda: contar el nombre del fichero como término exacto en los writeups (`docs/evals.md`, 2026-12-26)
- [ ] Restos de memoria que Chroma escribe en sus ficheros de vectores (`docs/security.md`): revisar con cada versión de `chromadb`
- [ ] *(mejora)* Las correcciones se convierten en preguntas candidatas para la batería de evaluación
- [ ] Indexar conversaciones marcadas como útiles

## Fase 5: Asistente Kali (actual)
Objetivo: acompañar un lab autorizado proponiendo comandos, con el alcance comprobado por código (ADR-031).

- [ ] **5.1 Solo sugiere** ([spec](specs/lab-assistant.md); en curso: hechas la comprobación del alcance, a falta de la tabla de evasión y las pruebas generativas, y la [2A](specs/lab-sessions.md), labs por API; sin más versiones para la Kali hasta la PR 4, tras la v0.8.0): sesiones de lab con objetivos autorizados, sugerencias con objetivo, riesgo y copiar, salida pegada como datos, modo solo local y borrador de writeup. Txat no ejecuta nada
- [ ] **5.2 Ejecución con confirmación** (v2, con su propia spec): solo tras confirmación explícita, en entorno aislado, con registro
- [ ] *(mejora, con la 5.2)* Verificación de comandos: antes de sugerir uno, comprobar en el entorno aislado con `--help`/`man` que la herramienta y sus flags existen; si no, avisar en vez de inventar

## Fase 6: Modelo propio (fine-tuning)
Cuando haya unos cientos de ejemplos valorados.
- [ ] *(mejora)* QLoRA con Unsloth en el Aorus (RTX 3060, desde la Kali) de un modelo base de 7-9B, con las preguntas y correcciones acumuladas (Fases 3 y 4). Solo cuando haya datos suficientes
  - Stack previsto ([nota](research/fine-tuning-stack.md)): PyTorch + Transformers + PEFT (LoRA) + bitsandbytes (QLoRA) + TRL (`SFTTrainer` sobre el JSONL de valoraciones), con Unsloth como primera opción en la RTX 3060. Salida en GGUF a Ollama como `txat-void:vN`, comparada con el modelo base en la batería y descartada si sale peor. Descartados TensorFlow y scikit-learn para entrenar; scikit-learn sí para analizar el dataset
- [ ] Importación a Ollama como modelo propio versionado (`txat-void:vN`), comparable con el original y reversible
- [ ] Si Ollama añade Qwen3.8-Flash-Next u otro MoE mayor a su biblioteca, probarlo con `ollama pull` y la batería frente a `qwen3.6:35b-a3b`, sin cambiar de motor ([Plan B](research/moe-offload.md#plan-b))

## Fase 7: Extras
- [ ] Voz: faster-whisper (STT) + Piper (TTS)
- [x] Backups automáticos de `data/`: `scripts/backup.sh` (base de datos, uploads e índice del RAG) y su guía de cron en `docs/deploy.md`. Queda programar el cron en la Kali

## Despliegue
El despliegue es en la Kali del Aorus (RTX 3060 12 GB, 64 GB de RAM; `docs/deploy.md`). El Acer está parado.
- [x] ~~Ampliar el Acer a 32 GB de RAM~~: ya no aplica. Con los 64 GB del Aorus, `qwen3.6:35b-a3b` (22 GB, expertos en RAM) cabe junto al sistema y Docker (`docs/research/moe-offload.md`)
