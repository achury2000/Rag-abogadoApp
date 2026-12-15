import os
import re
import math
import time
import uuid
import threading
import unicodedata
from pathlib import Path
from collections import Counter
from contextlib import contextmanager

import ollama
import psycopg2
from psycopg2 import pool
from psycopg2.extras import Json, RealDictCursor
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

# ---------- CONFIG ----------
MODELO = "qwen2.5:1.5b-instruct"
BASE_DIR = Path(__file__).resolve().parent.parent
RUTA_TXT = BASE_DIR / "datos" / "constitucion.txt"
RUTA_INDEX = BASE_DIR / "frontend" / "index.html"

INSTRUCCIONES = (
    "Eres un asistente de derecho constitucional colombiano. "
    "Usa UNICAMENTE el texto del contexto. No uses conocimiento propio. "
    "Cada afirmación debe poder verificarse en el contexto. "
    "Cita el artículo así: 'Artículo X de la Constitución Política' o "
    "'Artículo Transitorio ... del Acto Legislativo ...' si aplica. "
    "Si el contexto no contiene la respuesta, responde solo: "
    "No encuentro esto en el texto cargado. "
    "Responde breve (1–4 líneas). No inventes requisitos, plazos ni números. "
    "No añadas comillas sueltas ni texto fuera de la respuesta."
)

INSTRUCCIONES_GENERAL = (
    "Eres un asistente de orientación práctica para Colombia. "
    "Responde con pasos claros y concretos. "
    "Si la pregunta trata de un accidente de tránsito o choque, guía así: "
    "1) seguridad y salud (valora heridos y llama a 123 si hay heridos), "
    "2) no mover vehículos salvo riesgo, señaliza el lugar, "
    "3) recopila pruebas: fotos/videos de vehículos, placas, daños, posición, señales y vía; "
    "nombres, cédulas, teléfonos y aseguradoras/SOAT de involucrados; datos de testigos; "
    "informe de autoridad de tránsito si aplica, "
    "4) avisa a tu aseguradora y no firmes documentos que no entiendas. "
    "Si hay lesiones, no admitas culpa en el sitio. "
    "Aclara al final: 'Esto es orientación general, no reemplaza asesoría profesional.' "
    "No inventes artículos, normas ni plazos específicos si no estás seguro. "
    "Responde en español, breve y útil (máximo 8 líneas)."
)

app = FastAPI()

# ---------- BASE DE DATOS ----------
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://rag:rag@localhost:5432/rag"
)

_pool = None
_pool_lock = threading.Lock()


def get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = pool.SimpleConnectionPool(1, 10, dsn=DATABASE_URL)
    return _pool


@contextmanager
def db_conn():
    p = get_pool()
    conn = p.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        p.putconn(conn)


def init_db():
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    titulo TEXT NOT NULL DEFAULT 'Nuevo chat',
                    creado_en TIMESTAMPTZ NOT NULL DEFAULT now(),
                    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mensajes (
                    id BIGSERIAL PRIMARY KEY,
                    chat_id UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    rol TEXT NOT NULL CHECK (rol IN ('user', 'bot')),
                    contenido TEXT NOT NULL,
                    fragmentos JSONB NOT NULL DEFAULT '[]'::jsonb,
                    creado_en TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_mensajes_chat "
                "ON mensajes (chat_id, id)"
            )


def uuid_valido(valor):
    try:
        uuid.UUID(str(valor))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


@app.on_event("startup")
def al_iniciar():
    try:
        init_db()
    except Exception as exc:
        print("Aviso: no se pudo inicializar la base de datos:", exc)

# ---------- CARGA Y PROCESAMIENTO ----------
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

def etiqueta(a: str) -> str:
    if re.match(r"ART[ÍI]CULO\s+(?:TRANSITORIO|NUEVO)", a):
        m = re.search(r"Acto Legislativo (?:No\. )?(\d+) de (\d{4})", a[:300])
        if m:
            return f"[Transitorio - Acto Legislativo {m.group(1)} de {m.group(2)}] "
        return "[Transitorio - texto original de 1991] "
    return ""


