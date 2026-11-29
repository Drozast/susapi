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
 scripts  ─┘  (tu formato     └──────────┘      │ (sin acceso al     │
              u OpenAI)        clave por agente  │  servidor)         │
                               perfil → modelo   └────────────────────┘
```

- **Tu propia API:** `POST /api/chat` con perfiles que defines tú (`rapido`, `normal`, `pensador`…).
- **Compatible con OpenAI:** `POST /v1/chat/completions` para conectar herramientas existentes cambiando solo la URL.
- **Function calling:** `tools`, `tool_choice` y llamadas en paralelo, también en streaming. Tus agentes con herramientas funcionan.
- **Imágenes** (base64 o URL https), **`response_format`** JSON, **`usage`** real con caché y **errores estándar** (429, 503, 400) para que tus agentes pasen a su modelo de respaldo.
- **Modelo y esfuerzo por petición:** cada perfil define modelo y esfuerzo (`low`, `medium`, `high`, `xhigh`, `max`), y se pueden sobrescribir en cada llamada.
- **Streaming** en los dos formatos.
- **Una clave por agente**, con uso por agente (peticiones y tokens) y revocación inmediata.
- **Panel web** con contraseña + 2FA obligatorio: agentes, perfiles, uso, y cerrar o iniciar la sesión de tu cuenta de Claude sin tocar la API.
- **Cola:** limita las peticiones simultáneas para no gastar tu cupo de golpe.
- **Sin dependencias:** Python 3 de la librería estándar. Nada que `pip install`.

## Requisitos

- Una suscripción de Claude Pro o Max.
- Un servidor Ubuntu o Debian con **1 vCPU, 1 GB de RAM y 5 GB de disco** como mínimo. Cada petición en curso usa unos 230 MB (ver [Capacidad](#capacidad)).
- HTTPS delante del puerto de susapi (el panel no funciona sin HTTPS).

**Opción recomendada:** un VPS de [Supertools](https://supertools.cl) (Chile). Creas el VPS, corres el instalador y
el subdominio con HTTPS se crea desde el panel de Supertools. susapi es gratis igual en cualquier servidor; si
quieres apoyar el proyecto, contrata ahí tu VPS.

> **Probado en producción en el plan básico de VPS de Supertools: $2.990 CLP al mes (unos USD 2,99).**
> Es el plan de 1 vCPU, 1 GB de RAM y 5 GB de disco: con eso corre susapi con 2 o 3 peticiones simultáneas,
> el panel y el function calling. Todas las mediciones de este README se hicieron en ese plan.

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

Otras rutas: `GET /api/perfiles` (perfiles disponibles), `GET /api/uso` (uso por agente) y `GET /health` (sin clave: cuenta, sesión y cola).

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
LlamaIndex, Open WebUI, Hermes…): URL base `https://TU-DOMINIO/v1`, clave `sk-susapi-…` y modelo = nombre del perfil.
`GET /v1/models` lista tus perfiles con su `context_length`.

#### Herramientas (function calling)

```python
tools = [{"type": "function", "function": {
    "name": "list_dir", "description": "Lista un directorio",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]

r = cliente.chat.completions.create(model="normal", tools=tools,
                                    messages=[{"role": "user", "content": "¿Qué hay en /tmp?"}])
llamada = r.choices[0].message.tool_calls[0]       # finish_reason == "tool_calls"
# … ejecutas la herramienta en tu agente y devuelves el resultado:
r = cliente.chat.completions.create(model="normal", tools=tools, messages=[
    {"role": "user", "content": "¿Qué hay en /tmp?"},
    r.choices[0].message,
    {"role": "tool", "tool_call_id": llamada.id, "content": "a.txt\nb.log"},
])
```

- `tool_choice`: `"auto"` (por defecto), `"none"`, `"required"` o `{"type": "function", "function": {"name": "…"}}`.
- Varias llamadas en un mismo turno (en paralelo); `parallel_tool_calls: false` deja una por turno.
- Los `arguments` siempre son JSON válido y se validan contra el `parameters` de la herramienta; si el modelo se
  equivoca, susapi reintenta una vez por dentro.
