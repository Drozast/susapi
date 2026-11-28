"""Ruta compatible con OpenAI: POST /v1/chat/completions.

Herramientas (function calling): por cada petición con `tools` se levanta un servidor MCP efímero
(mcp_stub.py) que expone esas herramientas con su schema. Apenas el modelo termina un mensaje que pide
herramientas, se corta el proceso y se devuelven como `tool_calls`. El resultado llega en la petición
siguiente como role="tool" y la conversación se reconstruye como transcripción.

También: streaming SSE, imágenes, response_format, usage real, errores estándar y un latido que mantiene
viva la conexión en turnos largos (los proxies cortan a los ~100 s sin datos).
"""
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from panel import CABECERAS

AQUI = os.path.dirname(os.path.abspath(__file__))
STUB = os.path.join(AQUI, "mcp_stub.py")
PREFIJO = "mcp__f__"
NOMBRE_TOOL = re.compile(r"[A-Za-z0-9_-]{1,64}")
LATIDO_S = 45
CONTEXTO_POR_DEFECTO = 200_000


class ErrorApi(Exception):
    def __init__(self, status, mensaje, tipo="peticion_invalida", reintentar_s=None):
        super().__init__(mensaje)
        self.status, self.mensaje, self.tipo, self.reintentar_s = status, mensaje, tipo, reintentar_s


# tipo interno -> (type, code) del formato de error de OpenAI
OPENAI_ERRORES = {
    "limite_de_uso": ("rate_limit_error", "rate_limit"),
    "ocupado": ("server_error", "overloaded"),
    "sobrecargado": ("server_error", "overloaded"),
    "sin_cuenta": ("server_error", "account_not_connected"),
    "sesion_vencida": ("server_error", "session_expired"),
    "contexto": ("invalid_request_error", "context_length_exceeded"),
    "peticion_invalida": ("invalid_request_error", "invalid_request"),
    "no_autorizado": ("authentication_error", "invalid_api_key"),
    "no_encontrado": ("invalid_request_error", "not_found"),
    "timeout": ("server_error", "timeout"),
    "motor": ("server_error", "upstream_error"),
}


def error_openai(e):
    tipo, codigo = OPENAI_ERRORES.get(e.tipo, ("server_error", e.tipo))
    return {"error": {"message": e.mensaje, "type": tipo, "code": codigo, "param": None}}


def segundos_hasta(msg, ahora=None):
    """'... resets 10:30pm (UTC)' -> segundos hasta esa hora UTC (o None si no se entiende)."""
    m = re.search(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)", msg, re.I)
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
    ahora = ahora or datetime.now(timezone.utc)
    meta = ahora.replace(hour=h, minute=int(m.group(2) or 0), second=0, microsecond=0)
    if meta <= ahora:
        meta += timedelta(days=1)
    return int((meta - ahora).total_seconds())


def error_del_motor(final):
    """Traduce el resultado con error del motor a un ErrorApi con el código HTTP correcto."""
    msg = str(final.get("result") or final.get("api_error_status") or "error del motor")
    st, bajo = final.get("api_error_status"), msg.lower()
    if any(x in bajo for x in ("prompt is too long", "context length", "context window", "too many tokens", "input length")):
        return ErrorApi(400, "La conversación excede el contexto del modelo. Acórtala.", "contexto")
    if st == 429 or "hit your" in bajo or "usage limit" in bajo or "rate limit" in bajo or ("limit" in bajo and "reset" in bajo):
        seg = segundos_hasta(msg)
        cuando = f" Se renueva en {seg // 3600} h {seg % 3600 // 60} min." if seg else ""
        return ErrorApi(429, "Se alcanzó el límite de uso de la suscripción." + cuando, "limite_de_uso", seg or 300)
    if st in (401, 403) or any(x in bajo for x in ("oauth", "authentication", "invalid api key", "/login",
                                                   "token has expired", "unauthorized", "invalid bearer")):
        return ErrorApi(503, "La sesión de la cuenta venció o fue revocada. Inicia sesión de nuevo desde el panel.",
                        "sesion_vencida", 60)
    if st in (500, 502, 503, 529) or "overloaded" in bajo:
        return ErrorApi(503, "El modelo está sobrecargado, intenta en unos segundos.", "sobrecargado", 20)
    if st == 400:
        return ErrorApi(400, msg[:300], "peticion_invalida")
    return ErrorApi(502, msg[:300], "motor")