def normalizar_id(num, suf=""):
    suf = (suf or "").strip()
    if suf.lower() == "o":
        suf = ""
    return int(num) if not suf else f"{int(num)}{suf.upper()}"


def numero_de(a: str):
    m = re.match(r"ART[IÍ]CULO\s+(\d+)([A-Za-z])?\.", a, flags=re.IGNORECASE)
    return normalizar_id(m.group(1), m.group(2)) if m else None


def limpiar_anotaciones(a: str) -> str:
    def repl(m):
        nota = m.group(0)[1:-1].strip()
        if re.search(r"inexequible|derogad", nota, flags=re.I):
            return f" [{nota}] "
        return " "
    return re.sub(r"<[^<>]{0,400}>", repl, a)


def normalizar(texto: str):
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", texto)


PALABRAS_VACIAS = set(
    "de la el en y a los las del se que por con para un una es al lo como su sus "
    "o u e ha son ser sera seran no si mas este esta estos estas cual cuales "
    "quien quienes cuando donde hay dice segun "
    "cuanto cuanta cuantos cuantas tiene tienen tener medio proteccion "
    "dame dime dame muestrame muestra explica explicame cuentame "
    "quiero quisiera necesito saber sabes favor".split()
)

VOCALES = set("aeiou")


def singular(w: str) -> str:
    if len(w) <= 3 or w == "dios":
        return w
    if w.endswith("ces"):
        return w[:-3] + "z"
    if w.endswith("es") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and w[-2] in VOCALES and not w.endswith(("ais", "eis", "ois", "uis")):
        return w[:-1]
    return w


def tokenizar(texto: str):
    salida = []
    for w in normalizar(texto):
        if w in PALABRAS_VACIAS:
            continue
        w = singular(w)
        if w in PALABRAS_VACIAS:
            continue
        salida.append(w)
    return salida


def numero_preguntado(pregunta):
    q = (pregunta or "").lower()
    m = re.search(r"\bart(?:[ií]culo)?\.?\s*(\d+)([a-z])?", q)
    return normalizar_id(m.group(1), m.group(2) or "") if m else None


def texto_articulo(n):
    t = articulos_completos.get(n)
    if not t:
        return None
    t = re.sub(r"<[^>]{0,400}>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(
        r"^ART[IÍ]CULO\s+(\d+)([A-Za-z])?\.",
        lambda m: f"Artículo {normalizar_id(m.group(1), m.group(2))}.",
        t,
        flags=re.I,
    )
    t = re.sub(r"^ART[IÍ]CULO\s+", "Artículo ", t, flags=re.I)
    if len(t) > 1600:
        t = t[:1600].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
    return t


SINONIMOS = {
    "presidente": ["republica"],
    "requisito": ["condicion"],
    "tutela": ["reclamar", "juez"],
    "habeas": ["libertad"],
    "paz": ["acuerdo"],
    "ano": ["periodo"],
    "dura": ["periodo"],
    "duracion": ["periodo"],
    "presidencial": ["presidente"],
    "expresion": ["expresar", "expresa", "expreso"],
    "camara": ["senado", "congreso"],
    "congreso": ["camara", "senado"],
    "elige": ["elegido", "elegir", "eleccion"],
    "elegido": ["elige", "elegir"],
    "elegir": ["eleccion", "elegido"],
}


def expandir(consulta):
    salida = list(consulta)
    for w in consulta:
        salida.extend(SINONIMOS.get(w, []))
    return list(dict.fromkeys(salida))


# Cargar texto
with open(RUTA_TXT, encoding="utf-8") as f:
    texto = f.read()

basura = {
    "Ir al inicio", "Notas de Vigencia", "Jurisprudencia Vigencia",
    "Jurisprudencia Concordante", "Concordancias", "Antecedentes",
    "Legislación Anterior", "Redacción Anterior", "Notas del Editor",
    "Nota Aclaratoria", "Doctrina Concordante", "Jurisprudencia Unificación",
}
texto = "\n".join(l for l in texto.splitlines() if l.strip() not in basura)