- Los nombres vuelven exactos, sin prefijos.
- Con `stream: true` llegan los deltas de `tool_calls` (index, id, name y arguments por partes), el último chunk
  con `finish_reason` y `data: [DONE]`. Con `stream_options.include_usage` llega el `usage` al final.

Cómo funciona por dentro: susapi le muestra al modelo tus herramientas con su schema, y apenas el modelo pide
usarlas corta el turno y te las devuelve. **Nunca se ejecutan en el servidor de susapi**: las ejecuta tu agente.

#### Otros detalles del formato OpenAI

- `system` y `developer` se usan como instrucciones de sistema.
- `content` puede ser texto o lista de partes: `text` e `image_url` (`data:image/…;base64,…` o `https://…`).
  Otros tipos responden `400`.
- `response_format`: `json_object` y `json_schema` se respetan (se valida el JSON y se reintenta una vez).
- Se aceptan e ignoran: `temperature`, `top_p`, `max_tokens`, `max_completion_tokens`, `stop`, `seed`, `user`,
  `n`, `extra_body`…
- `usage` real: `prompt_tokens` (incluye la caché), `completion_tokens`, `total_tokens` y
  `prompt_tokens_details.cached_tokens`.
- El prompt va por la entrada estándar del proceso, así que no hay límite por largo de argumentos
  (probado con conversaciones de cientos de miles de tokens).

#### Errores

| HTTP | `error.type` / `error.code` | Cuándo |
|---|---|---|
| 400 | `invalid_request_error` / `invalid_request` | Petición inválida (perfil, imagen o contenido no soportado…) |
| 400 | `invalid_request_error` / `context_length_exceeded` | La conversación no cabe en el contexto del modelo |
| 401 | `authentication_error` / `invalid_api_key` | Clave del agente inválida o revocada |
| 429 | `rate_limit_error` / `rate_limit` | Se acabó el cupo de la suscripción. `Retry-After` = segundos hasta la renovación |
| 503 | `server_error` / `overloaded` | Cola llena o modelo sobrecargado (con `Retry-After`) |
| 503 | `server_error` / `account_not_connected` · `session_expired` | No hay cuenta con sesión o venció: inicia sesión en el panel |
| 504 | `server_error` / `timeout` | El turno superó `timeout_s` |

Nunca se responde `200` con una disculpa en vez de un error: tu agente puede pasar a su modelo de respaldo.

**Turnos largos detrás de un proxy:** Cloudflare y otros proxies cortan la conexión si pasan ~100 s sin datos.
Si una respuesta tarda más de 45 s, susapi manda un latido (`: ping` en streaming, espacios en blanco antes del
JSON en las respuestas normales). Desde ese momento el código HTTP ya salió como `200`, así que un error que ocurra
después llega en el cuerpo (`{"error": …}`). Para turnos largos, usa `stream: true`.

## Configuración

`/home/susapi/susapi/config.json` (se edita también desde el panel):

| Clave | Por defecto | Descripción |
|---|---|---|
| `nombre` | `susapi` | Nombre que muestra la API y el panel. |
| `escuchar` / `puerto` | `0.0.0.0` / `8787` | Dirección y puerto. |
| `ruta` | `/api` | Prefijo de tu formato propio. |
| `perfiles` | `rapido`, `normal`, `pensador` | `{ "nombre": { "modelo": "…", "esfuerzo": "…", "contexto": 200000 } }`. `contexto` es opcional y es el `context_length` que informa `/v1/models` (por defecto 200000). |
| `perfil_por_defecto` | `normal` | Perfil usado cuando no se indica uno. |
| `sistema_por_defecto` | — | Instrucción de sistema cuando la petición no trae una. |
| `max_simultaneas` | `2` | Peticiones al modelo en paralelo. Las demás esperan en una cola FIFO (en orden de llegada). |
| `max_en_cola` | `50` | Máximo de peticiones esperando; si se llena, `503` con `Retry-After`. |
| `espera_cola_s` | `120` | Espera máxima en la cola antes de responder `503`. |
| `timeout_s` | `300` | Tiempo máximo por turno (hasta `1800` para contextos grandes). |
| `max_cuerpo_mb` | `50` | Tamaño máximo de una petición (conversaciones largas e imágenes). |
| `panel` | `true` | Activa el panel en `/panel`. |
| `proxy_confiable` | `""` | IP del proxy o túnel; solo desde ahí se cree el encabezado `CF-Connecting-IP`. |
| `claves` | `{}` | Huellas sha256 de las claves de agentes (se administran desde el panel). |

