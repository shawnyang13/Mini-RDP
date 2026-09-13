#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VERSION_FILE="$SCRIPT_DIR/frp-version.txt"
VERSION=""
TOKEN=""
BIND_PORT=7000
ALLOW_PORTS=""
DASHBOARD_ADDR="127.0.0.1"
DASHBOARD_PORT=5000
DASHBOARD_USER="admin"
DASHBOARD_PASSWORD=""
UPDATE_ONLY=false

usage() {
  cat <<'EOF'
Install or update frps from the official fatedier/frp GitHub release.

Initial installation:
  sudo bash install-frps-linux.sh --token TOKEN [options]

Binary-only update that preserves /etc/frp/frps.toml:
  sudo bash install-frps-linux.sh --update-only [--version VERSION]

Options:
  --token VALUE                 Required for initial installation
  --version VERSION             Defaults to frp-version.txt
  --bind-port PORT              Default: 7000
  --allow-ports START-END       Required on first install; must match cloud rules
  --dashboard-password VALUE    Optional password for the loopback dashboard
  --dashboard-addr ADDRESS      Default: 127.0.0.1
  --dashboard-port PORT         Default: 5000
  --dashboard-user USER         Default: admin
  --update-only                 Replace frps without changing its config
  -h, --help                    Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --token) TOKEN="${2:?Missing value for --token}"; shift 2 ;;
    --version) VERSION="${2:?Missing value for --version}"; shift 2 ;;
    --bind-port) BIND_PORT="${2:?Missing value for --bind-port}"; shift 2 ;;
    --allow-ports) ALLOW_PORTS="${2:?Missing value for --allow-ports}"; shift 2 ;;
    --dashboard-password) DASHBOARD_PASSWORD="${2:?Missing value for --dashboard-password}"; shift 2 ;;
    --dashboard-addr) DASHBOARD_ADDR="${2:?Missing value for --dashboard-addr}"; shift 2 ;;
    --dashboard-port) DASHBOARD_PORT="${2:?Missing value for --dashboard-port}"; shift 2 ;;
    --dashboard-user) DASHBOARD_USER="${2:?Missing value for --dashboard-user}"; shift 2 ;;
    --update-only) UPDATE_ONLY=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "Run this script as root, for example: sudo bash install-frps-linux.sh ..." >&2
  exit 1
fi

if [[ -z "$VERSION" ]]; then
  if [[ ! -f "$VERSION_FILE" ]]; then
    echo "Missing $VERSION_FILE; pass --version explicitly." >&2
    exit 1
  fi
  VERSION="$(tr -d '[:space:]' < "$VERSION_FILE")"
fi
VERSION="${VERSION#v}"
if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Invalid FRP version: $VERSION" >&2
  exit 1
fi

case "$(uname -m)" in
  x86_64|amd64) ARCH="amd64" ;;
  aarch64|arm64) ARCH="arm64" ;;
  armv7l|armv7*) ARCH="arm_hf" ;;
  riscv64) ARCH="riscv64" ;;
  loongarch64) ARCH="loong64" ;;
  *) echo "Unsupported Linux architecture: $(uname -m)" >&2; exit 1 ;;
esac

for command_name in curl tar sha256sum systemctl; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    echo "Required command not found: $command_name" >&2
    exit 1
  fi
done

if [[ "$UPDATE_ONLY" == true ]]; then
  if [[ ! -f /etc/frp/frps.toml || ! -f /etc/systemd/system/frps.service ]]; then
    echo "Existing frps config or systemd service was not found; run an initial installation." >&2
    exit 1
  fi
elif [[ -z "$TOKEN" ]]; then
  if [[ -t 0 ]]; then
    read -r -s -p "FRP token: " TOKEN
    echo
  else
    echo "Provide --token for a non-interactive initial installation." >&2
    exit 1
  fi
  if [[ -z "$TOKEN" ]]; then
    echo "The FRP token must not be empty." >&2
    exit 1
  fi