# ---------- JSON Schema (subconjunto) ----------

_TIPOS = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _es_tipo(v, t):
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool) or isinstance(v, float) and v.is_integer()
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, _TIPOS.get(t, object))


def validar_schema(v, s, ruta="$"):
    """Errores de v contra el schema s. ponytail: subconjunto (type, required, properties, items, enum, const,
    additionalProperties=false, anyOf/oneOf/allOf); $ref y formatos no se validan."""
    if not isinstance(s, dict):
        return []
    t = s.get("type")
    if t and not any(_es_tipo(v, x) for x in (t if isinstance(t, list) else [t])):
        return [f"{ruta}: se esperaba {t}"]
    errores = []
    if "enum" in s and v not in s["enum"]:
        errores.append(f"{ruta}: debe ser uno de {s['enum']}")
    if "const" in s and v != s["const"]:
        errores.append(f"{ruta}: debe ser {s['const']!r}")
    for clave in ("anyOf", "oneOf"):
        if isinstance(s.get(clave), list) and not any(not validar_schema(v, x, ruta) for x in s[clave]):
            errores.append(f"{ruta}: no calza con ninguna opción de {clave}")
    for x in s.get("allOf") or []:
        errores += validar_schema(v, x, ruta)
    if isinstance(v, dict):
        props = s.get("properties") or {}
        errores += [f"{ruta}: falta '{r}'" for r in s.get("required") or [] if r not in v]
        for k, x in v.items():
            if k in props:
                errores += validar_schema(x, props[k], f"{ruta}.{k}")
            elif s.get("additionalProperties") is False:
                errores.append(f"{ruta}: propiedad no permitida '{k}'")
    if isinstance(v, list) and isinstance(s.get("items"), dict):
        for i, x in enumerate(v):
            errores += validar_schema(x, s["items"], f"{ruta}[{i}]")
    return errores


# ---------- mensajes ----------

def bloque_imagen(url):
    url = url or ""
    m = re.fullmatch(r"data:(image/(?:png|jpeg|jpg|gif|webp));base64,(.+)", url, re.S)
    if m:
        return {"type": "image", "source": {"type": "base64", "media_type": m.group(1).replace("jpg", "jpeg"),
                                            "data": re.sub(r"\s", "", m.group(2))}}
    if url.startswith("https://"):
        return {"type": "image", "source": {"type": "url", "url": url}}
    raise ErrorApi(400, "imagen inválida: usa data:image/(png|jpeg|gif|webp);base64,… o una URL https://")


def partes(contenido):
    """content (string o lista de partes) -> lista de bloques {type:text|image}."""
    if contenido is None:
        return []
    if isinstance(contenido, str):
        return [{"type": "text", "text": contenido}]
    if not isinstance(contenido, list):
        raise ErrorApi(400, "content debe ser texto o una lista de partes")
    salida = []
    for p in contenido:
        t = p.get("type") if isinstance(p, dict) else None
        if t in ("text", "input_text", "output_text"):
            salida.append({"type": "text", "text": str(p.get("text", ""))})
        elif t in ("image_url", "input_image"):
            u = p.get("image_url")
            salida.append(bloque_imagen(u.get("url") if isinstance(u, dict) else u))
        else:
            raise ErrorApi(400, f"tipo de contenido no soportado: {t}")
    return salida


def solo_texto(contenido):
    return "\n".join(b["text"] for b in partes(contenido) if b["type"] == "text")


