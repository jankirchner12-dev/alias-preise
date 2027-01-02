#!/usr/bin/env bash
# Make /dev/kvm readable and writable for the emulator job.
set -euo pipefail

dev="${ALIAS_KVM_DEV:-/dev/kvm}"

show() {
  if [ -e "$dev" ]; then
    ls -l "$dev"
    stat -c 'mode=%a owner=%U group=%G' "$dev" || true
  else
    echo "$dev fehlt"
  fi
}

echo "KVM vorher:"
show

if [ "${ALIAS_KVM_SKIP_UDEV:-}" != "1" ]; then
  echo 'KERNEL=="kvm", GROUP="kvm", MODE="0666", OPTIONS+="static_node=kvm"' | sudo tee /etc/udev/rules.d/99-kvm4all.rules >/dev/null
  sudo udevadm control --reload-rules || echo "udev reload fehlgeschlagen"
  # trigger is asynchronous; settle waits until the packaged 0660 rule has been replaced.
  sudo udevadm trigger --name-match=kvm || echo "udev trigger fehlgeschlagen"
  sudo udevadm settle --timeout=15 || echo "udev settle fehlgeschlagen"
fi

if [ -e "$dev" ] && { [ ! -r "$dev" ] || [ ! -w "$dev" ]; }; then
  chmod 666 "$dev" 2>/dev/null || sudo chmod 666 "$dev"
fi

echo "KVM nachher:"
show

if [ ! -e "$dev" ] || [ ! -r "$dev" ] || [ ! -w "$dev" ]; then
  echo "KVM ist nicht freigegeben: $dev ist nicht lesbar und schreibbar."
  exit 1
fi
echo "KVM freigegeben"
