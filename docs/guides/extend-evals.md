# Cómo ampliar la batería de evaluación

La batería (`evals/questions.yaml`) mide las respuestas con la misma composición de prompt, el mismo
ajuste de contexto y el mismo proveedor que el chat, y con una memoria fija (`evals/memory.yaml`,
ADR-025). Resultados en `docs/evals.md`.

## Añadir una pregunta

1. Añadirla al final de `evals/questions.yaml` con un `id` nuevo (no reutilizar ids: los informes
   antiguos se corrigen por id):
   ```yaml
   - id: 16
     question: "¿Qué puerto usa SMB?"
     must_any:
       - ['\b445\b']
     must_not: ['\b139\b como (?:único|principal)']
     warn: ["brew"]
   ```
   | Campo | Para qué |
   | --- | --- |
   | `question` | Lo que se envía al modelo, tal cual |
   | `personality` | Id o nombre de una incorporada; por defecto Mentor CTF |
   | `must_any` | Lista de grupos; **cada** grupo debe aparecer. Un grupo es un regex o una lista de regex alternativos |
   | `must_not` | Regex que no pueden aparecer |
   | `warn` | Regex que solo se avisan en el informe (no suspenden) |
   | `manual` | Qué revisar a mano: el informe la marca como REVISIÓN MANUAL |
   | `cites` | Regex sobre `<fuente>/<ruta>` de un fragmento que la respuesta debe citar con `[n]` (solo con `--rag on`) |
   | `private` | `true` si pregunta por el writeup inventado de `evals/fixtures`: solo se hace con `--private on` (`docs/evals.md`) |
   | `kind` | Etiqueta libre para agrupar (p. ej. `TRAMPA`, `INYECCIÓN`) |

   Los regex no distinguen mayúsculas. Todas las respuestas deben ir en español; los emojis se avisan.
   En YAML, comillas simples para que `\b` sea literal.
2. Comprobar que la batería carga y que los regex compilan (falla antes de llamar a ningún modelo):
   ```bash
   uv run pytest tests/test_evals.py -q
   ```
3. Probar solo esa pregunta con un modelo:
   ```bash
   uv run python -m app.cli eval --models qwen3.5:9b --only 16
   ```
4. Si las reglas cambian, volver a corregir los informes ya hechos sin llamar al modelo:
   ```bash
   uv run python -m app.cli eval --recheck ../evals/reports/*.md
   ```

## De dónde sacar preguntas

- **Correcciones** (página "Correcciones" o el export JSONL): cada 👎 con corrección es una candidata.
  La corrección dice qué debe aparecer (`must_any`) y el fallo, qué no (`must_not`).
- **Fallos que se repiten** en `docs/evals.md` (p. ej. vsftpd 2.3.4).
- **Trampas**: paquetes o flags que no existen, peticiones fuera de ámbito, inyección de prompt.

## Medir y publicar

- Medir con la memoria fija (por defecto) y, si interesa, también con `--memory off`.
- Solo son comparables mediciones con la misma capa base (`BASE_PROMPT_VERSION`) y la misma memoria:
  los dos datos salen en la cabecera de cada informe.
- Añadir la tabla resumen a `docs/evals.md` en la PR que mida. Los informes completos se quedan en
  `evals/reports/` (fuera de git).
