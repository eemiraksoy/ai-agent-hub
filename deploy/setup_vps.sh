#!/usr/bin/env bash
# ==============================================================================
# Relay v1.7.0 — 7/24 Bulut Sunucu (Linux VPS) Tek Komut Kurulum Betiği
# Ubuntu 22.04 / 24.04 veya Debian 12 için (Oracle Cloud Always Free / Hetzner)
# ==============================================================================
set -euo pipefail

DOMAIN="${1:-}"
APP_DIR="${RELAY_DIR:-$HOME/relay-cloud}"
REPO_URL="${RELAY_REPO:-https://github.com/eemiraksoy/ai-agent-hub.git}"

echo "============================================================"
echo "  Relay 7/24 Bulut Merkezi Kurulumu"
echo "============================================================"

# 1. Sistem paketleri + Python + Node.js 22 + Caddy (otomatik HTTPS)
sudo apt-get update -y
sudo apt-get install -y git curl python3 python3-venv python3-pip ca-certificates gnupg

if ! command -v node >/dev/null 2>&1 || [ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 20 ]; then
  echo "[1/5] Node.js 22 kuruluyor..."
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi

# 2. Yerel CLI abonelikleri (Codex, Claude Code, Gemini CLI)
echo "[2/5] Codex, Claude Code ve Gemini CLI kuruluyor..."
sudo npm install -g @openai/codex @anthropic-ai/claude-code @google/gemini-cli || true

# 3. Relay deposunu çek ve Python ortamını hazırla
echo "[3/5] Relay indiriliyor -> $APP_DIR"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" pull --ff-only
else
  git clone "$REPO_URL" "$APP_DIR"
fi

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --upgrade pip
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

mkdir -p "$APP_DIR/data"
ENV_FILE="$APP_DIR/data/cloud.env"
if [ ! -f "$ENV_FILE" ]; then
  BRIDGE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  cat > "$ENV_FILE" <<EOF
RELAY_ROLE=cloud
AI_HUB_HOST=127.0.0.1
AI_HUB_PORT=3090
RELAY_BRIDGE_TOKEN=$BRIDGE_TOKEN
EOF
  chmod 600 "$ENV_FILE"
fi
source "$ENV_FILE"

# 4. Systemd 7/24 servisi
echo "[4/5] Systemd servisi kuruluyor (relay-cloud)..."
sudo tee /etc/systemd/system/relay-cloud.service >/dev/null <<EOF
[Unit]
Description=Relay 24/7 Cloud Multi-AI Hub
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/run.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now relay-cloud

# 5. Otomatik Ücretsiz HTTPS (Caddy) — domain verildiyse
if [ -n "$DOMAIN" ]; then
  echo "[5/5] Caddy ile otomatik Let's Encrypt HTTPS kuruluyor ($DOMAIN)..."
  sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -y
  sudo apt-get install -y caddy
  sudo tee /etc/caddy/Caddyfile >/dev/null <<EOF
$DOMAIN {
    reverse_proxy 127.0.0.1:3090
}
EOF
  sudo systemctl enable --now caddy
  sudo systemctl reload caddy
fi

echo ""
echo "============================================================"
echo "  KURULUM TAMAMLANDI!"
echo "============================================================"
echo "1) Abonelik girişlerini 1 kez yap (ekstra API ücreti yok):"
echo "   - ChatGPT (Codex):  codex login --device-auth"
echo "   - Claude Code:      claude login"
echo "   - Gemini CLI:       gemini"
echo ""
echo "2) Windows PC Agent Köprüsü komutu (PC açıkken Agent modu için):"
echo "   python pc_worker.py --url https://${DOMAIN:-SENIN_DOMAININ} --token $RELAY_BRIDGE_TOKEN --save"
echo ""
echo "3) Telefondan / iPad'den https://${DOMAIN:-SENIN_DOMAININ} adresini aç,"
echo "   PIN belirle ve 'Ana Ekrana Ekle' diyerek tam ekran uygulama yap!"
echo "============================================================"