def leer_mensajes(mensajes):
    """-> (sistema, turnos). turno = {rol: usuario|asistente|herramienta, ...}."""
    if not isinstance(mensajes, list) or not mensajes:
        raise ErrorApi(400, "messages debe ser una lista no vacía")
    sistema, turnos, nombres = [], [], {}
    for m in mensajes:
        if not isinstance(m, dict):
            raise ErrorApi(400, "cada mensaje debe ser un objeto")
        rol = m.get("role")
        if rol in ("system", "developer"):
            sistema.append(solo_texto(m.get("content")))
        elif rol == "user":
            turnos.append({"rol": "usuario", "partes": partes(m.get("content"))})
        elif rol == "assistant":
            llamadas = []
            for c in m.get("tool_calls") or []:
                f = c.get("function") or {}
                llamadas.append({"id": str(c.get("id", "")), "name": str(f.get("name", "")),
                                 "arguments": f.get("arguments") if isinstance(f.get("arguments"), str)
                                 else json.dumps(f.get("arguments") or {}, ensure_ascii=False)})
                nombres[str(c.get("id", ""))] = str(f.get("name", ""))
            turnos.append({"rol": "asistente", "texto": solo_texto(m.get("content")), "llamadas": llamadas})
        elif rol in ("tool", "function"):
            tid = str(m.get("tool_call_id") or "")
            turnos.append({"rol": "herramienta", "id": tid, "nombre": m.get("name") or nombres.get(tid, ""),
                           "texto": solo_texto(m.get("content"))})
        else:
            raise ErrorApi(400, f"rol no soportado: {rol}")
    if not turnos or turnos[-1]["rol"] == "asistente":
        raise ErrorApi(400, "el último mensaje debe ser del usuario o el resultado de una herramienta")
    return "\n\n".join(x for x in sistema if x), turnos


def construir_bloques(turnos):
    """Turnos -> bloques de contenido para un único mensaje de entrada (texto + imágenes en orden)."""
    if len(turnos) == 1:
        bloques = [b for b in turnos[0]["partes"] if b["type"] != "text" or b["text"]]
        return bloques or [{"type": "text", "text": "(mensaje vacío)"}]
    bloques = []

    def txt(s):
        if bloques and bloques[-1]["type"] == "text":
            bloques[-1]["text"] += s
        else:
            bloques.append({"type": "text", "text": s})

    def usuario(t):
        for b in t["partes"]:
            txt(b["text"]) if b["type"] == "text" else bloques.append(b)

    ultimo = turnos[-1]
    historial = turnos[:-1] if ultimo["rol"] == "usuario" else turnos
    txt("<historial>\n")
    for t in historial:
        if t["rol"] == "usuario":
            txt("<usuario>\n")
            usuario(t)
            txt("\n</usuario>\n")
        elif t["rol"] == "asistente":
            txt("<asistente>\n" + (t["texto"] + "\n" if t["texto"] else ""))
            for c in t["llamadas"]:
                txt(f'<llamada_herramienta id="{c["id"]}" nombre="{c["name"]}">{c["arguments"]}</llamada_herramienta>\n')
            txt("</asistente>\n")
        else:
            txt(f'<resultado_herramienta id="{t["id"]}" nombre="{t["nombre"]}">\n{t["texto"]}\n</resultado_herramienta>\n')
    txt("</historial>\n\n")
    if ultimo["rol"] == "usuario":
        txt("Mensaje actual del usuario:\n")
        usuario(ultimo)
    else:
        txt("Arriba están los resultados de las herramientas que pediste. Continúa la tarea: "
            "responde al usuario o llama más herramientas si todavía las necesitas.")
    return bloques


XML_LLAMADA = re.compile(r'<llamada_herramienta[^>]*nombre="([^"]+)"[^>]*>(.*?)</llamada_herramienta>', re.S)


def llamadas_en_texto(texto):
    """Red de seguridad: si el modelo escribió la llamada como texto en vez de usar la herramienta."""
    llamadas = [{"id": "", "name": n, "arguments": a.strip()} for n, a in XML_LLAMADA.findall(texto or "")]
    return llamadas, XML_LLAMADA.sub("", texto or "").strip()


# ---------- herramientas, formato y sistema ----------

def leer_tools(tools):
    if tools is None:
        return {}
    if not isinstance(tools, list):
        raise ErrorApi(400, "tools debe ser una lista")
    salida = {}
    for t in tools:
        f = (t or {}).get("function") if isinstance(t, dict) else None
        if (t or {}).get("type") != "function" or not isinstance(f, dict):
            raise ErrorApi(400, "solo se soportan tools de type 'function'")
        nombre = f.get("name", "")
        if not NOMBRE_TOOL.fullmatch(nombre):
            raise ErrorApi(400, f"nombre de herramienta inválido: {nombre!r} (letras, números, _ o -, máx. 64)")
        salida[nombre] = {"name": nombre, "description": str(f.get("description", "")),
                          "parameters": f.get("parameters") or {"type": "object", "properties": {}}}
    return salida


