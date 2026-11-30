# Cómo añadir una personalidad incorporada

Las personalidades incorporadas viven en el código y se siembran en la base de datos al arrancar
(ADR-013). Son de solo lectura en la app; el usuario puede duplicarlas para editarlas. Para una
personalidad propia no hace falta nada de esto: se crea desde la página "Personalidades".

## Pasos

1. Definirla en `backend/app/domain/builtin_personalities.py` como `PersonalityFields`:
   ```python
   FORENSE = PersonalityFields(
       name="Forense",
       icon="search",
       description="Analiza evidencias: memoria, disco, logs y línea de tiempo.",
       system_prompt="""Eres un analista forense...""",
       params=GenerationParams(temperature=0.3),
   )
   ```
   - `system_prompt` es la **capa de personalidad**: tono, especialidad y método. Los límites éticos,
     el rigor y el ámbito están en la capa base (`backend/app/domain/prompts.py`) y nunca se repiten
     ni se relajan aquí.
   - `description` (≤ 200) es lo que se ve en el desplegable y en las tarjetas.
   - `params` (`temperature`, `top_p`, `num_ctx`, `default_model`): `None` usa el valor del modelo.
2. Añadirla a `BUILTIN_PERSONALITIES` con un id estable `builtin-<slug>`. El orden del diccionario es
   el de la app; General va primero porque es la de por defecto (ADR-021).
3. Icono: un nombre de [lucide](https://lucide.dev/icons). Si no está en `PERSONALITY_ICONS`
   (`frontend/src/features/personalities/personality-icon.tsx`), añadir su import y su entrada; si
   no, se ve el icono por defecto.
4. Tests: `backend/tests/test_prompts.py` comprueba el número de incorporadas (actualizarlo) y que
   todas se componen sobre la capa base. Añadir un test del método si la personalidad tiene reglas
   propias (como el del Mentor CTF).
5. Documentación: el número de incorporadas en `README.md` y `docs/architecture.md`.
6. Medirla con la batería: `uv run python -m app.cli eval --models <modelo> --personality "<Nombre>"`
   y, si cambia el comportamiento esperado, añadir preguntas (ver
   [Cómo ampliar la batería](extend-evals.md)).

## Qué tener en cuenta

- **Cambiar una incorporada existente** también es editar su `PersonalityFields`: el contenido del
  código gana al arrancar. Las conversaciones ya empezadas conservan su copia (snapshot) y no cambian.
- **No borrar una incorporada sin migración**: las copias y las conversaciones guardan su id; quitarla
  del código no la borra de la base de datos.
- **Necesita el catálogo OSINT** solo si es el Auditor (`needs_osint_catalog`, ADR-014).
