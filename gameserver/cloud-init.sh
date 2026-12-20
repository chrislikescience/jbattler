#!/bin/bash
# JBattler game server: first-boot setup for an Ubuntu 24.04 (arm64 or x86)
# VM, e.g. Oracle Cloud Always Free (VM.Standard.A1.Flex).
# Paste this as the instance's cloud-init script, after replacing
# __ADMIN_KEY__ with a long random secret (the key for the upload page).
#
# Result:
#   https://<ip-with-dashes>.sslip.io/                  game stream (WebSocket)
#   https://<ip-with-dashes>.sslip.io/admin?key=KEY     upload your game files
set -eux
ADMIN_KEY="__ADMIN_KEY__"
PASSWORD="jojo"
export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y build-essential git ffmpeg python3-venv perl curl iptables-persistent || apt-get install -y build-essential git ffmpeg python3-venv perl curl
apt-get install -y caddy || true
if ! command -v caddy >/dev/null; then
  arch=$(dpkg --print-architecture)
  curl -fsSL "https://caddyserver.com/api/download?os=linux&arch=${arch}" -o /usr/bin/caddy
  chmod +x /usr/bin/caddy
fi

# Oracle's Ubuntu images block everything but SSH in iptables: open web ports.
iptables -I INPUT 1 -p tcp --dport 80 -j ACCEPT
iptables -I INPUT 1 -p tcp --dport 443 -j ACCEPT
netfilter-persistent save || iptables-save > /etc/iptables/rules.v4 || true

id jbattler >/dev/null 2>&1 || useradd -r -m -d /opt/jbattler -s /usr/sbin/nologin jbattler
cd /opt/jbattler
[ -d repo ] || git clone --depth 1 https://github.com/chrislikescience/jbattler repo
[ -d fbneo ] || git clone --depth 1 https://github.com/libretro/FBNeo fbneo

# Emulator: FBNeo built with only the CPS3 arcade system.
cp repo/gameserver/Makefile.cps3 fbneo/src/burner/libretro/
cd fbneo/src/burner/libretro
perl ../../dep/scripts/gamelist.pl -o ../../dep/generated/driverlist.h -l ../../../gamelist.txt ../../burn/drv/cps3/d_cps3.cpp
make -j"$(nproc)" SUBSET=cps3
cp fbneo_cps3_libretro.so /opt/jbattler/
cd /opt/jbattler

python3 -m venv venv
venv/bin/pip install --quiet "websockets>=13"
mkdir -p roms
chown -R jbattler:jbattler /opt/jbattler

IP=$(curl -fsS https://api.ipify.org || curl -fsS https://ifconfig.me)
HOST="${IP//./-}.sslip.io"
echo "$HOST" > /opt/jbattler/hostname.txt

cat > /etc/systemd/system/jbattler-game.service <<EOF
[Unit]
Description=JBattler game server
After=network-online.target
[Service]
User=jbattler
WorkingDirectory=/opt/jbattler
Environment=CORE=/opt/jbattler/fbneo_cps3_libretro.so
Environment=ROM_DIR=/opt/jbattler/roms
Environment=PASSWORD=${PASSWORD}
Environment=PORT=8765
ExecStart=/opt/jbattler/venv/bin/python /opt/jbattler/repo/gameserver/game_server.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/jbattler-upload.service <<EOF
[Unit]
Description=JBattler upload page
After=network-online.target
[Service]
User=jbattler
WorkingDirectory=/opt/jbattler
Environment=ADMIN_KEY=${ADMIN_KEY}
Environment=ROM_DIR=/opt/jbattler/roms
Environment=UPLOAD_PORT=8766
ExecStart=/usr/bin/python3 /opt/jbattler/repo/gameserver/upload_server.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF

# Restart the game when new game files are installed.
cat > /etc/systemd/system/jbattler-reload.path <<EOF
[Path]
PathChanged=/opt/jbattler/roms/current.json
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/jbattler-reload.service <<EOF
[Service]
Type=oneshot
ExecStart=/bin/systemctl restart jbattler-game.service
EOF

cat > /etc/caddy/Caddyfile <<EOF
${HOST} {
	handle /admin* {
		reverse_proxy 127.0.0.1:8766
	}
	handle {
		reverse_proxy 127.0.0.1:8765
	}
}
EOF
mkdir -p /etc/caddy
if ! systemctl list-unit-files | grep -q '^caddy.service'; then
  cat > /etc/systemd/system/caddy.service <<EOF
[Unit]
Description=Caddy
After=network-online.target
[Service]
ExecStart=/usr/bin/caddy run --config /etc/caddy/Caddyfile
Restart=always
[Install]
WantedBy=multi-user.target
EOF
fi

systemctl daemon-reload
systemctl enable --now jbattler-game.service jbattler-upload.service jbattler-reload.path caddy.service
systemctl restart caddy.service
echo "JBattler ready at https://${HOST}/"
