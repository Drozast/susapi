# susapi

**Tu suscripción de Claude como API propia para tus agentes.**

susapi corre en tu servidor, usa el Claude Code oficial con *tu* sesión de Claude Pro o Max, y entrega una API con
**tu nombre, tus rutas y tus perfiles**. Tus agentes, scripts, n8n u opencode le hablan a tu API; no necesitan una
API key de pago por token.

**¿Primera vez? → [Tutorial paso a paso](TUTORIAL.md)** (15 minutos, sin experiencia con servidores) · [English](README.en.md)

> **Aviso importante.** susapi es una herramienta independiente: no está afiliada, respaldada ni patrocinada por
> Anthropic. "Claude" y "Claude Code" son marcas de sus dueños. Está pensada para **uso personal: tu cuenta, tu
> servidor, tus agentes**. No la uses para compartir tu cuenta con otras personas, revenderla ni juntar varias
> cuentas para sumar límites: eso infringe los términos del proveedor y puede terminar con tu cuenta suspendida.
> Revisa los términos vigentes de tu plan antes de usarla. Si el proveedor cambia sus reglas, la herramienta puede
> dejar de funcionar. Úsala bajo tu responsabilidad.

---

## Qué hace

```
 Tus agentes                  Tu servidor
 ───────────                  ──────────────────────────────────────────
 Hermes   ─┐                  ┌──────────┐      ┌────────────────────┐
 n8n       ├── HTTPS ───────▶ │  susapi  │ ───▶ │ Claude Code oficial│ ──▶ tu suscripción
 scripts  ─┘  (tu formato     └──────────┘      │ (sin herramientas) │
              u OpenAI)        clave por agente  └────────────────────┘
                               perfil → modelo + esfuerzo
```

- **Tu propia API:** `POST /api/chat` con perfiles que defines tú (`rapido`, `normal`, `pensador`…).
- **Compatible con OpenAI:** `POST /v1/chat/completions` para conectar herramientas existentes cambiando solo la URL.
- **Modelo y esfuerzo por petición:** cada perfil define modelo y esfuerzo (`low`, `medium`, `high`, `xhigh`, `max`), y se pueden sobrescribir en cada llamada.
- **Streaming** en los dos formatos.
- **Una clave por agente**, con uso por agente (peticiones y tokens) y revocación inmediata.
- **Panel web** con contraseña + 2FA obligatorio: agentes, perfiles, uso, y cerrar o iniciar la sesión de tu cuenta de Claude sin tocar la API.
- **Cola:** limita las peticiones simultáneas para no gastar tu cupo de golpe.
- **Sin dependencias:** Python 3 de la librería estándar. Nada que `pip install`.

## Requisitos

- Una suscripción de Claude Pro o Max.
- Un servidor Ubuntu o Debian con **1 vCPU, 1 GB de RAM y 6 GB de disco** como mínimo. Cada petición en curso usa unos 200 MB.
- HTTPS delante del puerto de susapi (el panel no funciona sin HTTPS).

**Opción recomendada:** un VPS de [Supertools](https://supertools.cl) (Chile). Creas el VPS, corres el instalador y
el subdominio con HTTPS se crea desde el panel de Supertools. susapi es gratis igual en cualquier servidor; si
quieres apoyar el proyecto, contrata ahí tu VPS.

## Instalación

Como root en el servidor:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)
```

El instalador:
1. Crea el usuario `susapi` (el servicio nunca corre como root) y agrega swap si hay poca RAM.
2. Instala Claude Code con el instalador oficial.
3. Te pide iniciar sesión con tu cuenta (`claude setup-token`): abres un enlace, autorizas y pegas el token.
4. Te pide crear el usuario del panel y te muestra un QR para tu app de códigos (Google Authenticator, 1Password, Authy…).
5. Deja el servicio `susapi` corriendo en systemd en el puerto 8787.

Después pon HTTPS delante del puerto 8787:
- **En Supertools:** crea un subdominio que apunte al puerto 8787 del VPS. Instala con
  `SUSAPI_PROXY=192.168.122.1 bash <(curl …)` para que el bloqueo por intentos vea la IP real del visitante.
- **En otro servidor:** Caddy (`reverse_proxy 127.0.0.1:8787`), Nginx con certificado o un túnel de Cloudflare. Si
  usas un proxy, pon su IP en `proxy_confiable` del `config.json`.

Entra a `https://TU-DOMINIO/panel`, crea un agente y copia su clave: se muestra una sola vez.

## Uso

### Tu formato: `POST /api/chat`

```bash
curl https://TU-DOMINIO/api/chat \
  -H "Authorization: Bearer sk-susapi-..." \
  -d '{
    "perfil": "pensador",
    "sistema": "Eres un asistente experto en contabilidad.",
    "mensajes": [
      { "rol": "usuario", "texto": "¿Qué es el IVA débito?" }
    ]
  }'
```

```json
{ "texto": "El IVA débito es…", "perfil": "pensador", "modelo": "opus", "esfuerzo": "high",
  "tokens": { "entrada": 431, "salida": 120 }, "ms": 6120 }
```

| Campo | Descripción |
|---|---|
| `perfil` | Nombre de un perfil. Si se omite, se usa el perfil por defecto. |
| `modelo` | Opcional: sobrescribe el modelo del perfil (`haiku`, `sonnet`, `opus` o un ID completo). |
| `esfuerzo` | Opcional: `low`, `medium`, `high`, `xhigh` o `max`. |
| `sistema` | Opcional: instrucciones de sistema. |
| `mensajes` | Historial: `[{ "rol": "usuario" \| "asistente", "texto": "…" }]`. El último debe ser del usuario. |
| `stream` | `true` para recibir la respuesta por partes (SSE): `data: {"texto": "…"}` y al final `data: {"fin": true, …}`. |

