#!/usr/bin/env bash
# Instalador de susapi para Ubuntu/Debian. Ejecutar como root:
#   bash <(curl -fsSL https://raw.githubusercontent.com/Drozast/susapi/main/instalar.sh)
# Volver a ejecutarlo actualiza el código y conserva config.json, admin.json y el login.
# Variables opcionales: SUSAPI_PROXY=<ip del proxy/túnel>  SUSAPI_RAMA=main
set -euo pipefail

REPO="https://github.com/Drozast/susapi"
RAMA="${SUSAPI_RAMA:-main}"
U=susapi
H="/home/$U"
D="$H/susapi"
TTY=/dev/tty

[ "$(id -u)" = 0 ] || { echo "Ejecuta como root (sudo -i)."; exit 1; }
command -v apt-get >/dev/null || { echo "Este instalador es para Ubuntu/Debian."; exit 1; }

echo "==> Paquetes"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 curl ca-certificates qrencode >/dev/null

echo "==> Usuario $U"
id "$U" >/dev/null 2>&1 || useradd -m -s /bin/bash "$U"
loginctl enable-linger "$U" 2>/dev/null || true

if ! swapon --show | grep -q . && [ "$(awk '/MemTotal/{print $2}' /proc/meminfo)" -lt 1600000 ]; then
  echo "==> Swap de 1 GB (poca RAM)"
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

echo "==> Código ($RAMA)"
TMP=$(mktemp -d)
curl -fsSL "$REPO/archive/refs/heads/$RAMA.tar.gz" | tar xz -C "$TMP" --strip-components=1
mkdir -p "$D"
cp -r "$TMP"/server.py "$TMP"/panel.py "$TMP"/compat.py "$TMP"/mcp_stub.py "$TMP"/panel "$TMP"/config.example.json "$D"/
rm -rf "$TMP"
if [ ! -f "$D/config.json" ]; then
  cp "$D/config.example.json" "$D/config.json"
  if [ -n "${SUSAPI_PROXY:-}" ]; then
    python3 - "$D/config.json" "$SUSAPI_PROXY" <<'EOF'
import json, sys
c = json.load(open(sys.argv[1])); c["proxy_confiable"] = sys.argv[2]
json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False, indent=2)
EOF
  fi
fi
chown -R "$U:" "$D"
chmod 600 "$D/config.json"

echo "==> Claude Code (instalador oficial)"
if [ ! -x "$H/.local/bin/claude" ]; then
  su - "$U" -c "curl -fsSL https://claude.ai/install.sh | bash" >/dev/null
fi
su - "$U" -c "~/.local/bin/claude --version"

if [ ! -s "$H/.susapi.env" ]; then
  echo
  echo "==> Inicia sesión con TU cuenta de Claude (Pro o Max)."
  echo "    Se abrirá un enlace: ábrelo, autoriza y pega el código. Al final verás un token que empieza con sk-ant-oat."
  su - "$U" -c "~/.local/bin/claude setup-token" < "$TTY"
  echo
  read -rsp "Pega aquí ese token (no se verá) y presiona Enter: " TOKEN < "$TTY"; echo
  [ -n "$TOKEN" ] || { echo "Sin token. Vuelve a ejecutar el instalador."; exit 1; }
  ( umask 077; echo "CLAUDE_CODE_OAUTH_TOKEN=$TOKEN" > "$H/.susapi.env" )
  chown "$U:" "$H/.susapi.env"
fi

if [ ! -f "$D/admin.json" ]; then
  echo
  echo "==> Crea el usuario del panel (contraseña + código 2FA)"
  su - "$U" -c "cd ~/susapi && python3 server.py --admin" < "$TTY"
fi

echo "==> Servicio"
cat > /etc/systemd/system/susapi.service <<EOF
[Unit]
Description=susapi - tu suscripción como API para tus agentes
After=network-online.target
Wants=network-online.target

[Service]
User=$U
WorkingDirectory=$D
EnvironmentFile=$H/.susapi.env
ExecStart=/usr/bin/python3 $D/server.py
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$H /tmp
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable susapi >/dev/null 2>&1
systemctl restart susapi
sleep 2
su - "$U" -c "cd ~/susapi && python3 server.py --selftest" >/dev/null
systemctl is-active --quiet susapi && curl -fsS http://127.0.0.1:8787/salud >/dev/null

PUERTO=$(python3 -c "import json;print(json.load(open('$D/config.json')).get('puerto', 8787))")
cat <<EOF

✅ susapi está corriendo en el puerto $PUERTO.

Siguiente paso: ponle HTTPS (el panel solo funciona por HTTPS).
  - En un VPS de Supertools: crea un subdominio apuntando al puerto $PUERTO.
  - En otro servidor: Caddy, Nginx con certificado o un túnel de Cloudflare.
Después entra a https://TU-DOMINIO/panel, crea un agente y usa su clave.

Comandos útiles:
  systemctl status susapi          estado
  journalctl -u susapi -f          registros
  su - $U -c "cd ~/susapi && python3 server.py --admin"   rehacer usuario del panel / 2FA
EOF
