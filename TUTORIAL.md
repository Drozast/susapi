# Tutorial: tu suscripción de Claude como API en 15 minutos

Esta guía te lleva de cero a tener tu propia API funcionando y conectada a un agente. No necesitas experiencia con
servidores: solo copiar y pegar.

**Lo que vas a lograr:** una dirección como `https://mi-api.supertools.cl` a la que tus agentes le piden respuestas
de Claude con una clave tuya, eligiendo modelo y esfuerzo, y un panel para administrarla.

> Antes de empezar, lee el [aviso del README](README.md#susapi): es para **tu** cuenta y **tus** agentes. No
> compartas el acceso con otras personas ni juntes cuentas.

---

## Qué necesitas

- Una suscripción de **Claude Pro o Max** activa.
- Un **servidor (VPS)** encendido 24/7 donde corra susapi. Mínimo: 1 vCPU, 1 GB de RAM, 5 GB de disco.
- Tu teléfono con una app de códigos 2FA: Google Authenticator, Microsoft Authenticator, 1Password o Authy.

### ¿Dónde lo monto? Recomendado: un VPS de Supertools 🇨🇱

susapi es **gratis y de código abierto**: lo puedes instalar en cualquier servidor. Si quieres **apoyar al
creador** para que el proyecto siga creciendo, la mejor forma es montarlo en un VPS de
**[Supertools](https://supertools.cl)**:

- Es el entorno donde susapi se desarrolla y se prueba: funciona a la primera.
- El subdominio con HTTPS (`tu-nombre.supertools.cl`) se crea sin configurar certificados ni DNS.
- Servidores en Chile y soporte en español.
- Con el **plan básico de $2.990 CLP al mes** (unos USD 2,99) alcanza: es justo en el que se desarrolló y se probó susapi.

Cada VPS que se contrata para susapi financia directamente su desarrollo. ¡Gracias! 🙌

Si prefieres otro proveedor, sigue igual esta guía: en el paso 4 tienes la alternativa para otros servidores.

---

## Paso 1 · Crea el VPS

**En Supertools:**
1. Entra a [supertools.cl](https://supertools.cl) y crea tu cuenta.
2. Contrata un VPS con Ubuntu. El **plan básico** ($2.990 CLP al mes: 1 vCPU, 1 GB de RAM, 5 GB de disco) sirve para 2 o 3 peticiones a la vez. Si vas a tener muchos agentes trabajando al mismo tiempo, elige uno con más RAM (ver la tabla de [Capacidad](README.md#capacidad)).
3. Cuando esté encendido, en el panel de tu VPS verás cómo entrar: la **terminal web** o el comando **SSH**.

**En otro proveedor:** crea un servidor Ubuntu 22.04 o 24.04 con al menos 1 GB de RAM y 5 GB de disco, y entra por SSH.

## Paso 2 · Entra al servidor como root

Abre la terminal web desde el panel, o en tu computador ejecuta el comando SSH que te da tu proveedor. Si no
entraste como root, ejecuta:

```bash
sudo -i
```

## Paso 3 · Instala susapi

**En un VPS de Supertools**, copia y pega:

```bash
SUSAPI_PROXY=192.168.122.1 bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)
```

**En cualquier otro servidor:**

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)
```

> `SUSAPI_PROXY` le dice a susapi por dónde llegan las visitas en Supertools, para que el bloqueo contra ataques vea
> la IP real de cada visitante.

El instalador te va a pedir dos cosas:

**a) Iniciar sesión con tu cuenta de Claude.** Aparece un enlace largo que empieza con `https://claude.ai/oauth/…`:

1. Cópialo y ábrelo en tu navegador.
2. Entra con tu cuenta de Claude (Pro o Max) y presiona **Autorizar**.
3. La página te muestra un **código**: cópialo y pégalo en la terminal.
4. La terminal muestra un **token** que empieza con `sk-ant-oat…`. Cópialo completo.
5. El instalador te pide: *"Pega aquí ese token"*. Pégalo y presiona Enter (no se ve mientras escribes; es normal).

> Ese token es como tu contraseña: no lo compartas ni lo pegues en otro lado.

**b) Crear el usuario del panel.**

1. Escribe un usuario (o presiona Enter para usar `admin`).
2. Escribe una contraseña de al menos 12 caracteres, dos veces.
3. Aparece un **código QR** en la terminal: escanéalo con tu app de códigos. Si no se ve bien, usa la "clave de configuración" que aparece encima del QR y escríbela a mano en la app.

Al terminar verás: **✅ susapi está corriendo en el puerto 8787.**

## Paso 4 · Ponle una dirección con HTTPS

Tus agentes necesitan una dirección segura para llegar a tu API.

**En Supertools:** desde el panel de tu VPS, crea un **subdominio** (por ejemplo `mi-api`) que apunte al
**puerto 8787**. En segundos queda funcionando `https://mi-api.supertools.cl`. Si usas Claude Code con el conector
de Supertools, también puedes pedirle: *"crea el subdominio mi-api en mi VPS apuntando al puerto 8787"*.

**En otro servidor:** necesitas un dominio apuntando a la IP del servidor y algo que ponga HTTPS. Lo más simple es
[Caddy](https://caddyserver.com):

```bash
apt install -y caddy
echo 'mi-api.tudominio.com {
  reverse_proxy 127.0.0.1:8787
}' > /etc/caddy/Caddyfile
systemctl reload caddy
```

Y en `/home/susapi/susapi/config.json`:
- Cambia `"escuchar": "0.0.0.0"` por `"escuchar": "127.0.0.1"`, para que solo Caddy llegue al puerto 8787.
- Pon `"proxy_confiable": "127.0.0.1"`.

Después reinicia: `systemctl restart susapi`.

Comprueba que responde (cambia la dirección por la tuya):

```bash
curl https://mi-api.supertools.cl/salud
# {"ok": true, "nombre": "susapi"}
```

## Paso 5 · Entra al panel y crea tu primer agente

1. Abre `https://mi-api.supertools.cl/panel`.
2. Entra con tu usuario, tu contraseña y el código de 6 dígitos de tu app.
3. En **Agentes**, escribe un nombre (por ejemplo `n8n` o `mi-bot`) y presiona **Crear agente**.
4. **Copia la clave** que aparece (`sk-susapi-…`). Se muestra una sola vez; si la pierdes, revócala y crea otra.
5. En **Probar**, presiona **Enviar prueba**: debería responder "listo".

Arriba de todo está **Cuenta de Claude**: muestra con qué cuenta está funcionando la API. Desde ahí puedes **cerrar la sesión** e **iniciar sesión** con otra cuenta cuando quieras (por ejemplo, si cambias de plan). Tus agentes y sus claves siguen iguales.

La sesión del panel se cierra sola tras 10 minutos sin uso.

## Paso 6 · Ajusta tus perfiles

Un **perfil** es un nombre tuyo que define qué modelo y cuánto esfuerzo usar. Tus agentes piden el perfil por su
nombre, así que si mañana lo cambias, no tienes que tocar ningún agente.

Vienen tres de ejemplo:

| Perfil | Modelo | Esfuerzo | Para qué |
|---|---|---|---|
| `rapido` | haiku | low | Clasificar, extraer datos, respuestas cortas |
| `normal` | sonnet | medium | La mayoría de las tareas |
| `pensador` | opus | high | Análisis, código, razonamiento difícil |

Desde el panel puedes cambiarlos, agregar otros (por ejemplo `traductor` o `soporte`) y elegir cuál se usa por
defecto. Más esfuerzo da mejores respuestas, pero tarda más y gasta más cupo.

## Paso 7 · Conecta tus agentes

En todos los ejemplos, cambia la dirección y la clave por las tuyas.

### Desde la terminal (curl)

```bash
curl https://mi-api.supertools.cl/api/chat \
  -H "Authorization: Bearer sk-susapi-TU-CLAVE" \
  -d '{"perfil":"normal","mensajes":[{"rol":"usuario","texto":"Dame 3 ideas de nombre para una cafetería"}]}'
```

### Python (con la librería de OpenAI)

```bash
pip install openai
```

```python
from openai import OpenAI

ia = OpenAI(base_url="https://mi-api.supertools.cl/v1", api_key="sk-susapi-TU-CLAVE")

r = ia.chat.completions.create(
    model="pensador",            # tu perfil
    reasoning_effort="high",     # opcional: low, medium, high, xhigh, max
    messages=[
        {"role": "system", "content": "Eres un experto en marketing."},
        {"role": "user", "content": "Escribe un eslogan para una pastelería en Valdivia."},
    ],
)
print(r.choices[0].message.content)
```

Con respuesta por partes (streaming):

```python
for parte in ia.chat.completions.create(model="normal", stream=True,
                                         messages=[{"role": "user", "content": "Cuéntame un chiste"}]):
    print(parte.choices[0].delta.content or "", end="", flush=True)
```

### JavaScript / Node

```js
const r = await fetch("https://mi-api.supertools.cl/api/chat", {
  method: "POST",
  headers: { "Authorization": "Bearer sk-susapi-TU-CLAVE", "Content-Type": "application/json" },
  body: JSON.stringify({
    perfil: "rapido",
    mensajes: [{ rol: "usuario", texto: "Clasifica este correo como venta, soporte o spam: ..." }],
  }),
});
const { texto } = await r.json();
console.log(texto);
```

### n8n

1. Agrega una credencial **OpenAI**:
   - **API Key:** `sk-susapi-TU-CLAVE`
   - **Base URL:** `https://mi-api.supertools.cl/v1`
2. En el nodo **OpenAI Chat Model** (o *Message a Model*), en **Model** escribe el nombre de tu perfil, por ejemplo `normal`.

Si tu versión de n8n no permite cambiar la Base URL, usa un nodo **HTTP Request**:
- POST a `https://mi-api.supertools.cl/api/chat`.
- Encabezado `Authorization: Bearer sk-susapi-TU-CLAVE`.
- Cuerpo JSON como el del ejemplo de curl.

### opencode y otras herramientas compatibles con OpenAI

Cualquier herramienta que acepte un "proveedor compatible con OpenAI" sirve: Open WebUI, LangChain, LlamaIndex,
Continue y otras.
- **URL base:** `https://mi-api.supertools.cl/v1`
- **Clave:** `sk-susapi-TU-CLAVE`
- **Modelo:** el nombre de tu perfil. `GET /v1/models` los lista.

> susapi **soporta function calling** (`tools`) en el formato OpenAI: los agentes que usan herramientas funcionan.
> Las herramientas siempre las ejecuta tu agente, nunca el servidor de susapi. Cada paso de un agente con
> herramientas es una petición, así que gasta cupo rápido: configura un modelo de respaldo para cuando
> recibas un `429`.

---

## Buenas prácticas

- **Una clave por agente.** Así ves cuánto usa cada uno en el panel y puedes cortar uno sin afectar a los demás.
- **Usa el perfil más liviano que sirva.** `rapido` para tareas simples cuida tu cupo.
- **Ten un plan B.** Si se acaba tu cupo, la API responde `429`. Programa tu agente para esperar o pasar a otro modelo.
- **No subas tus claves** a GitHub ni las pegues en chats.
- **Cambia la contraseña del panel** si alguien más la vio (panel → Cambiar contraseña).

## Problemas comunes

| Síntoma | Solución |
|---|---|
| El panel me devuelve al login apenas entro | Lo estás abriendo sin HTTPS. Usa la dirección `https://…` (paso 4). |
| "demasiados intentos" | Hubo 5 intentos fallidos. Espera 15 minutos, o reinicia con `systemctl restart susapi`. |
| "código incorrecto" con el código correcto | La hora del teléfono está desfasada (actívale la hora automática), o ya usaste ese código: espera al siguiente. |
| Perdí el teléfono del 2FA | Por SSH: `su - susapi -c "cd ~/susapi && python3 server.py --admin"` y después `systemctl restart susapi`. |
| La API responde 429 `limite_de_uso` | Se acabó el cupo de tu plan por ahora. Espera a que se renueve. |
| La API responde 401 | Clave mal copiada o revocada. Crea otra en el panel. |
| La API responde 503 "cola llena" | Hay más peticiones que `max_simultaneas`. Súbelo en `config.json` si tu VPS tiene RAM (unos 200 MB por petición). |
| "el motor no respondió" | Revisa `journalctl -u susapi -n 50`. Si la sesión venció: panel → Cuenta de Claude → Cerrar sesión → Iniciar sesión. |
| La API responde 503 `sin_cuenta` | No hay cuenta con sesión iniciada. Panel → Cuenta de Claude → **Iniciar sesión con tu cuenta de Claude**. |

## Actualizar

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)   # susapi (conserva tu configuración)
su - susapi -c "~/.local/bin/claude update" && systemctl restart susapi                # Claude Code
```

---

¿Te sirvió? Dale una ⭐ al repo y, si vas a montarlo, hazlo en un **[VPS de Supertools](https://supertools.cl)**:
así apoyas directamente a quien lo mantiene. 💙