Después de editar el archivo a mano: `systemctl restart susapi`.

## Seguridad

- El servicio corre como un usuario sin privilegios, con systemd endurecido (`ProtectSystem=strict`, `NoNewPrivileges`).
- Claude Code se ejecuta **sin sus herramientas propias y en una carpeta vacía**: un mensaje malicioso no puede ejecutar comandos ni leer archivos del servidor. Las herramientas de tus agentes se exponen con un servidor MCP que nunca ejecuta nada: solo devuelve la llamada a tu agente.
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
- **Latencia de arranque:** cada petición suma unos 3 segundos por iniciar Claude Code.
- **El historial con herramientas** se le entrega al modelo como una transcripción estructurada (Claude Code no
  permite inyectar llamadas anteriores "nativas"). Funciona bien en la práctica, pero es una aproximación.
- **`tool_choice: "required"`** se pide por instrucción y se reintenta una vez; en casos raros el modelo puede
  responder con texto.
- **Agentes con herramientas consumen mucho cupo:** cada paso de la tarea es una petición. Con varios agentes, un
  plan Pro se agota rápido.

## Capacidad

Medido en el plan básico de VPS de Supertools ($2.990 CLP/mes: 1 vCPU, 1 GB de RAM, 5 GB de disco, Ubuntu 22.04):

| | |
|---|---|
| RAM por petición en curso | ~230 MB (con o sin herramientas, también con prompts de cientos de miles de tokens) |
| 3 peticiones simultáneas | ~410 MB en total |
| Latencia | ~3 s de arranque + lo que tarde el modelo |

VPS sugerido según cuántas peticiones simultáneas quieras (`max_simultaneas`):

| Simultáneas | RAM del VPS |
|---|---|
| 2–3 | 1 GB (+ 1 GB de swap) — el plan básico de Supertools |
| 4–6 | 2 GB |
| 7–10 | 3–4 GB |

Regla: unos 300 MB para el sistema más 250 MB por petición simultánea. Si tienes más agentes que simultáneas,
los demás esperan en la cola: con 9 agentes no necesitas 9 simultáneas.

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

## Estructura del proyecto

| Archivo | Qué hace |
|---|---|
| `server.py` | Servidor HTTP, formato propio `/api/chat`, cola FIFO, motor (ejecuta Claude Code) y `/health` |
| `compat.py` | Ruta compatible con OpenAI: function calling, streaming, imágenes, `response_format` y errores estándar |
| `mcp_stub.py` | Servidor MCP mínimo que expone las herramientas de tus agentes sin ejecutar nada |
| `panel.py` + `panel/` | Panel web: login con 2FA, agentes, perfiles, cuenta de Claude, tutorial de conexión, actividad |
| `instalar.sh` | Instalador y actualizador de un comando |
| `config.example.json` | Configuración de ejemplo |
| `TUTORIAL.md` | Guía paso a paso para quien nunca ha usado un servidor |

Pruebas: `python3 server.py --selftest`. Sin dependencias: solo Python 3.10+ de la librería estándar.

## Apoya el proyecto

susapi es gratis y lo seguirá siendo. Si te sirve:
- Monta tu instancia en un **[VPS de Supertools](https://supertools.cl)**: es la forma más directa de financiar su desarrollo, y además el subdominio con HTTPS es inmediato.
- Dale una ⭐ al repo y compártelo.
- Reporta errores o propone mejoras en *Issues*.

## Licencia

MIT. Hecho en Chile por [Supertools](https://supertools.cl).
