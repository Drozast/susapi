#!/usr/bin/env python3
"""susapi: tu suscripción como API propia para tus agentes.

Solo librería estándar. Ejecuta el CLI oficial `claude -p` con la sesión de quien lo instala.
Uso:  python3 server.py              (lee config.json junto a este archivo o $SUSAPI_CONFIG)
      python3 server.py --admin       (crea el usuario del panel con 2FA)
      python3 server.py --selftest
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from panel import CABECERAS, Panel, crear_admin, guardar_json, selftest_panel

AQUI = os.path.dirname(os.path.abspath(__file__))
ESFUERZOS = ("low", "medium", "high", "xhigh", "max")
ALIAS_ESFUERZO = {"minimal": "low", "none": "low", "bajo": "low", "medio": "medium", "alto": "high"}
MODELO_OK = re.compile(r"[a-z0-9][a-z0-9.\-\[\]]{0,63}")  # evita valores que el CLI lea como flags


class ErrorApi(Exception):
    def __init__(self, status, mensaje, tipo="peticion_invalida", reintentar_s=None):
        super().__init__(mensaje)
        self.status, self.mensaje, self.tipo, self.reintentar_s = status, mensaje, tipo, reintentar_s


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


# ---------- lógica pura (probada en --selftest) ----------

def resolver(cfg, perfil=None, modelo=None, esfuerzo=None):
    """perfil/modelo/esfuerzo pedidos -> (nombre_perfil, modelo, esfuerzo) válidos."""
    perfiles = cfg["perfiles"]
    if perfil and perfil not in perfiles:
        if not MODELO_OK.fullmatch(perfil):
            raise ErrorApi(400, f"perfil desconocido: {perfil}")
        modelo, perfil = modelo or perfil, None  # nombre de modelo directo (ej. "sonnet")
    nombre = perfil or cfg["perfil_por_defecto"]
    base = perfiles[nombre]
    m = modelo or base["modelo"]
    e = ALIAS_ESFUERZO.get(esfuerzo, esfuerzo) or base["esfuerzo"]
    if not MODELO_OK.fullmatch(m):
        raise ErrorApi(400, f"modelo inválido: {m}")
    if e not in ESFUERZOS:
        raise ErrorApi(400, f"esfuerzo inválido: {e} (usa {', '.join(ESFUERZOS)})")
    return (perfil or (nombre if not modelo else m)), m, e


def texto_de(contenido):
    """content puede ser string o lista de partes [{type:text,text}] (OpenAI)."""
    if isinstance(contenido, str):
        return contenido
    if isinstance(contenido, list):
        return "\n".join(p.get("text", "") for p in contenido if isinstance(p, dict) and p.get("type") == "text")
    return ""


def normalizar(mensajes):
    """Acepta roles propios (usuario/asistente/sistema) y OpenAI (user/assistant/system).
    Devuelve (sistema, [(rol, texto)]) con rol en {usuario, asistente}."""
    if not isinstance(mensajes, list) or not mensajes:
        raise ErrorApi(400, "mensajes debe ser una lista no vacía")
    roles = {"user": "usuario", "usuario": "usuario", "assistant": "asistente", "asistente": "asistente",
             "system": "sistema", "sistema": "sistema", "developer": "sistema"}
    sistema, salida = [], []
    for m in mensajes:
        if not isinstance(m, dict):
            raise ErrorApi(400, "cada mensaje debe ser un objeto")
        rol = roles.get(m.get("rol") or m.get("role"))
        texto = texto_de(m.get("texto", m.get("content")))
        if rol is None:
            continue  # ponytail: roles tool/function se ignoran; no hay function calling
        if rol == "sistema":
            sistema.append(texto)
        else:
            salida.append((rol, texto))
    if not salida or salida[-1][0] != "usuario":
        raise ErrorApi(400, "el último mensaje debe ser del usuario")
    return "\n\n".join(sistema), salida


def armar_prompt(turnos):
    if len(turnos) == 1:
        return turnos[0][1]
    hist = "\n\n".join(f"[{rol}]\n{texto}" for rol, texto in turnos[:-1])
    return (f"<historial>\n{hist}\n</historial>\n\n"
            f"Continúa la conversación respondiendo a este último mensaje del usuario:\n\n{turnos[-1][1]}")


def armar_args(cli, modelo, esfuerzo, archivo_sistema):
    return [cli, "-p", "--model", modelo, "--effort", esfuerzo,
            "--tools", "", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
            "--system-prompt-file", archivo_sistema,
            "--output-format", "stream-json", "--verbose", "--include-partial-messages"]


# ---------- motor ----------

class Motor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cli = cfg.get("cli", os.path.expanduser("~/.local/bin/claude"))
        self.cupo = threading.BoundedSemaphore(cfg.get("max_simultaneas", 2))
        self.vacio = os.path.join(tempfile.gettempdir(), "susapi-vacio")  # cwd sin archivos
        os.makedirs(self.vacio, exist_ok=True)
        self.env = {**os.environ, "DISABLE_AUTOUPDATER": "1"}

    def correr(self, modelo, esfuerzo, sistema, prompt, al_delta=None):
        if not self.env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            raise ErrorApi(503, "No hay una cuenta conectada. Inicia sesión desde el panel.", "sin_cuenta")
        if not self.cupo.acquire(timeout=self.cfg.get("espera_cola_s", 120)):
            raise ErrorApi(503, "cola llena, intenta de nuevo", "ocupado")
        fd, ruta = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(sistema or self.cfg.get("sistema_por_defecto", "Eres un asistente útil."))
            return self._correr(armar_args(self.cli, modelo, esfuerzo, ruta), prompt, al_delta)
        finally:
            os.unlink(ruta)
            self.cupo.release()

    def _correr(self, args, prompt, al_delta):
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, cwd=self.vacio, env=self.env)
        reloj = threading.Timer(self.cfg.get("timeout_s", 300), p.kill)
        reloj.start()
        final, ruido = None, []
        try:
            p.stdin.write(prompt)
            p.stdin.close()
            for linea in p.stdout:
                try:
                    j = json.loads(linea)
                except ValueError:
                    ruido = (ruido + [linea.strip()])[-5:]
                    continue
                if j.get("type") == "stream_event" and al_delta:
                    ev = j.get("event", {})
                    d = ev.get("delta", {})
                    if ev.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                        al_delta(d["text"])
                elif j.get("type") == "result":
                    final = j
            p.wait()
        finally:
            reloj.cancel()
            if p.poll() is None:
                p.kill()
        if final is None:
            raise ErrorApi(502, "el motor no respondió: " + " | ".join(ruido)[-300:], "motor")
        if final.get("is_error"):
            msg = str(final.get("result") or final.get("api_error_status") or "error del motor")
            if "limit" in msg.lower() or final.get("api_error_status") == 429:
                seg = segundos_hasta(msg)
                cuando = f" Se renueva en {seg // 3600} h {seg % 3600 // 60} min." if seg else ""
                raise ErrorApi(429, "Se alcanzó el límite de uso de la suscripción." + cuando,
                               "limite_de_uso", seg or 300)
            raise ErrorApi(502, msg[:300], "motor")
        u = final.get("usage") or {}
        entrada = sum(u.get(k, 0) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        return final.get("result", ""), {"entrada": entrada, "salida": u.get("output_tokens", 0) or 0}


# ---------- HTTP ----------

def cargar_config():
    ruta = os.environ.get("SUSAPI_CONFIG", os.path.join(AQUI, "config.json"))
    with open(ruta) as f:
        cfg = json.load(f)
    claves = cfg.setdefault("claves", {})
    cambio = False
    for nombre, v in list(claves.items()):
        if not v.startswith("sha256:"):  # clave en texto plano: se reemplaza por su huella
            if len(v) < 24 or "CAMBIA" in v:
                sys.exit(f"config.json: la clave de '{nombre}' es de ejemplo o muy corta (mínimo 24).")
            claves[nombre], cambio = huella(v), True
    if not claves and not cfg.get("panel", True):
        sys.exit("config.json: sin claves y sin panel no hay forma de usar la API.")
    if cfg["perfil_por_defecto"] not in cfg["perfiles"]:
        sys.exit("config.json: perfil_por_defecto no existe en perfiles.")
    cfg.setdefault("ruta", "/api")
    cfg["_ruta"] = os.path.abspath(ruta)
    cfg["_uso"] = os.path.join(os.path.dirname(cfg["_ruta"]), "uso.jsonl")
    if cambio:
        guardar_config(cfg)
    return cfg


def huella(clave):
    return "sha256:" + hashlib.sha256(clave.encode()).hexdigest()


def guardar_texto(ruta, texto):
    tmp = ruta + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(texto)
    os.replace(tmp, ruta)


def guardar_config(cfg):
    guardar_json(cfg["_ruta"], {k: v for k, v in cfg.items() if not k.startswith("_")})


class App:
    def __init__(self, cfg):
        self.cfg, self.motor, self.lock = cfg, Motor(cfg), threading.RLock()
        self.esfuerzos, self.modelo_ok, self.huella = ESFUERZOS, MODELO_OK, huella
        self.panel = Panel(self) if cfg.get("panel", True) else None

    def guardar(self):
        with self.lock:
            guardar_config(self.cfg)

    def ruta_token(self):
        return os.path.expanduser(self.cfg.get("archivo_token", "~/.susapi.env"))

    def ruta_cuenta(self):
        return os.path.join(os.path.dirname(self.cfg["_ruta"]), "cuenta.json")

    def cambiar_token(self, token, etiqueta=""):
        """Inicia sesión con una cuenta (reemplaza la anterior). Las peticiones siguientes la usan sin reiniciar."""
        guardar_texto(self.ruta_token(), f"CLAUDE_CODE_OAUTH_TOKEN={token}\n")
        guardar_json(self.ruta_cuenta(), {"etiqueta": etiqueta,
                                          "desde": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        self.motor.env["CLAUDE_CODE_OAUTH_TOKEN"] = token

    def cerrar_cuenta(self):
        """Cierra la sesión de la cuenta: borra el token. Agentes y claves no cambian."""
        self.motor.env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        guardar_texto(self.ruta_token(), "")
        try:
            os.remove(self.ruta_cuenta())
        except FileNotFoundError:
            pass

    def cuenta_conectada(self):
        if not self.motor.env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            return None
        try:
            with open(self.ruta_cuenta()) as f:
                return json.load(f)
        except (OSError, ValueError):  # instalada antes de existir cuenta.json
            try:
                desde = datetime.fromtimestamp(os.path.getmtime(self.ruta_token()), timezone.utc)
                return {"etiqueta": "", "desde": desde.isoformat(timespec="seconds")}
            except OSError:
                return {"etiqueta": "", "desde": None}

    def agente(self, headers):
        h = headers.get("Authorization", "")
        clave = h[7:].strip() if h.lower().startswith("bearer ") else headers.get("x-api-key", "")
        if not clave:
            return None
        hc = huella(clave)
        for nombre, valor in list(self.cfg["claves"].items()):
            if hmac.compare_digest(hc, valor):
                return nombre
        return None

    def anotar(self, **dato):
        dato["t"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock, open(self.cfg["_uso"], "a") as f:
            f.write(json.dumps(dato, ensure_ascii=False) + "\n")

    def uso(self, ultimas=0):
        # ponytail: lee el archivo entero en cada consulta; rotar uso.jsonl si crece a cientos de MB
        tot, cola = {}, deque(maxlen=ultimas)
        try:
            with open(self.cfg["_uso"]) as f:
                for linea in f:
                    d = json.loads(linea)
                    cola.append(d)
                    a = tot.setdefault(d["agente"], {"peticiones": 0, "errores": 0, "entrada": 0, "salida": 0})
                    a["peticiones"] += 1
                    a["errores"] += 0 if d.get("ok") else 1
                    a["entrada"] += d.get("entrada", 0)
                    a["salida"] += d.get("salida", 0)
        except FileNotFoundError:
            pass
        return (tot, list(reversed(cola))) if ultimas else tot


class Manejador(BaseHTTPRequestHandler):
    app: App = None
    server_version = "susapi"
    sys_version = ""

    def log_message(self, fmt, *args):  # sin claves ni cuerpos en el log
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- utilidades
    def json_resp(self, status, obj, extra=None):
        cuerpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        for k, v in {**CABECERAS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(cuerpo)

    def error(self, e, openai):
        extra = {"Retry-After": str(e.reintentar_s or 300)} if e.status == 429 else None
        cuerpo = {"error": {"message": e.mensaje, "type": e.tipo}} if openai else {"error": {"mensaje": e.mensaje, "tipo": e.tipo}}
        self.json_resp(e.status, cuerpo, extra)

    def sse_inicio(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        for k, v in CABECERAS.items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def sse(self, obj):
        self.wfile.write(b"data: " + (obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()) + b"\n\n")
        self.wfile.flush()

    def leer_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            raise ErrorApi(413, "cuerpo demasiado grande")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ErrorApi(400, "JSON inválido")

    # -- rutas
    def panel(self, metodo):
        ruta = self.path.split("?")[0]
        return self.app.panel is not None and self.app.panel.manejar(self, metodo, ruta)

    def do_PUT(self):
        if not self.panel("PUT"):
            self.error(ErrorApi(404, "ruta no encontrada", "no_encontrado"), False)

    def do_DELETE(self):
        if not self.panel("DELETE"):
            self.error(ErrorApi(404, "ruta no encontrada", "no_encontrado"), False)

    def do_GET(self):
        if self.panel("GET"):
            return
        ruta, openai = self.path.split("?")[0], self.path.startswith("/v1/")
        if ruta == "/salud":
            return self.json_resp(200, {"ok": True, "nombre": self.app.cfg.get("nombre", "susapi")})
        agente = self.app.agente(self.headers)
        if not agente:
            return self.error(ErrorApi(401, "clave inválida", "no_autorizado"), openai)
        r, perfiles = self.app.cfg["ruta"], self.app.cfg["perfiles"]
        if ruta == f"{r}/perfiles":
            return self.json_resp(200, {"por_defecto": self.app.cfg["perfil_por_defecto"], "perfiles": perfiles})
        if ruta == f"{r}/uso":
            return self.json_resp(200, self.app.uso())
        if ruta == "/v1/models":
            return self.json_resp(200, {"object": "list", "data": [
                {"id": n, "object": "model", "created": 0, "owned_by": self.app.cfg.get("nombre", "susapi")} for n in perfiles]})
        self.error(ErrorApi(404, "ruta no encontrada", "no_encontrado"), openai)

    def do_POST(self):
        if self.panel("POST"):
            return
        ruta = self.path.split("?")[0]
        openai = ruta == "/v1/chat/completions"
        if not openai and ruta != f"{self.app.cfg['ruta']}/chat":
            return self.error(ErrorApi(404, "ruta no encontrada", "no_encontrado"), False)
        agente = self.app.agente(self.headers)
        if not agente:
            return self.error(ErrorApi(401, "clave inválida", "no_autorizado"), openai)
        t0, registro, empezo = time.time(), {"agente": agente, "ok": False}, False
        try:
            b = self.leer_json()
            if openai:
                perfil, m, e = resolver(self.app.cfg, b.get("model"), None, b.get("reasoning_effort"))
            else:
                perfil, m, e = resolver(self.app.cfg, b.get("perfil"), b.get("modelo"), b.get("esfuerzo"))
            sis_msgs, turnos = normalizar(b.get("messages") if openai else b.get("mensajes"))
            sistema = "\n\n".join(x for x in (b.get("sistema", ""), sis_msgs) if x)
            registro.update(perfil=perfil, modelo=m, esfuerzo=e)
            stream = bool(b.get("stream"))
            cid, creado = "susapi-" + uuid.uuid4().hex[:24], int(t0)

            def chunk(delta, fin=None):
                return {"id": cid, "object": "chat.completion.chunk", "created": creado, "model": perfil,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}

            al_delta = None
            if stream:
                def al_delta(txt):
                    nonlocal empezo
                    if not empezo:
                        self.sse_inicio()
                        empezo = True
                        if openai:
                            self.sse(chunk({"role": "assistant", "content": ""}))
                    self.sse(chunk({"content": txt}) if openai else {"texto": txt})

            texto, tokens = self.app.motor.correr(m, e, sistema, armar_prompt(turnos), al_delta)
            ms = int((time.time() - t0) * 1000)
            registro.update(ok=True, ms=ms, **tokens)
            if stream:
                if not empezo:
                    al_delta("")
                if openai:
                    self.sse(chunk({}, "stop"))
                    self.sse(b"[DONE]")
                else:
                    self.sse({"fin": True, "perfil": perfil, "tokens": tokens, "ms": ms})
            elif openai:
                self.json_resp(200, {"id": cid, "object": "chat.completion", "created": creado, "model": perfil,
                                     "choices": [{"index": 0, "message": {"role": "assistant", "content": texto},
                                                  "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": tokens["entrada"], "completion_tokens": tokens["salida"],
                                               "total_tokens": tokens["entrada"] + tokens["salida"]}})
            else:
                self.json_resp(200, {"texto": texto, "perfil": perfil, "modelo": m, "esfuerzo": e,
                                     "tokens": tokens, "ms": ms})
        except ErrorApi as ex:
            registro["error"] = ex.tipo
            if empezo:
                self.sse({"error": {"message" if openai else "mensaje": ex.mensaje, "type" if openai else "tipo": ex.tipo}})
            else:
                self.error(ex, openai)
        except (BrokenPipeError, ConnectionResetError):
            registro["error"] = "cliente_cerro"
        finally:
            registro.setdefault("ms", int((time.time() - t0) * 1000))
            self.app.anotar(**registro)


def main():
    cfg = cargar_config()
    Manejador.app = App(cfg)
    host, puerto = cfg.get("escuchar", "0.0.0.0"), int(cfg.get("puerto", 8787))
    srv = ThreadingHTTPServer((host, puerto), Manejador)
    srv.daemon_threads = True
    print(f"{cfg.get('nombre', 'susapi')} escuchando en http://{host}:{puerto}  (perfiles: {', '.join(cfg['perfiles'])})", flush=True)
    srv.serve_forever()


def selftest():
    cfg = {"perfil_por_defecto": "normal",
           "perfiles": {"normal": {"modelo": "sonnet", "esfuerzo": "medium"},
                        "pensador": {"modelo": "opus", "esfuerzo": "high"}}}
    assert resolver(cfg) == ("normal", "sonnet", "medium")
    assert resolver(cfg, "pensador") == ("pensador", "opus", "high")
    assert resolver(cfg, "pensador", esfuerzo="max") == ("pensador", "opus", "max")
    assert resolver(cfg, "haiku") == ("haiku", "haiku", "medium")          # modelo directo
    assert resolver(cfg, None, None, "minimal")[2] == "low"                # alias OpenAI
    for malo in ({"perfil": "--dangerously"}, {"modelo": "-x"}, {"esfuerzo": "ultra"}):
        try:
            resolver(cfg, **malo)
            raise AssertionError(malo)
        except ErrorApi as e:
            assert e.status == 400
    s, t = normalizar([{"role": "system", "content": "S"}, {"role": "user", "content": [{"type": "text", "text": "hola"}]}])
    assert s == "S" and t == [("usuario", "hola")] and armar_prompt(t) == "hola"
    s, t = normalizar([{"rol": "usuario", "texto": "a"}, {"rol": "asistente", "texto": "b"}, {"rol": "usuario", "texto": "c"}])
    p = armar_prompt(t)
    assert "[usuario]\na" in p and "[asistente]\nb" in p and p.endswith("c")
    try:
        normalizar([{"role": "assistant", "content": "x"}])
        raise AssertionError
    except ErrorApi:
        pass
    a = armar_args("claude", "opus", "high", "/tmp/s.txt")
    assert a[a.index("--model") + 1] == "opus" and a[a.index("--effort") + 1] == "high"
    assert a[a.index("--tools") + 1] == "" and "--no-session-persistence" in a
    t = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
    assert segundos_hasta("You've hit your 5-hour limit · resets 10:30pm (UTC)", t) == 9000
    assert segundos_hasta("resets 7am (UTC)", t) == 11 * 3600 and segundos_hasta("otra cosa", t) is None
    assert huella("x") == huella("x") and huella("x").startswith("sha256:")
    selftest_panel()
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--admin" in sys.argv:
        crear_admin(os.path.join(os.path.dirname(os.path.abspath(
            os.environ.get("SUSAPI_CONFIG", os.path.join(AQUI, "config.json")))), "admin.json"))
    else:
        main()