def elegir_tools(tools, eleccion):
    """-> (herramientas expuestas, instrucción extra, se exige llamada)."""
    if not tools or eleccion == "none":
        return {}, "", False
    if eleccion in (None, "auto"):
        return tools, "", False
    if eleccion == "required":
        return tools, "En este turno DEBES llamar al menos a una herramienta.", True
    if isinstance(eleccion, dict) and eleccion.get("type") == "function":
        nombre = (eleccion.get("function") or {}).get("name")
        if nombre not in tools:
            raise ErrorApi(400, f"tool_choice nombra una herramienta que no está en tools: {nombre}")
        return {nombre: tools[nombre]}, f"En este turno DEBES llamar a la herramienta {nombre}.", True
    raise ErrorApi(400, "tool_choice inválido")


def leer_formato(rf):
    if not rf or not isinstance(rf, dict) or rf.get("type") in (None, "text"):
        return None
    if rf["type"] == "json_object":
        return {"schema": {"type": "object"}, "instruccion": "Responde ÚNICAMENTE con un objeto JSON válido, "
                "sin texto antes ni después y sin bloques de código."}
    if rf["type"] == "json_schema":
        schema = (rf.get("json_schema") or {}).get("schema") or {}
        return {"schema": schema, "instruccion": "Responde ÚNICAMENTE con un JSON válido que cumpla este JSON Schema, "
                "sin texto antes ni después y sin bloques de código:\n" + json.dumps(schema, ensure_ascii=False)}
    raise ErrorApi(400, f"response_format no soportado: {rf.get('type')}")


def limpiar_json(texto):
    t = (texto or "").strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", t, re.S)
    return m.group(1) if m else t


def componer_sistema(base, con_historial, con_tools, instruccion_tools, paralelas, formato):
    partes_sis = [base]
    if con_historial:
        partes_sis.append("La conversación previa viene dentro de <historial>. Las etiquetas <llamada_herramienta> "
                          "y <resultado_herramienta> son registros de llamadas ya hechas: nunca las escribas tú.")
    if con_tools:
        partes_sis.append("Para usar una herramienta, llámala directamente con el mecanismo de herramientas, nunca "
                          "la describas en texto. No repitas llamadas cuyos resultados ya tienes."
                          + (" Si necesitas varias independientes, llámalas en paralelo en el mismo turno." if paralelas
                             else " Llama como máximo una herramienta por turno."))
    if instruccion_tools:
        partes_sis.append(instruccion_tools)
    if formato:
        partes_sis.append(formato["instruccion"])
    return "\n\n".join(p for p in partes_sis if p)


# ---------- ejecución ----------