Otras rutas: `GET /api/perfiles` (perfiles disponibles), `GET /api/uso` (uso por agente) y `GET /salud`.

### Formato OpenAI: `POST /v1/chat/completions`

El `model` es el **nombre de tu perfil**. El esfuerzo va en `reasoning_effort`.

```python
from openai import OpenAI

cliente = OpenAI(base_url="https://TU-DOMINIO/v1", api_key="sk-susapi-...")
r = cliente.chat.completions.create(
    model="pensador",
    reasoning_effort="high",
    messages=[{"role": "user", "content": "Resume este texto: …"}],
)
print(r.choices[0].message.content)
```

Funciona con cualquier herramienta que permita una URL base compatible con OpenAI (n8n, opencode, LangChain,
LlamaIndex, Open WebUI…): URL base `https://TU-DOMINIO/v1`, clave `sk-susapi-…` y modelo = nombre del perfil.
`GET /v1/models` lista tus perfiles.

## Configuración

`/home/susapi/susapi/config.json` (se edita también desde el panel):

| Clave | Por defecto | Descripción |
|---|---|---|
| `nombre` | `susapi` | Nombre que muestra la API y el panel. |
| `escuchar` / `puerto` | `0.0.0.0` / `8787` | Dirección y puerto. |
| `ruta` | `/api` | Prefijo de tu formato propio. |
| `perfiles` | `rapido`, `normal`, `pensador` | `{ "nombre": { "modelo": "…", "esfuerzo": "…" } }` |
| `perfil_por_defecto` | `normal` | Perfil usado cuando no se indica uno. |
| `sistema_por_defecto` | — | Instrucción de sistema cuando la petición no trae una. |
| `max_simultaneas` | `2` | Peticiones al modelo en paralelo; las demás esperan en cola. |
| `espera_cola_s` / `timeout_s` | `120` / `300` | Espera máxima en la cola y por respuesta. |
| `panel` | `true` | Activa el panel en `/panel`. |
| `proxy_confiable` | `""` | IP del proxy o túnel; solo desde ahí se cree el encabezado `CF-Connecting-IP`. |
| `claves` | `{}` | Huellas sha256 de las claves de agentes (se administran desde el panel). |

Después de editar el archivo a mano: `systemctl restart susapi`.

## Seguridad

- El servicio corre como un usuario sin privilegios, con systemd endurecido (`ProtectSystem=strict`, `NoNewPrivileges`).
- Claude Code se ejecuta **sin herramientas, sin MCP y en una carpeta vacía**: un mensaje malicioso no puede ejecutar comandos ni leer archivos del servidor.
- Las claves de los agentes se guardan como huella sha256 y se muestran una sola vez.
- **Panel:**
  - Contraseña con scrypt y código TOTP obligatorio, con protección contra reuso del código.
  - 5 intentos fallidos por IP (o 30 en total) bloquean el login 15 minutos.
  - Cookie `__Host-` HttpOnly, Secure y SameSite=Strict; la sesión se cierra a los 10 minutos sin uso y a las 8 horas como máximo.
  - Protección CSRF (token, origen y tipo de contenido) y CSP estricta sin scripts en línea.
  - Auditoría de cada acción en `panel.jsonl`.
- Los registros no guardan el contenido de los mensajes, solo agente, perfil, modelo, esfuerzo, tokens y tiempo (`uso.jsonl`).

¿Perdiste el teléfono del 2FA? Por SSH: `su - susapi -c "cd ~/susapi && python3 server.py --admin"` y `systemctl restart susapi`.

## Limitaciones

- **Comparte el cupo** con tu uso normal de Claude. Lo que gasten tus agentes se descuenta de tu plan. Si se acaba,
  la API responde `429` con `Retry-After`: tu agente puede pasar a otro modelo.
- **Sin function calling:** los agentes no pueden pasarle `tools` a la API para que el modelo las llame. Sirve
  para texto, resúmenes, clasificación y JSON.
- **Latencia de arranque:** cada petición suma unos 3 segundos por iniciar Claude Code.
- Sin imágenes ni archivos adjuntos por ahora.

## Mantenimiento

```bash
systemctl status susapi                  # estado
journalctl -u susapi -f                  # registros
bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)   # actualizar susapi
su - susapi -c "~/.local/bin/claude update"                                            # actualizar Claude Code
python3 server.py --selftest             # pruebas
```

La sesión de la cuenta dura un año. Para renovarla o cambiar de cuenta: panel → **Cuenta de Claude** → *Cerrar sesión de la cuenta* y después *Iniciar sesión con tu cuenta de Claude*. Tus agentes y sus claves no cambian.

**Desinstalar:** `systemctl disable --now susapi && rm /etc/systemd/system/susapi.service && userdel -r susapi`

## Apoya el proyecto

susapi es gratis y lo seguirá siendo. Si te sirve:
- Monta tu instancia en un **[VPS de Supertools](https://supertools.cl)**: es la forma más directa de financiar su desarrollo, y además el subdominio con HTTPS es inmediato.
- Dale una ⭐ al repo y compártelo.
- Reporta errores o propone mejoras en *Issues*.

## Licencia

MIT. Hecho en Chile por [Supertools](https://supertools.cl).