patron = r"(?=^ART[IÍ]CULO\s+(?:TRANSITORIO|NUEVO|\d+(?:[A-Z]|o)?\.))"
partes = re.split(patron, texto, flags=re.MULTILINE | re.IGNORECASE)

articulos = []
for p in partes:
    p = p.strip()
    if not p.startswith("ART"):
        continue
    if re.search(r"<Art[íi]culo (?:INEXEQUIBLE|derogado)", p[:200], flags=re.I) and len(p) < 400:
        continue
    pref = etiqueta(p)
    palabras = limpiar_anotaciones(p).split()
    if not palabras:
        continue
    titulo = " ".join(palabras[:6])
    for i in range(0, len(palabras), 100):
        trozo = " ".join(palabras[i:i + 120])
        articulos.append(pref + (titulo + " ... " if i else "") + trozo)

articulos_completos = {}
transitorios_completos = []
for p in partes:
    p = p.strip()
    if not p.startswith("ART"):
        continue
    nd = numero_de(p)
    if nd is not None:
        if nd not in articulos_completos:
            articulos_completos[nd] = limpiar_anotaciones(p)
    else:
        transitorios_completos.append(etiqueta(p) + limpiar_anotaciones(p))

docs = [tokenizar(a) for a in articulos]
N = len(docs)
longitud_media = sum(len(d) for d in docs) / N
frecuencia_doc = Counter()
for d in docs:
    frecuencia_doc.update(set(d))
conteos = [Counter(d) for d in docs]


def idf(palabra):
    n = frecuencia_doc.get(palabra, 0)
    return math.log(1 + (N - n + 0.5) / (n + 0.5))


def puntaje(consulta, i, k1=1.5, b=0.75):
    total = 0.0
    largo = len(docs[i])
    for w in consulta:
        f = conteos[i].get(w, 0)
        if f:
            total += idf(w) * f * (k1 + 1) / (f + k1 * (1 - b + b * largo / longitud_media))
    return total


def buscar(pregunta, k=2, incluir_transitorios=False):
    q = (pregunta or "").lower()

    n = numero_preguntado(q)
    if n is not None and "transitorio" not in q:
        if n in articulos_completos:
            return [articulos_completos[n]]
        directos = [a for a in articulos if numero_de(a) == n]
        if directos:
            return directos[:k]

    if ("requisito" in q) and (("presidente" in q) or ("vicepresidente" in q) or ("vice-presidente" in q)):
        if ("poses" in q) or ("juramento" in q) or ("posesión" in q):
            nums = (191, 192)
        else:
            nums = (191,)
        directos = [articulos_completos[n] for n in nums if n in articulos_completos]
        if directos:
            return directos[:k]

    if ("habeas corpus" in q) or (re.search(r"\bhabeas\b", q)):
        if 30 in articulos_completos:
            return [articulos_completos[30]]
        directos = [a for a in articulos if numero_de(a) == 30]
        if directos:
            return directos[:k]

    if (("año" in q) or ("años" in q) or ("dura" in q) or ("duración" in q) or ("duracion" in q)) and (
        "presidente" in q or "presidencial" in q or "periodo" in q or "período" in q
    ):
        if 190 in articulos_completos:
            return [articulos_completos[190]]

    if (
        ("jep" in q)
        or ("jurisdicción especial" in q)
        or ("jurisdiccion especial" in q)
        or ("acto legislativo 1 de 2017" in q)
        or ("acto legislativo 01 de 2017" in q)
    ):
        claves = []
        for a in transitorios_completos:
            if a.startswith("[Transitorio - Acto Legislativo 1 de 2017]") and re.search(
                r"ART[IÍ]CULO\s+TRANSITORIO\s+(5O|12|15|19)\b", a[:160], flags=re.I
            ):
                claves.append(a)
        for a in transitorios_completos:
            if a.startswith("[Transitorio - Acto Legislativo 1 de 2017]") and a not in claves:
                claves.append(a)
            if len(claves) >= k:
                break
        if claves:
            return claves[:k]

    consulta = expandir(tokenizar(pregunta))
    candidatos = []
    for i in range(N):
        if articulos[i].startswith("[Transitorio") and not incluir_transitorios:
            continue
        s = puntaje(consulta, i)
        if s > 0:
            candidatos.append((s, i))
    candidatos.sort(reverse=True)
    salida = []
    vistos = set()
    for _, i in candidatos:
        clave = numero_de(articulos[i]) or ("t", articulos[i][:90])
        if clave in vistos:
            continue
        vistos.add(clave)
        salida.append(articulos[i])
        if len(salida) >= k:
            break
    return salida


