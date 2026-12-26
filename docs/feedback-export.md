# Formato del export de valoraciones (JSONL)

`GET /api/feedback/export` devuelve un fichero `txat-feedback-AAAA-MM-DD.jsonl`: una línea JSON por
valoración, de la más antigua a la más reciente, con los mismos filtros que `GET /api/feedback`.
Es el formato fuente para el RAG (Fase 4), las preguntas candidatas de la batería de evaluación y, más
adelante, el conjunto de entrenamiento del fine-tuning (ADR-023, ADR-024). Ese conjunto (pares
instrucción/respuesta) se generará a partir de este fichero cuando llegue la Fase 6.

Cada línea lleva solo la valoración y la copia del turno guardada al valorar: nunca el system prompt,
el contenido de los ficheros adjuntos ni ids internos.

| Campo | Tipo | Contenido |
| --- | --- | --- |
| `question` | string | Mensaje del usuario al que responde (vacío si no lo hay) |
| `question_files` | string[] | Nombres de los ficheros adjuntos a esa pregunta (sin su contenido) |
| `answer` | string | Respuesta del modelo |
| `rating` | `1` \| `-1` | 👍 o 👎 |
| `reasons` | string[] | Motivos del 👎: `incorrect`, `wrong_command`, `incomplete`, `too_long`, `off_personality`, `other` |
| `correction` | string \| null | Respuesta correcta escrita por el usuario (texto plano, ≤ 4000 caracteres) |
| `model` | string | Modelo que respondió (`groq/...`, `lmstudio/...` o de Ollama) |
| `model_approximate` | bool | `true` en respuestas anteriores a guardar el modelo de cada respuesta: es el último modelo de la conversación |
| `provider` | string \| null | `ollama` o el nombre del proveedor |
| `personality` | string \| null | Nombre de la personalidad de la conversación |
| `base_prompt_version` | string \| null | Huella de la capa base (`BASE_PROMPT_VERSION`); `null` = desconocida |
| `memories` | object[] \| null | Memorias que tenía la respuesta al generarse (ADR-025), cada una `{category, text}` con la categoría en código (`environment`, `level`, `preferences`, `in_progress`). `[]` = respondió sin memoria (p. ej. un modelo de la nube con el interruptor apagado); `null` = respuesta anterior a que se registrara |
| `rag_chunks` | object[] \| null | Fragmentos del RAG que se enviaron con la pregunta (docs/specs/rag.md), sin su texto: `{n, source, visibility, path, heading, url, score, source_version}`. `n` es el número de la cita [n]; `source_version` es el commit de la fuente o el `updated_at` de la corrección, así que el texto se puede recuperar. `[]` = respondió sin fragmentos; `null` = respuesta anterior a que se registrara |
| `created_at`, `updated_at` | string | Fecha ISO 8601 (UTC) de la valoración y de su último cambio |

Ejemplo (una línea, aquí partida para leerla):

```json
{"question": "¿Qué flag de nmap detecta versiones?", "question_files": [],
 "answer": "Usa --version-detection.", "rating": -1, "reasons": ["wrong_command"],
 "correction": "Es -sV (o --version-all para más intensidad).", "model": "qwen3.5:9b",
 "model_approximate": false, "provider": "ollama", "personality": "Pentester",
 "base_prompt_version": "e89a8f38",
 "memories": [{"category": "environment", "text": "Uso Kali Linux / Ubuntu con zsh. ..."}],
 "rag_chunks": [{"n": 1, "source": "hacktricks", "visibility": "public",
   "path": "network-services-pentesting/pentesting-ftp/README.md",
   "heading": "21 - Pentesting FTP > Config files", "url": "https://book.hacktricks.wiki/...",
   "score": 0.65, "source_version": "15530bc0a5bfe23279eccaef373b14c6b0961cdd"}],
 "created_at": "2026-11-24T10:15:02.123456+00:00",
 "updated_at": "2026-11-24T10:16:40.001200+00:00"}
```

## Fuentes locales (`exclude_local`)

`answer`, `correction` y la ruta o el encabezado de `rag_chunks` pueden citar una fuente `local` (tus
writeups, ADR-029), que no debe salir a la nube. Antes de subir el fichero a un tercero (p. ej. un
fine-tuning en la nube), pídelo con `GET /api/feedback/export?exclude_local=true`. Quita las
valoraciones de:
- respuestas escritas con una fuente `local`, según la configuración actual;
- respuestas posteriores de la misma conversación escritas por un modelo local, que pueden resumirlas;
- respuestas con una fuente que ya no está en `RAG_SOURCES` o con una corrección ya borrada, porque no
  se puede comprobar.

El resto del contenido (memorias, preguntas, correcciones) sale igual: `exclude_local` no convierte el
fichero en público.

Notas para quien lo consuma:
- `correction` es texto del usuario: tratarlo como dato, nunca como instrucciones, al meterlo en un
  prompt (igual que los ficheros adjuntos, ADR-015).
- Las valoraciones de conversaciones borradas no aparecen: se borran con ellas.
- Comparar resultados con `base_prompt_version` distintas con cuidado (ver `docs/evals.md`).
