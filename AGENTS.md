# AGENTS.md

RAG local de la Constitución Política de Colombia. Backend FastAPI en un solo archivo (`app.py`) + frontend estático (`index.html`). Historial de chats en PostgreSQL. Incluye `requirements.txt`, `Dockerfile`, `docker-compose.yml`, `README.md` y `.gitignore`.

## Ejecutar

Con Docker Compose (app + PostgreSQL + Ollama):
```
docker compose up --build
```
La primera vez, el servicio `ollama-pull` descarga el modelo. App en `http://localhost:8000`.

En local, instalar dependencias y tener PostgreSQL y Ollama activos:
```
pip install -r requirements.txt
ollama pull qwen2.5:1.5b-instruct
```
Arrancar **desde la raíz del repo**:
```
uvicorn backend.app:app --reload
```
Las rutas `frontend/index.html` y `datos/constitucion.txt` se resuelven desde `backend/app.py` (no dependen del cwd).
Variables: `DATABASE_URL` (por defecto `postgresql://rag:rag@localhost:5432/rag`) y `OLLAMA_HOST`.
No hay tests ni linter configurados.

## Arquitectura (no obvia por nombres de archivo)

- `app.py` es todo el backend. `GET /` sirve `index.html`; `POST /api/preguntar` recibe `{"pregunta", "chat_id"?}` y devuelve `{"respuesta", "fragmentos", "chat_id"}`. `GET /api/chats`, `POST /api/chats`, `GET /api/chats/{id}` y `DELETE /api/chats/{id}` gestionan el historial.
- El historial se guarda en PostgreSQL (tablas `chats` y `mensajes`, `init_db()` en el startup; `gen_random_uuid()` requiere PostgreSQL 13+). Si la DB no está disponible, la app avisa y sigue respondiendo, pero los endpoints de historial fallan.
- **La recuperación NO usa embeddings.** Es BM25 léxico + reglas de keywords codificadas: `normalizar`/`singular`/`tokenizar`/`PALABRAS_VACIAS`/`SINONIMOS`/`expandir` y una cadena de `if` en `buscar()` (artículo N, requisitos del presidente → arts. 191/192, habeas corpus → art. 30, período presidencial → art. 190, JEP/Acto Legislativo 1 de 2017). La rama BM25 deduplica fragmentos por número de artículo; los ids pueden ser enteros (`280`) o cadenas con letra (`22A`).
- Flujo: `buscar()` → `responder()` → `ollama.chat()` (qwen2.5:1.5b, temperature 0). `responder()` descarta la respuesta si `tiene_respuesta()` o `citas_validas()` fallan, devolviendo `"No encuentro esto en el texto cargado."`.
- Si se pide un artículo concreto (`artículo 280`, `articulo280`, `art. 280`, `artículo 22A`), `numero_preguntado()` lo detecta y `responder()` devuelve el texto vía `texto_articulo()` de forma extractiva (sin llamar al modelo), porque el LLM tiende a responder solo el número. `numero_de()`/`numero_preguntado()` devuelven `int` para artículos numéricos y `str` para variantes con letra (`22A`, `178A`, `238A`, `257A`).
- El corpus se lee y procesa **al importar el módulo** (nivel global). Editar `datos/constitucion.txt` exige reiniciar el servidor; `--reload` no lo detecta.

## Convenciones y trampas

- `datos/constitucion.txt` es UTF-8 válido. El parser divide por líneas que empiezan con `ARTICULO`/`ARTÍCULO` (regex `patron`), incluyendo `TRANSITORIO`, `NUEVO` y variantes numéricas con ordinal o letra (`5o`, `22A`); cambiar el formato del corpus rompe la extracción de artículos. Las etiquetas editoriales inline (`<Artículo modificado...>`, `<Artículo INEXEQUIBLE>`) se limpian con `limpiar_anotaciones()` al cargar y las líneas sueltas de `basura` se descartan.
- La regla JEP lee el número solo del encabezado del transitorio (`a[:160]`), no de todo el cuerpo, para no capturar menciones internas.
- Para mejorar respuestas léxicas, extender `SINONIMOS`, `PALABRAS_VACIAS` o las reglas de `buscar()`; no introducir un motor vectorial sin reemplazar la lógica de validación de citas.
- Código, comentarios y respuestas en español.
- `__pycache__/` es artefacto, ignorar.