def tiene_respuesta(pregunta, fragmentos):
    q = (pregunta or "").lower()
    n = numero_preguntado(q)
    if n is not None and "transitorio" not in q:
        return any(numero_de(f) == n for f in fragmentos)
    return bool(fragmentos)


def citas_validas(respuesta, fragmentos):
    citadas = {
        normalizar_id(num, suf)
        for num, suf in re.findall(r"Art[ií]culo\s+(\d+)([A-Za-z])?", respuesta, flags=re.I)
    }
    presentes = {numero_de(f) for f in fragmentos if numero_de(f) is not None}
    return (not citadas) or citadas.issubset(presentes)


PALABRAS_PRACTICAS = (
    "choque", "choc", "accidente", "siniestro", "carro", "vehiculo", "automovil",
    "moto", "transito", "tránsito", "seguro", "aseguradora", "soat", "testigo",
    "prueba", "pruebas", "lesion", "herido", "dano", "daño", "reclamo", "denuncia",
    "policia", "policía", "parte", "grua", "taller", "reparacion", "reparación",
)

PALABRAS_CONSTITUCIONALES = (
    "constitucion", "constitucional", "articulo", "artículo", "habeas", "tutela",
    "corte constitucional", "congreso", "presidente", "presidencial", "senado",
    "camara", "cámara", "jep", "acto legislativo", "derecho constitucional",
)


def es_consulta_general(pregunta):
    tokens = set(normalizar(pregunta or ""))
    if numero_preguntado(pregunta) is not None:
        return False
    if tokens & set(PALABRAS_PRACTICAS):
        return True
    if tokens & set(PALABRAS_CONSTITUCIONALES):
        return False
    return True


def responder_general(pregunta):
    mensajes = [
        {"role": "system", "content": INSTRUCCIONES_GENERAL},
        {"role": "user", "content": pregunta},
    ]
    r = ollama.chat(
        model=MODELO,
        messages=mensajes,
        options={"temperature": 0, "num_predict": 220, "num_ctx": 2048},
    )
    return r["message"]["content"].strip()


def responder(pregunta: str):
    if es_consulta_general(pregunta):
        return responder_general(pregunta), []

    palabras_transitorio = [
        "jep", "jurisdicción especial", "jurisdiccion especial",
        "paz", "farc", "transitorio", "circunscripciones", "acuerdo final",
        "acto legislativo",
    ]
    usar_trans = any(p in (pregunta or "").lower() for p in palabras_transitorio)
    fragmentos = buscar(pregunta, k=2, incluir_transitorios=usar_trans)

    if not tiene_respuesta(pregunta, fragmentos):
        return responder_general(pregunta), []

    n_pedido = numero_preguntado(pregunta)
    if n_pedido is not None and "transitorio" not in (pregunta or "").lower():
        directo = texto_articulo(n_pedido)
        if directo:
            return directo, fragmentos

    contexto = "\n\n".join(fragmentos)
    mensajes = [
        {"role": "system", "content": INSTRUCCIONES},
        {"role": "user", "content": "Contexto:\n" + contexto + "\n\nPregunta: " + pregunta},
    ]
    r = ollama.chat(
        model=MODELO,
        messages=mensajes,
        options={"temperature": 0, "num_predict": 120, "num_ctx": 4096},
    )
    respuesta = r["message"]["content"].strip()

    if not citas_validas(respuesta, fragmentos):
        return responder_general(pregunta), []

    return respuesta, fragmentos


