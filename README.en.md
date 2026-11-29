# susapi

**Your Claude subscription as your own API for your agents.**

susapi runs on your server, uses the official Claude Code with *your* Claude Pro or Max login, and exposes an API
with **your name, your routes and your profiles**. Your agents, scripts, n8n or opencode talk to your API, with no
pay-per-token API key.

[Español](README.md)

> **Important notice.** susapi is an independent tool: it is not affiliated with, endorsed or sponsored by
> Anthropic. "Claude" and "Claude Code" are trademarks of their owners. It is meant for **personal use: your
> account, your server, your agents**. Do not use it to share your account with other people, resell it, or pool
> several accounts to add up limits: that breaks the provider's terms and can get your account suspended. Check the
> current terms of your plan before using it. If the provider changes its rules, the tool may stop working. Use it at
> your own risk.

## Features

- **Your own API:** `POST /api/chat` with profiles you define (`rapido`, `normal`, `pensador`…).
- **OpenAI compatible:** `POST /v1/chat/completions`; plug existing tools in by changing the base URL.
- **Model and effort per request:** each profile sets a model and an effort (`low`, `medium`, `high`, `xhigh`, `max`), and both can be overridden per call.
- **Function calling:** `tools`, `tool_choice` and parallel calls, also in streaming. Tool-using agents work.
- **Images** (base64 or https URL), JSON **`response_format`**, real **`usage`** with cache, and **standard errors** (429, 503, 400) so agents can fall back.
- **Streaming** in both formats.
- **One key per agent**, with per-agent usage (requests and tokens) and instant revocation.
- **Web panel** with password + mandatory 2FA.
- **Queue:** caps parallel requests so your quota is not burned at once.
- **Zero dependencies:** Python 3 standard library only.

## Requirements

- A Claude Pro or Max subscription.
- An Ubuntu or Debian server with at least **1 vCPU, 1 GB RAM and 5 GB disk**. Each in-flight request uses about 230 MB.
- HTTPS in front of the susapi port (the panel requires HTTPS).

Recommended: a [Supertools](https://supertools.cl) VPS (Chile), where the HTTPS subdomain is one click. susapi is
free on any server; if you want to support the project, host it there.

> **Tested in production on Supertools' basic VPS plan: CLP 2,990 per month (about USD 2.99).** 1 vCPU, 1 GB RAM,
> 5 GB disk: enough for susapi with 2–3 concurrent requests, the panel and function calling. All measurements in
> this README come from that plan.

## Install

As root:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)
```

The installer:
1. Creates the `susapi` system user and adds swap if RAM is low.
2. Installs Claude Code with the official installer.
3. Asks you to log in with your account (`claude setup-token`).
4. Asks you to create the panel admin and shows a 2FA QR code.
5. Starts the `susapi` systemd service on port 8787.

Then put HTTPS in front of port 8787:
- **Supertools:** create a subdomain pointing to port 8787 and install with `SUSAPI_PROXY=192.168.122.1`.
- **Elsewhere:** Caddy (`reverse_proxy 127.0.0.1:8787`), Nginx with a certificate, or a Cloudflare tunnel. If you use a proxy, set its IP in `proxy_confiable`.

Open `https://YOUR-DOMAIN/panel`, create an agent and copy its key: it is shown only once.

## Usage

### Native format: `POST /api/chat`

```bash
curl https://YOUR-DOMAIN/api/chat \
  -H "Authorization: Bearer sk-susapi-..." \
  -d '{"perfil":"pensador","sistema":"You are a helpful assistant.",
       "mensajes":[{"rol":"usuario","texto":"Explain VAT in one paragraph"}]}'
```

Response: `{"texto": "…", "perfil": "pensador", "modelo": "opus", "esfuerzo": "high", "tokens": {"entrada": 431, "salida": 120}, "ms": 6120}`

| Field | Meaning |
|---|---|
| `perfil` | Profile name. Defaults to the default profile. |
| `modelo` | Optional: override the model (`haiku`, `sonnet`, `opus` or a full model ID). |
| `esfuerzo` | Optional: `low`, `medium`, `high`, `xhigh` or `max`. |
| `sistema` | Optional: system instructions. |
| `mensajes` | History: `[{"rol": "usuario" \| "asistente", "texto": "…"}]`; the last message must be from the user. English roles (`user`, `assistant`) also work. |
| `stream` | `true` for SSE: `data: {"texto": "…"}` and finally `data: {"fin": true, …}`. |

Other routes: `GET /api/perfiles`, `GET /api/uso`, `GET /salud`.

### OpenAI format: `POST /v1/chat/completions`

`model` is **your profile name**, and the effort goes in `reasoning_effort`.

```python
from openai import OpenAI

client = OpenAI(base_url="https://YOUR-DOMAIN/v1", api_key="sk-susapi-...")
r = client.chat.completions.create(
    model="pensador", reasoning_effort="high",
    messages=[{"role": "user", "content": "Summarize this: …"}],
)
print(r.choices[0].message.content)
```

## Configuration

See the table in the [Spanish README](README.md#configuración). It covers `config.json` keys such as profiles,
default profile, concurrency, timeouts, `panel` and `proxy_confiable`. Restart with `systemctl restart susapi` after
manual edits.

## Security

- Runs as an unprivileged user under a hardened systemd unit.
- Claude Code runs **with no tools, no MCP and in an empty directory**: a malicious prompt cannot run commands or read files on the server.
- Agent keys are stored as sha256 fingerprints and shown once.
- **Panel:**
  - scrypt password and mandatory TOTP, with code-reuse protection.
  - Brute-force lockout: 5 failures per IP or 30 in total lock logins for 15 minutes.
  - `__Host-` HttpOnly, Secure and SameSite=Strict session cookie; sessions close after 10 minutes idle and 8 hours at most.
  - CSRF protection and a strict CSP.
  - Audit log in `panel.jsonl`.
- Logs never store message content.

Lost your 2FA device? Over SSH: `su - susapi -c "cd ~/susapi && python3 server.py --admin"`, then `systemctl restart susapi`.

## Limitations

- **Shares your quota** with your normal Claude usage. When it runs out the API returns `429` with `Retry-After`.
- Tool-call history is passed to the model as a structured transcript (an approximation of native history).
- Tool-using agents consume a lot of quota: every step is a request.
- About 3 seconds of startup latency per request; ~230 MB RAM per in-flight request (plan ~300 MB + 250 MB per concurrent request).

## Support the project

susapi is free and will stay free. If it helps you, host it on a **[Supertools VPS](https://supertools.cl)**: it
directly funds development. A ⭐ also helps. There is a step-by-step tutorial (in Spanish) in [TUTORIAL.md](TUTORIAL.md).

## License

MIT. Made in Chile by [Supertools](https://supertools.cl).