def un_intento(motor, modelo, esfuerzo, sistema, bloques, expuestas, al_texto):
    """Una corrida del motor. -> {texto, llamadas, uso}."""
    tmp = tempfile.mkdtemp(prefix="susapi-")
    try:
        ruta_sis = os.path.join(tmp, "sistema.txt")
        with open(ruta_sis, "w") as f:
            f.write(sistema)
        args = [motor.cli, "-p", "--model", modelo, "--effort", esfuerzo, "--tools", "",
                "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
                "--system-prompt-file", ruta_sis, "--input-format", "stream-json",
                "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if expuestas:
            ruta_tools, ruta_mcp = os.path.join(tmp, "tools.json"), os.path.join(tmp, "mcp.json")
            with open(ruta_tools, "w") as f:
                json.dump(list(expuestas.values()), f, ensure_ascii=False)
            with open(ruta_mcp, "w") as f:
                json.dump({"mcpServers": {"f": {"command": "python3", "args": [STUB, ruta_tools]}}}, f)
            args += ["--mcp-config", ruta_mcp, "--allowedTools", ",".join(PREFIJO + n for n in expuestas)]
        entrada = json.dumps({"type": "user", "message": {"role": "user", "content": bloques}}, ensure_ascii=False) + "\n"

        texto, en_curso, llamadas = [], {}, []
        uso = {"entrada": 0, "cache": 0, "salida": 0}

        def al_evento(j):
            if j.get("type") != "stream_event":
                return False
            ev, t = j.get("event", {}), j.get("event", {}).get("type")
            if t == "message_start":
                u = (ev.get("message") or {}).get("usage") or {}
                uso["entrada"] += (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) \
                    + (u.get("cache_read_input_tokens") or 0)
                uso["cache"] += u.get("cache_read_input_tokens") or 0
                en_curso.clear()
            elif t == "content_block_start" and (ev.get("content_block") or {}).get("type") == "tool_use":
                cb = ev["content_block"]
                en_curso[ev.get("index")] = {"id": cb.get("id", ""), "name": cb.get("name", ""), "arguments": ""}
            elif t == "content_block_delta":
                d = ev.get("delta") or {}
                if d.get("type") == "text_delta":
                    texto.append(d.get("text", ""))
                    if al_texto:
                        al_texto(d.get("text", ""))
                elif d.get("type") == "input_json_delta" and ev.get("index") in en_curso:
                    en_curso[ev["index"]]["arguments"] += d.get("partial_json", "")
            elif t == "message_delta":
                uso["salida"] += ((ev.get("usage") or {}).get("output_tokens") or 0)
            elif t == "message_stop" and en_curso:
                llamadas.extend(en_curso[k] for k in sorted(en_curso))
                return True  # el modelo pidió herramientas: se corta aquí
            return False

        final = motor.proceso(args, entrada, al_evento)
        if final is not None and final.get("is_error"):
            raise error_del_motor(final)
        for c in llamadas:
            c["name"] = c["name"][len(PREFIJO):] if c["name"].startswith(PREFIJO) else c["name"]
            c["id"] = "call_" + (c["id"][6:] if c["id"].startswith("toolu_") else c["id"] or uuid.uuid4().hex[:24])
        return {"texto": "".join(texto) or (final or {}).get("result", "") if not llamadas else "".join(texto),
                "llamadas": llamadas, "uso": uso}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def generar(motor, modelo, esfuerzo, sistema, bloques, tools, expuestas, exige, paralelas, formato, al_texto):
    """Corre el motor; si los argumentos no cumplen el schema (o falta la llamada exigida, o el JSON pedido),
    reintenta una vez con la corrección. -> (texto, llamadas, uso)."""
    uso, extra, emitido = {"entrada": 0, "cache": 0, "salida": 0}, "", [False]

    def texto_vivo(t):
        if al_texto and t and (not emitido[0] or intento == 0):
            emitido[0] = True
            al_texto(t)

    for intento in (0, 1):
        r = un_intento(motor, modelo, esfuerzo, sistema + extra, bloques, expuestas,
                       texto_vivo if (al_texto and (intento == 0 or not emitido[0])) else None)
        for k in uso:
            uso[k] += r["uso"][k]
        texto, llamadas = r["texto"], r["llamadas"]
        if expuestas and not llamadas:
            llamadas, texto = llamadas_en_texto(texto)
            for c in llamadas:
                c["id"] = "call_" + uuid.uuid4().hex[:24]
        if llamadas and not paralelas:
            llamadas = llamadas[:1]
        problemas = []
        for c in llamadas:
            if c["name"] not in tools:
                problemas.append(f"la herramienta '{c['name']}' no existe")
                continue
            try:
                valor = json.loads(c["arguments"] or "{}")
            except ValueError:
                problemas.append(f"los argumentos de '{c['name']}' no son JSON válido")
                continue
            errs = validar_schema(valor, tools[c["name"]]["parameters"])
            if errs:
                problemas.append(f"argumentos de '{c['name']}' no cumplen el schema: " + "; ".join(errs[:5]))
            else:
                c["arguments"] = json.dumps(valor, ensure_ascii=False)
        if not llamadas and exige:
            problemas.append("debías llamar a una herramienta y no lo hiciste")
        if not llamadas and formato and not exige:
            texto = limpiar_json(texto)
            try:
                errs = validar_schema(json.loads(texto), formato["schema"])
                problemas += ["el JSON no cumple el schema: " + "; ".join(errs[:5])] if errs else []
            except ValueError:
                problemas.append("la respuesta no es JSON válido")
        if not problemas:
            break
        extra = ("\n\nCORRECCIÓN: tu respuesta anterior tuvo problemas: " + "; ".join(problemas)
                 + ". Vuelve a responder corrigiéndolos.")
    return texto, llamadas, uso


# ---------- salida HTTP con latido ----------

class Salida:
    """Escribe la respuesta. Si pasan LATIDO_S segundos sin datos, envía cabeceras 200 y un latido
    (': ping' en SSE o un espacio en JSON) para que el proxy no corte la conexión."""

    def __init__(self, h, stream):
        self.h, self.stream, self.iniciado, self.ultimo = h, stream, False, time.time()
        self.lock, self.fin = threading.Lock(), threading.Event()
        threading.Thread(target=self._latido, daemon=True).start()

    def _iniciar(self):
        if self.iniciado:
            return
        self.h.send_response(200)
        self.h.send_header("Content-Type", "text/event-stream; charset=utf-8" if self.stream
                           else "application/json; charset=utf-8")
        for k, v in CABECERAS.items():
            self.h.send_header(k, v)
        self.h.send_header("Connection", "close")
        self.h.end_headers()
        self.h.close_connection = True
        self.iniciado = True

    def _escribir(self, datos):
        self.h.wfile.write(datos)
        self.h.wfile.flush()
        self.ultimo = time.time()

    def _latido(self):
        while not self.fin.wait(10):
            with self.lock:
                if not self.fin.is_set() and time.time() - self.ultimo >= LATIDO_S:
                    try:
                        self._iniciar()
                        self._escribir(b": ping\n\n" if self.stream else b" ")
                    except OSError:
                        self.fin.set()

    def sse(self, obj):
        with self.lock:
            self._iniciar()
            self._escribir(b"data: " + (obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()) + b"\n\n")

    def json(self, status, obj, extra=None):
        cuerpo = json.dumps(obj, ensure_ascii=False).encode()
        with self.lock:
            if self.iniciado:  # ya se mandaron cabeceras 200 por el latido
                self._escribir(cuerpo)
                return
            self.h.send_response(status)
            self.h.send_header("Content-Type", "application/json; charset=utf-8")
            self.h.send_header("Content-Length", str(len(cuerpo)))
            for k, v in {**CABECERAS, **(extra or {})}.items():
                self.h.send_header(k, v)
            self.h.end_headers()
            self._escribir(cuerpo)
            self.iniciado = True

    def error(self, e):
        extra = {"Retry-After": str(e.reintentar_s)} if e.reintentar_s else None
        if self.stream and self.iniciado:
            self.sse(error_openai(e))
            self.sse(b"[DONE]")
        else:
            self.json(e.status, error_openai(e), extra)

    def cerrar(self):
        self.fin.set()


def chat(app, h, b, registro):
    """Atiende POST /v1/chat/completions."""
    cfg, motor = app.cfg, app.motor
    stream = bool(b.get("stream"))
    salida = Salida(h, stream)
    try:
        perfil, modelo, esfuerzo = app.resolver(b.get("model"), b.get("reasoning_effort"))
        registro.update(perfil=perfil, modelo=modelo, esfuerzo=esfuerzo)
        sistema_cliente, turnos = leer_mensajes(b.get("messages"))
        tools = leer_tools(b.get("tools"))
        expuestas, instruccion, exige = elegir_tools(tools, b.get("tool_choice"))
        paralelas = b.get("parallel_tool_calls") is not False
        formato = leer_formato(b.get("response_format"))
        sistema = componer_sistema(sistema_cliente or cfg.get("sistema_por_defecto", "Eres un asistente útil."),
                                   len(turnos) > 1, bool(expuestas), instruccion, paralelas, formato)
        bloques = construir_bloques(turnos)
        cid, creado = "chatcmpl-" + uuid.uuid4().hex[:24], int(time.time())
        primero = [True]

        def chunk(delta, fin=None):
            return {"id": cid, "object": "chat.completion.chunk", "created": creado, "model": perfil,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": fin, "logprobs": None}]}

        def al_texto(t):
            if primero[0]:
                salida.sse(chunk({"role": "assistant", "content": ""}))
                primero[0] = False
            salida.sse(chunk({"content": t}))

        texto, llamadas, uso = generar(motor, modelo, esfuerzo, sistema, bloques, tools, expuestas, exige, paralelas,
                                       formato, al_texto if stream and not formato else None)
        fin = "tool_calls" if llamadas else "stop"
        tool_calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                      for c in llamadas]
        usage = {"prompt_tokens": uso["entrada"], "completion_tokens": uso["salida"],
                 "total_tokens": uso["entrada"] + uso["salida"], "prompt_tokens_details": {"cached_tokens": uso["cache"]}}
        registro.update(ok=True, entrada=uso["entrada"], salida=uso["salida"], herramientas=len(llamadas))
        if stream:
            if primero[0]:
                salida.sse(chunk({"role": "assistant", "content": ""}))
                if texto:  # no se transmitió en vivo (JSON pedido o reintento)
                    salida.sse(chunk({"content": texto}))
            for i, c in enumerate(llamadas):
                salida.sse(chunk({"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                                  "function": {"name": c["name"], "arguments": ""}}]}))
                a = c["arguments"]
                for j in range(0, len(a), 256):
                    salida.sse(chunk({"tool_calls": [{"index": i, "function": {"arguments": a[j:j + 256]}}]}))
            salida.sse(chunk({}, fin))
            if (b.get("stream_options") or {}).get("include_usage"):
                salida.sse({"id": cid, "object": "chat.completion.chunk", "created": creado, "model": perfil,
                            "choices": [], "usage": usage})
            salida.sse(b"[DONE]")
        else:
            mensaje = {"role": "assistant", "content": texto or None, "refusal": None}
            if tool_calls:
                mensaje["tool_calls"] = tool_calls
            salida.json(200, {"id": cid, "object": "chat.completion", "created": creado, "model": perfil,
                              "choices": [{"index": 0, "message": mensaje, "finish_reason": fin, "logprobs": None}],
                              "usage": usage})
    except ErrorApi as e:
        registro["error"] = e.tipo
        salida.error(e)
    finally:
        salida.cerrar()


def modelos(cfg):
    dueno = cfg.get("nombre", "susapi")
    return {"object": "list", "data": [
        {"id": n, "object": "model", "created": 0, "owned_by": dueno,
         "context_length": int(p.get("contexto") or (1_000_000 if str(p.get("modelo", "")).endswith("[1m]")
                                                     else CONTEXTO_POR_DEFECTO))}
        for n, p in cfg["perfiles"].items()]}


def selftest_compat():
    s = {"type": "object", "properties": {"path": {"type": "string"}, "n": {"type": "integer"},
                                          "modo": {"enum": ["a", "b"]}}, "required": ["path"], "additionalProperties": False}
    assert validar_schema({"path": "/tmp", "n": 2, "modo": "a"}, s) == []
    assert validar_schema({"n": 2.5}, s) and validar_schema({"path": 1}, s) and validar_schema({"path": "x", "z": 1}, s)
    assert validar_schema(True, {"type": "integer"}) and not validar_schema(3.0, {"type": "integer"})
    sis, t = leer_mensajes([
        {"role": "system", "content": "S"}, {"role": "user", "content": "lista /tmp"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function",
                                                               "function": {"name": "ls", "arguments": "{\"path\":\"/tmp\"}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "a.txt\nb.txt"}])
    bl = construir_bloques(t)
    texto = bl[0]["text"]
    assert sis == "S" and '<llamada_herramienta id="call_1" nombre="ls">{"path":"/tmp"}' in texto
    assert '<resultado_herramienta id="call_1" nombre="ls">' in texto and "Arriba están los resultados" in texto
    _, t = leer_mensajes([{"role": "user", "content": [{"type": "text", "text": "¿qué es?"},
                                                       {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBO\nRw=="}}]}])
    assert construir_bloques(t)[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw=="}}
    for malo in ([{"role": "assistant", "content": "x"}], [{"role": "user", "content": [{"type": "audio"}]}],
                 [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://x/a.png"}}]}]):
        try:
            leer_mensajes(malo)
            raise AssertionError(malo)
        except ErrorApi as e:
            assert e.status == 400
    tools = leer_tools([{"type": "function", "function": {"name": "ls", "parameters": {"type": "object"}}}])
    assert elegir_tools(tools, "none") == ({}, "", False) and elegir_tools(tools, "required")[2]
    assert list(elegir_tools(tools, {"type": "function", "function": {"name": "ls"}})[0]) == ["ls"]
    ll, resto = llamadas_en_texto('Voy.<llamada_herramienta id="x" nombre="ls">{"path":"/"}</llamada_herramienta>')
    assert ll[0]["name"] == "ls" and resto == "Voy."
    assert limpiar_json('```json\n{"a":1}\n```') == '{"a":1}'
    e = error_del_motor({"is_error": True, "api_error_status": 429, "result": "You've hit your limit · resets 3pm (UTC)"})
    assert e.status == 429 and e.reintentar_s and error_openai(e)["error"]["code"] == "rate_limit"
    assert error_del_motor({"result": "Prompt is too long: 250000 tokens"}).tipo == "contexto"
    assert error_del_motor({"result": "OAuth token has expired"}).status == 503
    print("selftest compat ok")
