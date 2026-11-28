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
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import compat
from compat import ErrorApi, error_del_motor, error_openai, segundos_hasta, selftest_compat
from panel import CABECERAS, Panel, crear_admin, guardar_json, selftest_panel

AQUI = os.path.dirname(os.path.abspath(__file__))
ESFUERZOS = ("low", "medium", "high", "xhigh", "max")
ALIAS_ESFUERZO = {"minimal": "low", "none": "low", "bajo": "low", "medio": "medium", "alto": "high"}
MODELO_OK = re.compile(r"[a-z0-9][a-z0-9.\-\[\]]{0,63}")  # evita valores que el CLI lea como flags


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

class Cola:
    """Cola FIFO: max_simultaneas en curso; las demás esperan en orden de llegada."""

    def __init__(self, maximo, max_esperando):
        self.maximo, self.max_esperando = max(1, maximo), max(0, max_esperando)
        self.cv, self.fila, self.activas = threading.Condition(), deque(), 0

    def entrar(self, timeout):
        yo = object()
        with self.cv:
            if len(self.fila) >= self.max_esperando and self.activas >= self.maximo:
                return False
            self.fila.append(yo)
            ok = self.cv.wait_for(lambda: self.fila[0] is yo and self.activas < self.maximo, timeout)
            self.fila.remove(yo)
            if ok:
                self.activas += 1
            self.cv.notify_all()
            return ok

    def salir(self):
        with self.cv:
            self.activas -= 1
            self.cv.notify_all()

    def estado(self):
        return {"activas": self.activas, "esperando": len(self.fila), "max_simultaneas": self.maximo}