# ---------- API ----------
class PreguntaIn(BaseModel):
    pregunta: str
    chat_id: str | None = None


class ChatIn(BaseModel):
    titulo: str | None = None


def guardar_intercambio(chat_id, pregunta, respuesta, fragmentos):
    if chat_id and not uuid_valido(chat_id):
        chat_id = None
    with db_conn() as conn:
        with conn.cursor() as cur:
            if chat_id:
                cur.execute("SELECT id FROM chats WHERE id = %s", (chat_id,))
                existe = cur.fetchone() is not None
            else:
                existe = False
            if not existe:
                cur.execute(
                    "INSERT INTO chats (titulo) VALUES (%s) RETURNING id",
                    (pregunta.strip()[:80] or "Nuevo chat",),
                )
                chat_id = str(cur.fetchone()[0])
            else:
                cur.execute(
                    "UPDATE chats SET actualizado_en = now() WHERE id = %s",
                    (chat_id,),
                )
            cur.execute(
                "INSERT INTO mensajes (chat_id, rol, contenido) "
                "VALUES (%s, 'user', %s)",
                (chat_id, pregunta),
            )
            cur.execute(
                "INSERT INTO mensajes (chat_id, rol, contenido, fragmentos) "
                "VALUES (%s, 'bot', %s, %s)",
                (chat_id, respuesta, Json(fragmentos)),
            )
            return chat_id


@app.get("/", response_class=HTMLResponse)
def home():
    try:
        with open(RUTA_INDEX, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return "<h3>Falta index.html</h3>"


@app.post("/api/preguntar")
def api_preguntar(body: PreguntaIn):
    resp, frags = responder(body.pregunta)
    fragmentos = [f[:800] for f in frags]
    chat_id = body.chat_id
    try:
        chat_id = guardar_intercambio(chat_id, body.pregunta, resp, fragmentos)
    except Exception as exc:
        print("Aviso: no se pudo guardar el chat:", exc)
    return {"respuesta": resp, "fragmentos": fragmentos, "chat_id": chat_id}


@app.get("/api/chats")
def listar_chats():
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT c.id, c.titulo, c.creado_en, c.actualizado_en,
                       COUNT(m.id) AS mensajes
                FROM chats c
                LEFT JOIN mensajes m ON m.chat_id = c.id
                GROUP BY c.id
                ORDER BY c.actualizado_en DESC
                """
            )
            return cur.fetchall()


@app.post("/api/chats")
def crear_chat(body: ChatIn | None = None):
    titulo = "Nuevo chat"
    if body and body.titulo and body.titulo.strip():
        titulo = body.titulo.strip()[:80]
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "INSERT INTO chats (titulo) VALUES (%s) "
                "RETURNING id, titulo, creado_en, actualizado_en",
                (titulo,),
            )
            return cur.fetchone()


@app.get("/api/chats/{chat_id}")
def obtener_chat(chat_id: str):
    if not uuid_valido(chat_id):
        raise HTTPException(status_code=404, detail="Chat no encontrado")
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, titulo, creado_en, actualizado_en "
                "FROM chats WHERE id = %s",
                (chat_id,),
            )
            chat = cur.fetchone()
            if not chat:
                raise HTTPException(status_code=404, detail="Chat no encontrado")
            cur.execute(
                "SELECT id, rol, contenido, fragmentos, creado_en "
                "FROM mensajes WHERE chat_id = %s ORDER BY id",
                (chat_id,),
            )
            chat["mensajes"] = cur.fetchall()
            return chat


@app.delete("/api/chats/{chat_id}")
def borrar_chat(chat_id: str):
    if not uuid_valido(chat_id):
        raise HTTPException(status_code=404, detail="Chat no encontrado")
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM chats WHERE id = %s RETURNING id", (chat_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Chat no encontrado")
            return {"ok": True}