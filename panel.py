"""Panel de administración de susapi.

Seguridad:
- Contraseña con scrypt (sal propia) + código TOTP obligatorio (RFC 6238), con protección contra reuso del código.
- Bloqueo por intentos: 5 fallidos por IP o 30 globales en 15 min bloquean el login 15 min.
- Sesión en memoria; cookie __Host- HttpOnly + Secure + SameSite=Strict; 10 min de inactividad, 8 h máximo.
- Cambios exigen encabezado X-CSRF de la sesión, Content-Type JSON y Origin del mismo sitio.
- CSP estricta (sin scripts en línea), sin iframes, HSTS, no-store.
- Las claves de agentes se guardan como huella sha256 y se muestran una sola vez.
- Auditoría de cada acción en panel.jsonl.
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.cookies import SimpleCookie

AQUI = os.path.dirname(os.path.abspath(__file__))
NOMBRE_OK = re.compile(r"[a-z0-9][a-z0-9_-]{1,31}")
COOKIE = "__Host-susapi"
INACTIVIDAD, MAXIMA = 600, 8 * 3600
VENTANA, MAX_IP, MAX_GLOBAL = 900, 5, 30
CABECERAS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
}
ESTATICOS = {
    "/panel": ("index.html", "text/html; charset=utf-8"),
    "/panel/": ("index.html", "text/html; charset=utf-8"),
    "/panel/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/panel/app.css": ("app.css", "text/css; charset=utf-8"),
}


# ---------- criptografía ----------

def hash_clave(clave, sal=None):
    sal = sal or secrets.token_bytes(16)
    h = hashlib.scrypt(clave.encode(), salt=sal, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    return sal.hex() + ":" + h.hex()


def verificar_clave(clave, guardado):
    sal = bytes.fromhex(guardado.split(":")[0])
    return hmac.compare_digest(hash_clave(clave, sal), guardado)


def totp(secreto_b32, contador):
    clave = base64.b32decode(secreto_b32)
    d = hmac.new(clave, struct.pack(">Q", contador), "sha1").digest()
    o = d[-1] & 15
    return f"{(struct.unpack('>I', d[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def contador_totp(secreto_b32, codigo, ahora=None):
    """Devuelve el contador que calza (ventana ±30 s) o None."""
    if not re.fullmatch(r"\d{6}", codigo or ""):
        return None
    c = int((ahora or time.time()) // 30)
    for k in (c - 1, c, c + 1):
        if hmac.compare_digest(totp(secreto_b32, k), codigo):
            return k
    return None


def sha(x):
    return hashlib.sha256(x.encode()).hexdigest()


# ---------- administrador (CLI) ----------

def guardar_json(ruta, datos):
    tmp = ruta + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ruta)


def crear_admin(ruta):
    """python3 server.py --admin : crea o reemplaza al administrador (contraseña + 2FA nuevo)."""
    usuario = os.environ.get("SUSAPI_ADMIN_USUARIO") or input("Usuario del panel [admin]: ").strip() or "admin"
    clave = os.environ.get("SUSAPI_ADMIN_CLAVE")
    if not clave:
        clave = getpass.getpass("Contraseña (mínimo 12): ")
        if clave != getpass.getpass("Repítela: "):
            sys.exit("No coinciden.")
    if len(clave) < 12:
        sys.exit("La contraseña debe tener al menos 12 caracteres.")
    secreto = base64.b32encode(secrets.token_bytes(20)).decode()
    guardar_json(ruta, {"usuario": usuario, "clave": hash_clave(clave), "totp": secreto})
    uri = f"otpauth://totp/susapi:{usuario}?secret={secreto}&issuer=susapi&digits=6&period=30"
    print("\nAdministrador guardado. Agrega esta cuenta a tu app de códigos (Google Authenticator, 1Password, etc.):")
    print(f"  Clave de configuración: {secreto}\n  {uri}\n")
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ansiutf8", uri])
    print("Reinicia el servicio para cerrar las sesiones abiertas: systemctl restart susapi")


# ---------- panel ----------

class Panel:
    def __init__(self, app):
        self.app = app
        self.ruta_admin = os.path.join(os.path.dirname(app.cfg["_ruta"]), "admin.json")
        self.ruta_audit = os.path.join(os.path.dirname(app.cfg["_ruta"]), "panel.jsonl")
        self.sesiones, self.fallos, self.fallos_global = {}, {}, deque()
        self.ultimo_contador = 0
        self.lock = threading.Lock()

    # -- utilidades
    def ip(self, h):
        par = h.client_address[0]
        if par == self.app.cfg.get("proxy_confiable"):
            return (h.headers.get("CF-Connecting-IP") or par).strip()
        return par

    def auditar(self, h, accion, ok=True, **extra):
        dato = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ip": self.ip(h),
                "accion": accion, "ok": ok, **extra}
        with self.lock, open(self.ruta_audit, "a") as f:
            f.write(json.dumps(dato, ensure_ascii=False) + "\n")

    def enviar(self, h, status, cuerpo, tipo="application/json; charset=utf-8", extra=None):
        if not isinstance(cuerpo, bytes):
            cuerpo = json.dumps(cuerpo, ensure_ascii=False).encode()
        h.send_response(status)
        h.send_header("Content-Type", tipo)
        h.send_header("Content-Length", str(len(cuerpo)))
        for k, v in {**CABECERAS, **(extra or {})}.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(cuerpo)

    def err(self, h, status, mensaje):
        self.enviar(h, status, {"error": mensaje})

    def bloqueado(self, ip):
        corte = time.time() - VENTANA
        with self.lock:
            while self.fallos_global and self.fallos_global[0] < corte:
                self.fallos_global.popleft()
            q = self.fallos.get(ip)
            while q and q[0] < corte:
                q.popleft()
            if q is not None and not q:
                del self.fallos[ip]
            return len(self.fallos.get(ip, ())) >= MAX_IP or len(self.fallos_global) >= MAX_GLOBAL

    def fallo(self, ip):
        ahora = time.time()
        with self.lock:
            self.fallos.setdefault(ip, deque()).append(ahora)
            self.fallos_global.append(ahora)

    def sesion(self, h):
        c = SimpleCookie()
        try:
            c.load(h.headers.get("Cookie", ""))
        except Exception:
            return None
        if COOKIE not in c:
            return None
        clave = sha(c[COOKIE].value)
        ahora = time.time()
        with self.lock:
            s = self.sesiones.get(clave)
            if not s:
                return None
            if ahora - s["ultimo"] > INACTIVIDAD or ahora - s["creado"] > MAXIMA:
                del self.sesiones[clave]
                return None
            s["ultimo"] = ahora
            return s

    def mismo_origen(self, h):
        origen = h.headers.get("Origin")
        host = h.headers.get("Host", "")
        return origen in (None, f"https://{host}", f"http://{host}") and \
            h.headers.get("Content-Type", "").split(";")[0].strip() == "application/json"

    def leer(self, h):
        n = int(h.headers.get("Content-Length") or 0)
        if n > 20_000:
            return None
        try:
            d = json.loads(h.rfile.read(n) or b"{}")
            return d if isinstance(d, dict) else None
        except ValueError:
            return None

    # -- entrada
    def manejar(self, h, metodo, ruta):
        if not (ruta == "/panel" or ruta.startswith("/panel/")):
            return False
        if metodo == "GET" and ruta in ESTATICOS:
            archivo, tipo = ESTATICOS[ruta]
            with open(os.path.join(AQUI, "panel", archivo), "rb") as f:
                self.enviar(h, 200, f.read(), tipo)
            return True
        if not ruta.startswith("/panel/api/"):
            self.err(h, 404, "no encontrado")
            return True
        accion = ruta[len("/panel/api/"):]
        if metodo != "GET" and not self.mismo_origen(h):
            self.err(h, 403, "origen no permitido")
            return True
        if accion == "login" and metodo == "POST":
            self.login(h)
            return True
        s = self.sesion(h)
        if not s:
            self.err(h, 401, "sesión vencida")
            return True
        if metodo != "GET" and not hmac.compare_digest(h.headers.get("X-CSRF", ""), s["csrf"]):
            self.err(h, 403, "token CSRF inválido")
            return True
        try:
            self.rutear(h, metodo, accion, s)
        except ValueError as e:
            self.err(h, 400, str(e))
        return True

    def login(self, h):
        ip = self.ip(h)
        if self.bloqueado(ip):
            self.auditar(h, "login", False, motivo="bloqueado")
            return self.err(h, 429, "demasiados intentos, espera 15 minutos")
        d = self.leer(h) or {}
        try:
            with open(self.ruta_admin) as f:
                admin = json.load(f)
        except FileNotFoundError:
            return self.err(h, 503, "panel sin administrador: ejecuta python3 server.py --admin")
        usuario, clave, codigo = str(d.get("usuario", "")), str(d.get("clave", "")), str(d.get("codigo", ""))
        ok_clave = verificar_clave(clave[:256], admin["clave"])  # siempre se calcula: mismo tiempo
        ok_usuario = hmac.compare_digest(usuario.encode(), admin["usuario"].encode())
        k = contador_totp(admin["totp"], codigo)
        with self.lock:
            ok_codigo = k is not None and k > self.ultimo_contador
            if ok_clave and ok_usuario and ok_codigo:
                self.ultimo_contador = k
        if not (ok_clave and ok_usuario and ok_codigo):
            self.fallo(ip)
            self.auditar(h, "login", False)
            time.sleep(1)
            return self.err(h, 401, "usuario, contraseña o código incorrectos")
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        ahora = time.time()
        with self.lock:
            self.fallos.pop(ip, None)
            self.sesiones[sha(token)] = {"creado": ahora, "ultimo": ahora, "csrf": csrf, "ip": ip}
        self.auditar(h, "login")
        self.enviar(h, 200, {"csrf": csrf}, extra={
            "Set-Cookie": f"{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={MAXIMA}"})

    # -- acciones con sesión
    def rutear(self, h, metodo, accion, s):
        app, cfg = self.app, self.app.cfg
        partes = accion.split("/")
        if metodo == "GET" and accion == "estado":
            return self.enviar(h, 200, self.estado(s))
        if metodo == "POST" and accion == "salir":
            with self.lock:
                self.sesiones = {k: v for k, v in self.sesiones.items() if v is not s}
            self.auditar(h, "salir")
            return self.enviar(h, 200, {"ok": True}, extra={
                "Set-Cookie": f"{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"})
        d = self.leer(h) if metodo in ("POST", "PUT") else {}
        if d is None:
            raise ValueError("JSON inválido")

        if metodo == "POST" and accion == "agentes":
            nombre = str(d.get("nombre", ""))
            if not NOMBRE_OK.fullmatch(nombre):
                raise ValueError("nombre: 2-32 caracteres, minúsculas, números, - o _")
            if nombre in cfg["claves"]:
                raise ValueError("ya existe un agente con ese nombre")
            clave = "sk-susapi-" + secrets.token_urlsafe(32)
            with app.lock:
                cfg["claves"][nombre] = app.huella(clave)
                app.guardar()
            self.auditar(h, "crear_agente", agente=nombre)
            return self.enviar(h, 200, {"clave": clave, "estado": self.estado(s)})

        if metodo == "DELETE" and len(partes) == 2 and partes[0] == "agentes":
            with app.lock:
                if cfg["claves"].pop(partes[1], None) is None:
                    raise ValueError("no existe")
                app.guardar()
            self.auditar(h, "revocar_agente", agente=partes[1])
            return self.enviar(h, 200, self.estado(s))

        if metodo == "PUT" and len(partes) == 2 and partes[0] == "perfiles":
            nombre, modelo, esfuerzo = partes[1], str(d.get("modelo", "")), str(d.get("esfuerzo", ""))
            if not NOMBRE_OK.fullmatch(nombre):
                raise ValueError("nombre de perfil inválido")
            if not app.modelo_ok.fullmatch(modelo):
                raise ValueError("modelo inválido")
            if esfuerzo not in app.esfuerzos:
                raise ValueError("esfuerzo inválido")
            with app.lock:
                cfg["perfiles"][nombre] = {"modelo": modelo, "esfuerzo": esfuerzo}
                app.guardar()
            self.auditar(h, "guardar_perfil", perfil=nombre, modelo=modelo, esfuerzo=esfuerzo)
            return self.enviar(h, 200, self.estado(s))

        if metodo == "DELETE" and len(partes) == 2 and partes[0] == "perfiles":
            with app.lock:
                if partes[1] == cfg["perfil_por_defecto"]:
                    raise ValueError("no puedes borrar el perfil por defecto")
                if cfg["perfiles"].pop(partes[1], None) is None:
                    raise ValueError("no existe")
                app.guardar()
            self.auditar(h, "borrar_perfil", perfil=partes[1])
            return self.enviar(h, 200, self.estado(s))

        if metodo == "POST" and accion == "por-defecto":
            perfil = str(d.get("perfil", ""))
            with app.lock:
                if perfil not in cfg["perfiles"]:
                    raise ValueError("perfil no existe")
                cfg["perfil_por_defecto"] = perfil
                app.guardar()
            self.auditar(h, "perfil_por_defecto", perfil=perfil)
            return self.enviar(h, 200, self.estado(s))

        if metodo == "POST" and accion == "probar":
            perfil = str(d.get("perfil", cfg["perfil_por_defecto"]))
            if perfil not in cfg["perfiles"]:
                raise ValueError("perfil no existe")
            p, t0 = cfg["perfiles"][perfil], time.time()
            try:
                texto, tokens = app.motor.correr(p["modelo"], p["esfuerzo"], None, "Responde solo con la palabra: listo")
                r = {"ok": True, "texto": texto, "tokens": tokens}
            except Exception as e:  # ErrorApi u otro: se muestra el motivo
                r = {"ok": False, "texto": getattr(e, "mensaje", str(e))}
            r["ms"] = int((time.time() - t0) * 1000)
            self.auditar(h, "probar_motor", r["ok"], perfil=perfil)
            return self.enviar(h, 200, r)

        if metodo == "POST" and accion == "clave":
            with open(self.ruta_admin) as f:
                admin = json.load(f)
            actual, nueva = str(d.get("actual", ""))[:256], str(d.get("nueva", ""))
            k = contador_totp(admin["totp"], str(d.get("codigo", "")))
            if not verificar_clave(actual, admin["clave"]) or k is None or k <= self.ultimo_contador:
                self.fallo(self.ip(h))
                self.auditar(h, "cambiar_clave", False)
                raise ValueError("contraseña actual o código incorrectos")
            if len(nueva) < 12:
                raise ValueError("la nueva contraseña debe tener al menos 12 caracteres")
            self.ultimo_contador = k
            admin["clave"] = hash_clave(nueva)
            guardar_json(self.ruta_admin, admin)
            with self.lock:  # cierra las demás sesiones
                self.sesiones = {k2: v for k2, v in self.sesiones.items() if v is s}
            self.auditar(h, "cambiar_clave")
            return self.enviar(h, 200, {"ok": True})

        self.err(h, 404, "acción no encontrada")

    def estado(self, s):
        cfg = self.app.cfg
        uso, ultimas = self.app.uso(ultimas=50)
        return {
            "csrf": s["csrf"],
            "nombre": cfg.get("nombre", "susapi"),
            "perfil_por_defecto": cfg["perfil_por_defecto"],
            "perfiles": cfg["perfiles"],
            "esfuerzos": list(self.app.esfuerzos),
            "agentes": [{"nombre": n, **uso.get(n, {"peticiones": 0, "errores": 0, "entrada": 0, "salida": 0})}
                        for n in cfg["claves"]],
            "ultimas": ultimas,
            "max_simultaneas": cfg.get("max_simultaneas", 2),
            "cierra_en_s": INACTIVIDAD,
        }


def selftest_panel():
    # RFC 6238, secreto ASCII "12345678901234567890", T=59 -> 94287082 (6 dígitos: 287082)
    s = base64.b32encode(b"12345678901234567890").decode()
    assert totp(s, 1) == "287082"
    assert contador_totp(s, "287082", ahora=59) == 1
    assert contador_totp(s, "000000", ahora=59) is None and contador_totp(s, "abc", ahora=59) is None
    g = hash_clave("una-clave-larga")
    assert verificar_clave("una-clave-larga", g) and not verificar_clave("otra", g)
    assert NOMBRE_OK.fullmatch("hermes-1") and not NOMBRE_OK.fullmatch("../x") and not NOMBRE_OK.fullmatch("A")
    print("selftest panel ok")