fi

if [[ "$UPDATE_ONLY" == false && -z "$ALLOW_PORTS" ]]; then
  echo "--allow-ports is required for initial installation, for example 63380-63390." >&2
  exit 1
fi
if [[ -n "$ALLOW_PORTS" ]]; then
  if [[ ! "$ALLOW_PORTS" =~ ^([0-9]+)-([0-9]+)$ ]]; then
    echo "--allow-ports must look like 63380-63390." >&2
    exit 1
  fi
  ALLOW_START="${BASH_REMATCH[1]}"
  ALLOW_END="${BASH_REMATCH[2]}"
  if (( ALLOW_START > ALLOW_END )); then
    echo "The allowed port range start must not exceed its end." >&2
    exit 1
  fi
fi
ports_to_validate=("$BIND_PORT" "$DASHBOARD_PORT")
if [[ -n "$ALLOW_PORTS" ]]; then
  ports_to_validate+=("$ALLOW_START" "$ALLOW_END")
fi
for port in "${ports_to_validate[@]}"; do
  if (( port < 1 || port > 65535 )); then
    echo "Port is outside the valid range 1-65535: $port" >&2
    exit 1
  fi
done

toml_escape() {
  local value="$1"
  if [[ "$value" == *$'\n'* || "$value" == *$'\r'* ]]; then
    echo "Configuration values must not contain newlines." >&2
    exit 1
  fi
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  printf '%s' "$value"
}

TEMP_DIR="$(mktemp -d)"
trap 'rm -rf -- "$TEMP_DIR"' EXIT
ASSET="frp_${VERSION}_linux_${ARCH}.tar.gz"
BASE_URL="https://github.com/fatedier/frp/releases/download/v${VERSION}"

echo "Downloading official FRP v$VERSION for linux/$ARCH..."
curl --fail --location --silent --show-error "$BASE_URL/$ASSET" -o "$TEMP_DIR/$ASSET"
curl --fail --location --silent --show-error "$BASE_URL/frp_sha256_checksums.txt" -o "$TEMP_DIR/checksums.txt"
EXPECTED_HASH="$(awk -v asset="$ASSET" '$2 == asset || $2 == "*" asset { print $1; exit }' "$TEMP_DIR/checksums.txt")"
if [[ -z "$EXPECTED_HASH" ]]; then
  echo "Checksum for $ASSET was not found in the official checksum file." >&2
  exit 1
fi
ACTUAL_HASH="$(sha256sum "$TEMP_DIR/$ASSET" | awk '{print $1}')"
if [[ "$ACTUAL_HASH" != "$EXPECTED_HASH" ]]; then
  echo "SHA-256 verification failed for $ASSET." >&2
  exit 1
fi

tar -xzf "$TEMP_DIR/$ASSET" -C "$TEMP_DIR"
NEW_BINARY="$TEMP_DIR/frp_${VERSION}_linux_${ARCH}/frps"
chmod 0755 "$NEW_BINARY"

if [[ "$UPDATE_ONLY" == false ]]; then
  ESCAPED_TOKEN="$(toml_escape "$TOKEN")"
  ESCAPED_DASHBOARD_ADDR="$(toml_escape "$DASHBOARD_ADDR")"
  ESCAPED_DASHBOARD_USER="$(toml_escape "$DASHBOARD_USER")"
  ESCAPED_DASHBOARD_PASSWORD="$(toml_escape "$DASHBOARD_PASSWORD")"
  cat > "$TEMP_DIR/frps.toml" <<EOF
bindPort = $BIND_PORT

auth.method = "token"
auth.token = "$ESCAPED_TOKEN"

allowPorts = [
  { start = $ALLOW_START, end = $ALLOW_END }
]

log.to = "console"
log.level = "info"

