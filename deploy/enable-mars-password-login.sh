#!/usr/bin/env bash
# Run with sudo on Mars. Keep other users' authentication policy unchanged.
set -euo pipefail
account=shawn
config=/etc/ssh/sshd_config
sshd=/usr/sbin/sshd
if [[ $EUID -ne 0 ]]; then
    echo "Run this script with sudo." >&2
    exit 1
fi
id "$account" >/dev/null
"$sshd" -t
backup=$(mktemp /etc/ssh/sshd_config.wfh-backup.XXXXXX)
cp -p "$config" "$backup"
rollback() {
    cp -p "$backup" "$config"
    "$sshd" -t && systemctl reload ssh
}
trap rollback ERR
python3 - "$config" <<'PY'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text()
marker = "# WFH: password login for shawn"
if marker not in text:
    text = text.rstrip() + "\n\n" + marker + "\nMatch User shawn\n    PasswordAuthentication yes\n    PubkeyAuthentication yes\n    AuthenticationMethods any\n"
    path.write_text(text)
PY
"$sshd" -t
effective=$("$sshd" -T -C user="$account",host=localhost,addr=127.0.0.1)
grep -qx 'passwordauthentication yes' <<< "$effective"
grep -qx 'pubkeyauthentication yes' <<< "$effective"
grep -qx 'authenticationmethods any' <<< "$effective"
systemctl reload ssh
systemctl is-active --quiet ssh
trap - ERR
echo "SSH password and public-key login enabled for $account."
echo "Backup: $backup"
passwd -S "$account"
