# Constitución & Derecho — RAG local

Asistente jurídico local sobre la **Constitución Política de Colombia**. Responde preguntas usando únicamente el texto del corpus cargado, cita los artículos y muestra los fragmentos utilizados. La recuperación es **léxica (BM25 + reglas)**, sin embeddings, y la generación usa un LLM local vía **Ollama**. El historial de conversaciones se guarda en **PostgreSQL**.

## Características

- Respuestas ancladas al corpus con validación de citas y fallback explícito: `No encuentro esto en el texto cargado.`
- Consulta extractiva por artículo exacto (`artículo 280`, `art. 22A`, etc.), sin pasar por el LLM.
- Soporte de artículos con letra (`22A`, `178A`, `238A`, `257A`) y de transitorios.
- Reglas para preguntas frecuentes: requisitos del presidente, habeas corpus, período presidencial y JEP (Acto Legislativo 1 de 2017).
- Historial persistente de chats y mensajes en PostgreSQL.
- UI estática servida por FastAPI (sin build de frontend).
- Despliegue con Docker Compose: app + PostgreSQL + Ollama.

## Stack

- Python 3.12 · FastAPI · Uvicorn
- Ollama · `qwen2.5:1.5b-instruct`
- PostgreSQL 16
- HTML/CSS/JS estático

## Estructura

```
backend/app.py          # backend completo (corpus, BM25, reglas, API, Postgres)
backend/__init__.py     # paquete backend
frontend/index.html     # frontend estático
datos/constitucion.txt  # corpus (UTF-8)
requirements.txt
Dockerfile
docker-compose.yml
.dockerignore
.gitignore
AGENTS.md               # notas de arquitectura para agentes
README.md
```

## Requisitos

- **Docker + Docker Compose v2** (recomendado), o
- **Python 3.12+**, PostgreSQL y Ollama instalados localmente.

## Inicio rápido con Docker

```bash
docker compose up --build
```

- La primera vez, el servicio `ollama-pull` descarga el modelo; puede tardar varios minutos. Espera a que termine antes de hacer preguntas generadas (`docker compose logs -f ollama-pull`).
- Abrir: <http://localhost:8000>
- Puertos: app `8000`, PostgreSQL `5432`, Ollama `11434`.
- Detener: `docker compose down`
- Detener y borrar datos (Postgres y modelo): `docker compose down -v`

## Ejecución local

1. Crear entorno e instalar dependencias:

```bash
python -m venv .venv
# Windows (PowerShell)
.venv\Scripts\Activate.ps1
# Linux/macOS
# source .venv/bin/activate

pip install -r requirements.txt
```

2. Tener PostgreSQL disponible (puede usarse solo el servicio `db` del compose):

```bash
docker compose up -d db
```

La conexión por defecto es `postgresql://rag:rag@localhost:5432/rag`.

3. Iniciar Ollama y descargar el modelo:

```bash
ollama serve
ollama pull qwen2.5:1.5b-instruct
```

4. Arrancar **desde la raíz del repo**:

```bash
uvicorn backend.app:app --reload
```
Las rutas `frontend/index.html` y `datos/constitucion.txt` se resuelven desde `backend/app.py`, por lo que no dependen del directorio de trabajo (aunque se recomienda ejecutar desde la raíz).

5. Abrir: <http://127.0.0.1:8000>

## Variables de entorno

| Variable       | Valor por defecto                              | Descripción                                                |
| -------------- | ---------------------------------------------- | ---------------------------------------------------------- |
| `DATABASE_URL` | `postgresql://rag:rag@localhost:5432/rag`      | Cadena de conexión a PostgreSQL. En Docker: `postgresql://rag:rag@db:5432/rag`. |
| `OLLAMA_HOST`  | (lo resuelve el cliente Ollama)                | URL del servicio Ollama. En Docker: `http://ollama:11434`. |

## API

| Método   | Ruta                | Descripción                                                        |
| -------- | ------------------- | ------------------------------------------------------------------ |
| `GET`    | `/`                 | Sirve la interfaz (`index.html`).                                  |
| `POST`   | `/api/preguntar`    | Body `{"pregunta": "...", "chat_id": "opcional"}`. Devuelve `respuesta`, `fragmentos` y `chat_id`. |
| `GET`    | `/api/chats`        | Lista las conversaciones guardadas.                                |
| `POST`   | `/api/chats`        | Crea una conversación. Body opcional `{"titulo": "..."}`.          |
| `GET`    | `/api/chats/{id}`   | Devuelve una conversación con sus mensajes.                        |
| `DELETE` | `/api/chats/{id}`   | Elimina una conversación.                                          |

Ejemplo:

```bash
curl -X POST http://localhost:8000/api/preguntar \
  -H "Content-Type: application/json" \
  -d '{"pregunta":"¿Cuánto dura el periodo presidencial?"}'
```

## Cómo funciona

1. **Carga del corpus** (al importar `app.py`): se separa por encabezados `ARTICULO`/`ARTÍCULO`, incluyendo `TRANSITORIO`, `NUEVO` y variantes como `5o` o `22A`. Se descartan líneas editoriales sueltas y se limpian etiquetas inline (`<Artículo modificado...>`, `<Artículo INEXEQUIBLE>`).
2. **Recuperación léxica**: BM25 sobre tokens normalizados (sin tildes, singularizados) + sinónimos + palabras vacías. Los fragmentos se deduplican por artículo.
3. **Reglas codificadas** en `buscar()`: artículo N, requisitos del presidente (arts. 191/192), habeas corpus (art. 30), período presidencial (art. 190) y JEP (transitorios 5/12/15/19 del Acto Legislativo 1 de 2017).
4. **Artículo exacto**: si la pregunta pide un artículo concreto, se devuelve su texto de forma extractiva (sin LLM).
5. **Generación**: `ollama.chat()` con `temperature 0` y `num_ctx 4096`, restringido al contexto recuperado. Si la respuesta cita artículos no presentes o no hay contexto suficiente, se devuelve el mensaje de fallback.
6. **Persistencia**: al iniciar se crean las tablas `chats` y `mensajes` si no existen. Si la base de datos no está disponible, la app avisa y sigue respondiendo, pero los endpoints de historial fallan.

## Corpus

- `datos/constitucion.txt` es UTF-8 válido.
- Contiene **384 artículos** (380 numéricos + `22A`, `178A`, `238A`, `257A`) y **112 transitorios**.
- Incluye reformas hasta el **Acto Legislativo 01 de 2025** (art. 65). Verificado contra la página oficial de Actos Legislativos de la Presidencia.
- El corpus se procesa **al importar el módulo**: si lo editas, reinicia el servidor (`--reload` no detecta cambios en el `.txt`).
- Mantén el formato de encabezados (`ARTICULO ...` / `ARTÍCULO ...`) para no romper el parser.

## Desarrollo

- No hay tests ni linter configurados. Verificación mínima:

```bash
python -m py_compile app.py
```

- Para mejorar la recuperación léxica, extiende `SINONIMOS`, `PALABRAS_VACIAS` o las reglas de `buscar()` en `app.py`.
- Revisa `AGENTS.md` para notas de arquitectura y trampas del proyecto.

## Notas y limitaciones

- Las respuestas generadas requieren Ollama activo y el modelo descargado; las consultas por artículo exacto funcionan sin LLM.
- Al no usar embeddings, preguntas muy alejadas del vocabulario constitucional pueden caer en el fallback.
- No incluye autenticación; está pensado para uso local/educativo.