webServer.addr = "$ESCAPED_DASHBOARD_ADDR"
webServer.port = $DASHBOARD_PORT
EOF
  if [[ -n "$DASHBOARD_PASSWORD" ]]; then
    cat >> "$TEMP_DIR/frps.toml" <<EOF

webServer.user = "$ESCAPED_DASHBOARD_USER"
webServer.password = "$ESCAPED_DASHBOARD_PASSWORD"
EOF
  fi
  CONFIG_TO_VERIFY="$TEMP_DIR/frps.toml"
else
  CONFIG_TO_VERIFY="/etc/frp/frps.toml"
fi

"$NEW_BINARY" verify -c "$CONFIG_TO_VERIFY"

if ! getent group frp >/dev/null 2>&1; then
  groupadd --system frp
fi
if ! id -u frp >/dev/null 2>&1; then
  NOLOGIN_SHELL="$(command -v nologin || true)"
  if [[ -z "$NOLOGIN_SHELL" ]]; then
    NOLOGIN_SHELL="/bin/false"
  fi
  useradd --system --gid frp --home-dir /nonexistent --shell "$NOLOGIN_SHELL" frp
fi

systemctl stop frps.service 2>/dev/null || true
if [[ -f /usr/local/bin/frps ]]; then
  cp -a /usr/local/bin/frps "$TEMP_DIR/frps.previous"
fi
install -m 0755 "$NEW_BINARY" /usr/local/bin/frps

if [[ "$UPDATE_ONLY" == false ]]; then
  install -d -m 0750 -o root -g frp /etc/frp
  if [[ -f /etc/frp/frps.toml ]]; then
    cp -a /etc/frp/frps.toml "$TEMP_DIR/frps.toml.previous"
    cp -a /etc/frp/frps.toml "/etc/frp/frps.toml.bak-$(date +%Y%m%d-%H%M%S)"
  fi
  install -m 0640 -o root -g frp "$TEMP_DIR/frps.toml" /etc/frp/frps.toml

  printf '%s-%s\n' "$ALLOW_START" "$ALLOW_END" > "$TEMP_DIR/allowed-ports"
  install -m 0644 -o root -g root "$TEMP_DIR/allowed-ports" /etc/frp/allowed-ports

  cat > "$TEMP_DIR/frps.service" <<'EOF'
[Unit]
Description=FRP reverse proxy server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=frp
Group=frp
ExecStart=/usr/local/bin/frps -c /etc/frp/frps.toml
Restart=on-failure
RestartSec=5s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict

[Install]
WantedBy=multi-user.target
EOF
  install -m 0644 "$TEMP_DIR/frps.service" /etc/systemd/system/frps.service
elif [[ -n "$ALLOW_PORTS" ]]; then
  printf '%s-%s\n' "$ALLOW_START" "$ALLOW_END" > "$TEMP_DIR/allowed-ports"
  install -m 0644 -o root -g root "$TEMP_DIR/allowed-ports" /etc/frp/allowed-ports
fi

systemctl daemon-reload
systemctl enable frps.service >/dev/null
if ! systemctl restart frps.service || ! systemctl is-active --quiet frps.service; then
  if [[ -f "$TEMP_DIR/frps.previous" ]]; then
    echo "The new frps failed to start; restoring the previous binary." >&2
    install -m 0755 "$TEMP_DIR/frps.previous" /usr/local/bin/frps
    if [[ -f "$TEMP_DIR/frps.toml.previous" ]]; then
      install -m 0640 -o root -g frp "$TEMP_DIR/frps.toml.previous" /etc/frp/frps.toml
    fi
    systemctl restart frps.service || true
  fi
  exit 1
fi
systemctl --no-pager --full status frps.service
if [[ "$UPDATE_ONLY" == true ]]; then
  echo "frps was updated to v$VERSION; /etc/frp/frps.toml was preserved."
else
  echo "frps v$VERSION is installed. Control port: $BIND_PORT; RDP port range: $ALLOW_START-$ALLOW_END."
fi