class Motor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cli = cfg.get("cli", os.path.expanduser("~/.local/bin/claude"))
        self.cola = Cola(int(cfg.get("max_simultaneas", 2)), int(cfg.get("max_en_cola", 50)))
        self.vacio = os.path.join(tempfile.gettempdir(), "susapi-vacio")  # cwd sin archivos
        os.makedirs(self.vacio, exist_ok=True)
        self.env = {**os.environ, "DISABLE_AUTOUPDATER": "1"}
        self.sesion = {"estado": "desconocido", "t": None}

    def timeout(self):
        return max(10, min(int(self.cfg.get("timeout_s", 300)), 1800))

    def _marcar(self, estado):
        self.sesion = {"estado": estado, "t": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def proceso(self, args, entrada, al_evento=None):
        """Corre el CLI con un turno de la cola. al_evento(j) -> True corta el proceso (y devuelve None).
        Devuelve el evento final 'result'; si trae error, lanza el ErrorApi que corresponde."""
        if not self.env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            raise ErrorApi(503, "No hay una cuenta conectada. Inicia sesión desde el panel.", "sin_cuenta", 60)
        if not self.cola.entrar(self.cfg.get("espera_cola_s", 120)):
            raise ErrorApi(503, "Cola llena: hay demasiadas peticiones en espera, intenta en unos segundos.", "ocupado", 15)
        try:
            final = self._proceso(args, entrada, al_evento)
            if final is not None and final.get("is_error"):
                raise error_del_motor(final)
            self._marcar("ok")
            return final
        except ErrorApi as e:
            if e.tipo in ("limite_de_uso", "sesion_vencida"):
                self._marcar(e.tipo)
            raise
        finally:
            self.cola.salir()

    def _proceso(self, args, entrada, al_evento):
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", cwd=self.vacio, env=self.env,
                             start_new_session=True)  # grupo propio: al cortar muere también el servidor MCP

        def matar():
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        vencio = threading.Event()
        reloj = threading.Timer(self.timeout(), lambda: (vencio.set(), matar()))
        reloj.start()

        def escribir():  # en otro hilo: entradas grandes no bloquean la lectura
            try:
                p.stdin.write(entrada)
                p.stdin.close()
            except OSError:
                pass

        threading.Thread(target=escribir, daemon=True).start()
        final, ruido, cortado = None, [], False
        try:
            for linea in p.stdout:
                try:
                    j = json.loads(linea)
                except ValueError:
                    ruido = (ruido + [linea.strip()])[-5:]
                    continue
                if j.get("type") == "result":
                    final = j
                elif al_evento and al_evento(j):
                    cortado = True
                    break
        finally:
            reloj.cancel()
            matar()
            p.wait()
        if vencio.is_set():
            raise ErrorApi(504, f"La respuesta tardó más de {self.timeout()} s (timeout_s).", "timeout")
        if cortado:
            return None
        if final is None:
            raise ErrorApi(502, "el motor no respondió: " + " | ".join(ruido)[-300:], "motor")
        return final

    def correr(self, modelo, esfuerzo, sistema, prompt, al_delta=None):
        """Formato propio (/api/chat): texto de entrada, texto de salida."""
        fd, ruta = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(sistema or self.cfg.get("sistema_por_defecto", "Eres un asistente útil."))

            def al_evento(j):
                if al_delta and j.get("type") == "stream_event":
                    ev = j.get("event", {})
                    d = ev.get("delta", {})
                    if ev.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                        al_delta(d["text"])
                return False

            final = self.proceso(armar_args(self.cli, modelo, esfuerzo, ruta), prompt, al_evento)
        finally:
            os.unlink(ruta)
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
        self.resolver = lambda perfil, esfuerzo: resolver(cfg, perfil, None, esfuerzo)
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
        extra = {"Retry-After": str(e.reintentar_s or 300)} if e.reintentar_s or e.status == 429 else None
        cuerpo = error_openai(e) if openai else {"error": {"mensaje": e.mensaje, "tipo": e.tipo}}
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
        if n > int(self.app.cfg.get("max_cuerpo_mb", 50)) * 1_000_000:
            raise ErrorApi(413, "cuerpo demasiado grande (max_cuerpo_mb)")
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
        if ruta in ("/salud", "/health"):
            m = self.app.motor
            return self.json_resp(200, {"ok": True, "nombre": self.app.cfg.get("nombre", "susapi"),
                                        "cuenta": "conectada" if m.env.get("CLAUDE_CODE_OAUTH_TOKEN") else "sin_cuenta",
                                        "sesion": m.sesion, "cola": m.cola.estado()})
        agente = self.app.agente(self.headers)
        if not agente:
            return self.error(ErrorApi(401, "clave inválida", "no_autorizado"), openai)
        r, perfiles = self.app.cfg["ruta"], self.app.cfg["perfiles"]
        if ruta == f"{r}/perfiles":
            return self.json_resp(200, {"por_defecto": self.app.cfg["perfil_por_defecto"], "perfiles": perfiles})
        if ruta == f"{r}/uso":
            return self.json_resp(200, self.app.uso())
        if ruta == "/v1/models":
            return self.json_resp(200, compat.modelos(self.app.cfg))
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
            if not isinstance(b, dict):
                raise ErrorApi(400, "el cuerpo debe ser un objeto JSON")
            if openai:
                return compat.chat(self.app, self, b, registro)
            perfil, m, e = resolver(self.app.cfg, b.get("perfil"), b.get("modelo"), b.get("esfuerzo"))
            sis_msgs, turnos = normalizar(b.get("mensajes"))
            sistema = "\n\n".join(x for x in (b.get("sistema", ""), sis_msgs) if x)
            registro.update(perfil=perfil, modelo=m, esfuerzo=e)
            stream = bool(b.get("stream"))
            al_delta = None
            if stream:
                def al_delta(txt):
                    nonlocal empezo
                    if not empezo:
                        self.sse_inicio()
                        empezo = True
                    self.sse({"texto": txt})

            texto, tokens = self.app.motor.correr(m, e, sistema, armar_prompt(turnos), al_delta)
            ms = int((time.time() - t0) * 1000)
            registro.update(ok=True, ms=ms, **tokens)
            if stream:
                if not empezo:
                    al_delta("")
                self.sse({"fin": True, "perfil": perfil, "tokens": tokens, "ms": ms})
            else:
                self.json_resp(200, {"texto": texto, "perfil": perfil, "modelo": m, "esfuerzo": e,
                                     "tokens": tokens, "ms": ms})
        except ErrorApi as ex:
            registro["error"] = ex.tipo
            if empezo:
                self.sse({"error": {"mensaje": ex.mensaje, "tipo": ex.tipo}})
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
    c = Cola(1, 1)
    assert c.entrar(1) and not c.entrar(0.05)  # lleno: el segundo espera y vence
    c.salir()
    assert c.entrar(0.05) and c.estado() == {"activas": 1, "esperando": 0, "max_simultaneas": 1}
    selftest_compat()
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
