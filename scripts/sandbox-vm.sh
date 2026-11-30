#!/usr/bin/env bash
# Disposable QEMU VMs used by sophon's `vm` sandbox mode. Runs inside WSL/Linux.
# `--name NAME` before the action picks a VM of its own (disk, port, sockets). No name is the default VM.
set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

VM_NAME=""
if [[ "${1:-}" == "--name" ]]; then VM_NAME="${2:-}"; shift 2; fi
[[ -z "$VM_NAME" || "$VM_NAME" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]] || die "VM name must be lowercase letters, digits, hyphens"
VM_ROOT="${SOPHON_VM_DIR:-$HOME/.local/share/sophon/vm}"
VM_DIR="$VM_ROOT${VM_NAME:+-$VM_NAME}"
IMAGES="$VM_ROOT-images"   # base images, shared by every VM
SSH_PORT="${SOPHON_VM_SSH_PORT:-2222}"
MEM_MB="${SOPHON_VM_MEM_MB:-2048}"
CPUS="${SOPHON_VM_CPUS:-2}"
DISK_SIZE="${SOPHON_VM_DISK:-20G}"
# unsafe: guest flushes are not forwarded to the host disk. A host crash can then cost this VM's
# disk, which a disposable sandbox can afford. With the WSL image on a hard drive, synced writes
# ran below 1 MB/s and a package install took over an hour. Set to writeback to forward flushes.
DISK_CACHE="${SOPHON_VM_DISK_CACHE:-unsafe}"
LOCAL_BASE_CANDIDATES=("$HOME/vms/qemu-lab/jammy-server-cloudimg-amd64.img")
VM_USER="sophon"
IMAGE="ubuntu"
DISPLAY_ON=0

DISK="$VM_DIR/disk.qcow2"
SEED="$VM_DIR/seed.iso"
KEY="$VM_DIR/id_ed25519"
PIDFILE="$VM_DIR/qemu.pid"
SERIAL="$VM_DIR/serial.log"
BOOTED="$VM_DIR/booted"   # "port net mem cpus display image" of the running VM
CTL="$VM_DIR/ctl.sock"    # ssh control connection: one handshake, then reused
QMP="$VM_DIR/qmp.sock"    # QEMU control socket: screenshots, input and reset from outside the guest
ALLOW="$VM_DIR/allow.txt"       # net=allowlist: the hosts the guest may reach, one pattern per line
ROUTES="$VM_DIR/routes.txt"     # hosts that get a credential from the proxy: host, header, scheme, user, env name
PROXY_LOG="$VM_DIR/proxy.log"   # every request the guest made through the proxy, allowed or denied
PROXY_SH="$VM_DIR/proxy.sh"     # what QEMU starts per guest connection (a path without spaces)
NET_SET="$VM_DIR/netset"        # this boot's guest already points at the proxy, or no longer does
PROXY_URL="http://10.0.2.100:3128"   # where the guest finds the proxy; it exists only inside the VM's network

image_url() {
  case "$1" in
    ubuntu) echo "${SOPHON_VM_IMAGE_URL:-https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img}" ;;
    # "generic", not "genericcloud": the cloud kernel is built without graphics drivers.
    debian) echo "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2" ;;
    *) die "image must be ubuntu or debian" ;;
  esac
}

# The default VM keeps its own base.img from before images were shared.
base_image() { if [[ -f "$VM_DIR/base.img" ]]; then echo "$VM_DIR/base.img"; else echo "$IMAGES/$1.img"; fi; }
vm_image() { cat "$VM_DIR/image" 2>/dev/null || echo ubuntu; }

need() {
  command -v "$1" >/dev/null 2>&1 || die "$1 not found (sudo apt install -y $2)"
}

kvm_usable() { [[ -r /dev/kvm && -w /dev/kvm ]]; }

running() {
  [[ -f "$PIDFILE" && "$(cat "/proc/$(cat "$PIDFILE")/comm" 2>/dev/null)" == qemu-system-* ]]
}

booted() { [[ -f "$BOOTED" ]] && awk -v f="$1" '{print $f}' "$BOOTED"; }

ssh_base() {
  ssh -i "$KEY" -p "$(booted 1 || echo "$SSH_PORT")" \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=5 \
    -o ServerAliveInterval=5 -o ServerAliveCountMax=3 \
    -o ControlMaster=auto -o ControlPath="$CTL" -o ControlPersist=600 \
    "$VM_USER@127.0.0.1" "$@"
}

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

free_port() {
  local p
  for p in $(seq "$SSH_PORT" $((SSH_PORT + 20))); do port_busy "$p" || { echo "$p"; return 0; }; done
  die "no free port in $SSH_PORT..$((SSH_PORT + 20)); set SOPHON_VM_SSH_PORT"
}

ssh_ready() { ssh_base true >/dev/null 2>&1; }
# The reused connection belongs to one boot of the guest: drop it when the guest restarts or is rolled back.
drop_ssh() { ssh -O exit -o ControlPath="$CTL" x >/dev/null 2>&1 || true; rm -f "$CTL"; }

# QEMU's control socket: works whatever state the guest is in. Client: src/integrations/shell/qmp.py.
qmp() {
  running || die "VM is not running (/vm up)"
  need python3 python3
  python3 "$HERE/../src/integrations/shell/qmp.py" "$QMP" "$@"
}

write_seed() {
  local tmp
  tmp="$(mktemp -d)"
  cat >"$tmp/meta-data" <<EOF
instance-id: sophon-$(date +%s)
local-hostname: sophon-${VM_NAME:-sandbox}
EOF
  cat >"$tmp/user-data" <<EOF
#cloud-config
users:
  - name: $VM_USER
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat "$KEY.pub")
ssh_pwauth: false
package_update: false
EOF
  xorriso -as mkisofs -quiet -output "$SEED" -volid cidata -joliet -rock \
    "$tmp/user-data" "$tmp/meta-data" 2>/dev/null
  rm -rf "$tmp"
}

new_disk() {
  rm -f "$DISK"
  qemu-img create -q -f qcow2 -F qcow2 -b "$(base_image "$(vm_image)")" "$DISK" "$DISK_SIZE"
  write_seed
}

cmd_setup() {
  need qemu-system-x86_64 qemu-system-x86
  need qemu-img qemu-utils
  need xorriso xorriso
  need ssh openssh-client
  mkdir -p "$VM_DIR" "$IMAGES"
  [[ -f "$KEY" ]] || ssh-keygen -q -t ed25519 -N "" -C sophon-sandbox -f "$KEY"
  [[ -f "$VM_DIR/image" || -f "$DISK" ]] || echo "$IMAGE" >"$VM_DIR/image"
  local base url found=""
  base="$(base_image "$(vm_image)")"
  if [[ ! -f "$base" ]]; then
    url="$(image_url "$(vm_image)")"
    if [[ "$(vm_image)" == ubuntu ]]; then
      for cand in "${LOCAL_BASE_CANDIDATES[@]}"; do
        [[ -f "$cand" ]] && found="$cand" && break
      done
    fi
    if [[ -n "$found" ]]; then
      echo "base image: linking $found"
      ln "$found" "$base" 2>/dev/null || cp "$found" "$base"
    else
      echo "base image: downloading $url"
      curl -fL --progress-bar -o "$base.part" "$url"
      mv "$base.part" "$base"
    fi
  fi
  [[ -f "$DISK" ]] || new_disk
  echo "setup ok: $VM_DIR"
  kvm_usable || echo "note: /dev/kvm not usable by $(id -un); VM will use slow TCG emulation. Fix: sudo usermod -aG kvm $(id -un), then 'wsl --shutdown'."
}

allow_now() { paste -sd, "$ALLOW" 2>/dev/null || true; }
# What the running VM's network was set up with: the allow-list, then the credential routes.
net_spec() { allow_now; cat "$ROUTES" 2>/dev/null || true; }

# net=allowlist: the guest gets no route and no DNS, only a proxy that QEMU starts per connection
# (src/integrations/shell/netproxy.py). Nothing listens on the host.
write_proxy() {
  local list="$1" routes="$2" env_file="$3" item extra=()
  printf '%s' "$routes" >"$ROUTES"
  [[ -z "$routes" || "$routes" == *$'\n' ]] || echo >>"$ROUTES"
  awk -F'\t' 'NF!=5 || $1!~/^[a-z0-9.-]+$/ || $2!~/^[A-Za-z0-9-]+$/ || $3!~/^(bearer|basic|raw)$/ || $5!~/^[A-Za-z_][A-Za-z0-9_]*$/ {bad=1} END {exit bad}' "$ROUTES" \
    || die "up: a credential route is not 'host<TAB>header<TAB>bearer|basic|raw<TAB>user<TAB>ENV_NAME'"
  if [[ -s "$ROUTES" ]]; then
    [[ -f "$env_file" ]] || die "up: credentials need the env file that holds them ($env_file)"
    extra=("$ROUTES" "$env_file")
  fi
  : >"$ALLOW"
  for item in ${list//,/ }; do
    [[ "$item" =~ ^[a-z0-9*.-]+$ ]] || die "up: '$item' is not a host name or pattern such as *.debian.org"
    echo "$item" >>"$ALLOW"
  done
  [[ -s "$ALLOW" ]] || die "up: --net allowlist needs --allow HOST[,HOST...]"
  need python3 python3
  { printf '#!/bin/sh\nexec python3 -I -S'
    printf ' %q' "$HERE/../src/integrations/shell/netproxy.py" "$ALLOW" "$PROXY_LOG" "${extra[@]}"
    printf ' 2>>%q\n' "$VM_DIR/proxy.err"; } >"$PROXY_SH"
  chmod +x "$PROXY_SH"
}

# Once per boot: point the guest's tools at the proxy, or take that away again. The disk may come
# from a boot with another network mode, or from a snapshot.
guest_net() {
  [[ -f "$NET_SET" ]] && return 0
  local hosts="" git="" host
  if [[ "$(booted 2)" == allowlist ]]; then
    # For a host with a credential, git asks over http: the proxy adds it and speaks https to the real host.
    hosts="$(cut -f1 "$ROUTES" 2>/dev/null | paste -sd' ' || true)"
    for host in $hosts; do git+="[url \"http://$host/\"]\n\tinsteadOf = https://$host/\n"; done
    ssh_base 'sudo sh -s' >/dev/null <<GUEST
printf '%b' '$git' >/etc/sophon-gitconfig
grep -qs sophon-gitconfig /etc/gitconfig || printf '[include]\n\tpath = /etc/sophon-gitconfig\n' >>/etc/gitconfig
printf '%s\n' 'export SOPHON_CREDENTIAL_HOSTS="$hosts"' >/etc/profile.d/sophon-credentials.sh
printf '%s\n' 'Acquire::http::Proxy "$PROXY_URL";' 'Acquire::https::Proxy "$PROXY_URL";' >/etc/apt/apt.conf.d/90sophon-proxy
printf '%s\n' 'export http_proxy=$PROXY_URL https_proxy=$PROXY_URL HTTP_PROXY=$PROXY_URL HTTPS_PROXY=$PROXY_URL no_proxy=localhost,127.0.0.1' >/etc/profile.d/sophon-proxy.sh
printf '%s\n' 'Defaults env_keep += "http_proxy https_proxy HTTP_PROXY HTTPS_PROXY no_proxy"' >/etc/sudoers.d/sophon-proxy
chmod 440 /etc/sudoers.d/sophon-proxy
GUEST
  else
    ssh_base 'sudo rm -f /etc/apt/apt.conf.d/90sophon-proxy /etc/profile.d/sophon-proxy.sh /etc/sudoers.d/sophon-proxy /etc/sophon-gitconfig /etc/profile.d/sophon-credentials.sh' >/dev/null
  fi
  : >"$NET_SET"
}

# Also, from sophon: --allow-b64, --routes-b64 (credential routes) and --env-file-b64 (where their values are).
# up [--net none|full|allowlist] [--allow HOST,...] [--mem MB] [--cpus N] [--disk SIZE] [--image ubuntu|debian] [--display] [--wait [s]]
cmd_up() {
  local net="full" allow="" routes="" env_file="" keep_net=0 wait_s="" gpu=() nic
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --net) net="$2"; shift 2 ;;
      --allow) allow="${2,,}"; shift 2 ;;
      --allow-b64) allow="$(echo "$2" | base64 -d)"; allow="${allow,,}"; shift 2 ;;   # a * must not meet a shell on the way
      --routes-b64) routes="$(echo "$2" | base64 -d)"; shift 2 ;;
      --env-file-b64) env_file="$(echo "$2" | base64 -d)"; shift 2 ;;
      --keep-net) keep_net=1; shift ;;   # boot again with the allow-list and routes this VM already has
      --mem) MEM_MB="$2"; shift 2 ;;
      --cpus) CPUS="$2"; shift 2 ;;
      --disk) DISK_SIZE="$2"; shift 2 ;;
      --image) IMAGE="$2"; shift 2 ;;
      --display) DISPLAY_ON=1; shift ;;
      --wait) shift; if [[ $# -gt 0 && "$1" =~ ^[0-9]+$ ]]; then wait_s="$1"; shift; else wait_s=900; fi ;;
      *) die "up: unknown option $1" ;;
    esac
  done
  [[ "$net" == none || "$net" == full || "$net" == allowlist ]] || die "up: --net must be none, full or allowlist"
  [[ "$net" == allowlist || -z "$allow" ]] || die "up: --allow needs --net allowlist"
  image_url "$IMAGE" >/dev/null
  [[ -f "$DISK" ]] || cmd_setup
  [[ "$(vm_image)" == "$IMAGE" ]] || die "this VM was built from $(vm_image), not $IMAGE: use another --name, or reset it"
  if running; then
    [[ "$(booted 2)" == "$net" ]] || die "VM runs with net=$(booted 2), wanted $net: /vm down first"
    [[ -z "$allow" || "$(printf '%s\n%s' "$allow" "$routes")" == "$(net_spec)" ]] \
      || die "VM runs with another allow-list or other credentials ($(allow_now)): /vm down first"
    echo "already running (pid $(cat "$PIDFILE"), net=$net)"
    return 0
  fi
  local accel="tcg" cpu="max" port restrict=off
  if kvm_usable; then accel="kvm"; cpu="host"; fi
  [[ "$net" == full ]] || restrict=on   # no route and no DNS for the guest; the ssh forward still works
  port="$(free_port)"
  nic="user,model=virtio-net-pci,restrict=$restrict,hostfwd=tcp:127.0.0.1:$port-:22"
  if [[ "$net" == allowlist ]]; then
    if [[ "$keep_net" == 0 ]]; then write_proxy "$allow" "$routes" "$env_file"; fi
    nic+=",guestfwd=tcp:${PROXY_URL#http://}-cmd:$PROXY_SH"
  fi
  rm -f "$CTL" "$QMP" "$NET_SET"
  : >"$SERIAL"
  qemu-img resize -q "$DISK" "$DISK_SIZE" 2>/dev/null || true   # grows only; the guest expands its root at boot
  # A virtual GPU with a KMS driver in the guest, and an absolute pointer so clicks land where asked.
  if [[ "$DISPLAY_ON" == 1 ]]; then gpu=(-vga virtio -device usb-ehci -device usb-tablet); fi
  qemu-system-x86_64 \
    -name "sophon-${VM_NAME:-sandbox}" \
    -machine q35,accel="$accel" -cpu "$cpu" \
    -m "$MEM_MB" -smp "$CPUS" \
    -drive file="$DISK",format=qcow2,if=virtio,cache="$DISK_CACHE" \
    -drive file="$SEED",format=raw,media=cdrom,readonly=on \
    -nic "$nic" \
    -display none -serial file:"$SERIAL" "${gpu[@]}" \
    -qmp unix:"$QMP",server=on,wait=off \
    -daemonize -pidfile "$PIDFILE"
  echo "$port $net $MEM_MB $CPUS $DISPLAY_ON $IMAGE" >"$BOOTED"
  echo "started (pid $(cat "$PIDFILE"), accel=$accel, image=$IMAGE, display=$DISPLAY_ON, net=$net, mem=${MEM_MB}M, cpus=$CPUS, ssh port $port)"
  if [[ -n "$wait_s" ]]; then cmd_wait "$wait_s"; fi
}

cmd_wait() {
  local limit="${1:-900}" waited=0
  until ssh_ready; do
    running || die "VM exited during boot; see $SERIAL"
    (( waited >= limit )) && die "ssh not ready after ${limit}s; see $SERIAL"
    sleep 5; waited=$((waited + 5))
  done
  echo "ready after ~${waited}s"
}

cmd_status() {
  if ! running; then
    echo "state: stopped"
    [[ -f "$DISK" ]] || echo "disk: missing (run setup)"
    return 0
  fi
  if ssh_ready; then
    echo "state: ready (pid $(cat "$PIDFILE"), ssh 127.0.0.1:$(booted 1), net=$(booted 2), mem=$(booted 3)M, cpus=$(booted 4), display=$(booted 5), image=$(booted 6))"
    ssh_base 'echo "guest: $(. /etc/os-release; echo $PRETTY_NAME), kernel $(uname -r), up $(uptime -p)"'
  else
    echo "state: booting (pid $(cat "$PIDFILE")); tail: $(tail -c 300 "$SERIAL" | tr -d '\r' | tail -n 1)"
  fi
  kvm_usable && echo "accel: kvm" || echo "accel: tcg (slow; add yourself to the kvm group)"
}

# End the QEMU process, after waiting up to $1 seconds for it to go by itself.
stop_now() {
  local pid; pid="$(cat "$PIDFILE")"
  drop_ssh
  for _ in $(seq 1 "${1:-0}"); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true   # it holds the lock on the disk file
  rm -f "$PIDFILE" "$BOOTED" "$CTL" "$QMP"
}

cmd_down() {
  running || { echo "not running"; rm -f "$PIDFILE"; return 0; }
  ssh_base 'sudo poweroff' >/dev/null 2>&1 || true
  stop_now 20
  echo "stopped"
}

cmd_reset() {
  cmd_down
  new_disk
  echo "disk reset to a clean base image (its snapshots are gone too)"
}

# exec-b64 <timeout_s> <cwd_b64> <command_b64> [net]; base64 keeps quoting intact through wsl.exe and ssh.
# With net, refuse a VM booted with a different network: a net=none profile never runs on an open VM.
cmd_exec_b64() {
  local timeout_s="$1" cwd_b64="$2" cmd_b64="$3" want_net="${4:-}" want_allow
  want_allow="$(echo "${5:-}" | base64 -d 2>/dev/null || true)"
  running || die "VM is not running (/vm up)"
  if [[ -n "$want_net" && "$(booted 2)" != "$want_net" ]]; then
    die "VM runs with net=$(booted 2) but the profile wants net=$want_net: /vm down, then /vm up"
  fi
  if [[ "$want_net" == allowlist && "$want_allow" != "$(net_spec)" ]]; then
    die "VM runs with another allow-list or other credentials than the profile's ($(allow_now)): /vm down, then /vm up"
  fi
  ssh_ready || die "VM is still booting (/vm status)"
  guest_net
  ssh_base "mkdir -p ~/work; cd -- \"\$(echo $cwd_b64 | base64 -d)\" 2>/dev/null || cd ~; timeout -k 5 ${timeout_s} bash -lc \"\$(echo $cmd_b64 | base64 -d)\""
}

# provision RECIPE: run scripts/vm-provision/RECIPE.sh inside the guest.
cmd_provision() {
  local recipe="${1:-}" file
  [[ "$recipe" =~ ^[a-z0-9-]+$ ]] || die "usage: provision RECIPE"
  file="$HERE/vm-provision/$recipe.sh"
  [[ -f "$file" ]] || die "no recipe '$recipe' in scripts/vm-provision"
  running || die "VM is not running (/vm up)"
  ssh_ready || die "VM is still booting (/vm status)"
  guest_net
  ssh_base 'bash -ls' <"$file"   # a login shell, so the recipe sees the proxy when there is one
}

# The files of DIR a copy into the guest takes, NUL-separated. In a git checkout: what git tracks or
# would track, so nothing ignored (venvs, models, data) and no .git. Never a secret file: .env and
# .env.* except the example, sample and template ones, as in the confined shell.
push_list() {
  if git -C "$1" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$1" ls-files -coz --exclude-standard
  else
    (cd "$1" && find . \( -name .git -o -name .venv -o -name node_modules -o -name __pycache__ \) -prune -o \( -type f -o -type l \) -print0)
  fi | python3 -c 'import sys
secret = lambda n: n == ".env" or (n.startswith(".env.") and not n.endswith((".example", ".sample", ".template")))
names = [n for n in sys.stdin.buffer.read().split(b"\0") if n]
kept = [n for n in names if not secret(n.decode("utf-8", "surrogateescape").rsplit("/", 1)[-1])]
sys.stdout.buffer.write(b"".join(n + b"\0" for n in kept))'
}

# push DIR [--max-mb N]: copy DIR into the guest as ~/work/NAME. One way; files deleted on the host stay in the guest.
cmd_push() {
  local src="${1:-}" max_mb="${SOPHON_VM_PUSH_MAX_MB:-500}" name list count bytes
  [[ -d "$src" ]] || die "usage: push DIR [--max-mb N]"
  if [[ "${2:-}" == --max-mb ]]; then max_mb="${3:-}"; fi
  [[ "$max_mb" =~ ^[0-9]+$ ]] || die "push: --max-mb takes a number"
  name="$(basename "$(cd "$src" && pwd)")"
  [[ "$name" =~ ^[A-Za-z0-9._-]+$ ]] || die "push: folder name '$name' needs letters, digits, dot, dash or underscore only"
  running || die "VM is not running (/vm up)"
  ssh_ready || die "VM is still booting (/vm status)"
  list="$(mktemp)"
  push_list "$src" >"$list"
  count="$(tr -cd '\0' <"$list" | wc -c)"
  bytes="$(cd "$src" && xargs -0 -r du -cb -- <"$list" 2>/dev/null | awk '$2=="total" {sum+=$1} END {print sum+0}')"
  if (( bytes > max_mb * 1024 * 1024 )); then
    rm -f "$list"
    die "push: $count files, $((bytes / 1024 / 1024)) MB, is over the ${max_mb} MB limit (--max-mb N raises it)"
  fi
  (cd "$src" && tar --null -T "$list" -cf -) | ssh_base "mkdir -p ~/work/$name && tar -xf - -C ~/work/$name"
  rm -f "$list"
  echo "pushed $count files, $((bytes / 1024)) kB, to ~/work/$name (secret files and ignored files left out)"
}

# net [LINES]: what this VM may reach, and what it asked for.
cmd_net() {
  running || { echo "net: VM is not running"; return 0; }
  echo "net: $(booted 2)"
  [[ "$(booted 2)" == allowlist ]] || return 0
  echo "allowed: $(allow_now)"
  if [[ -s "$ROUTES" ]]; then
    echo "credentials added by the proxy: $(awk -F'\t' '{printf "%s%s (%s)", (NR>1 ? ", " : ""), $1, $5}' "$ROUTES")"
  fi
  echo "requests, latest last:"
  tail -n "${1:-20}" "$PROXY_LOG" 2>/dev/null || true
}

cmd_click() {
  [[ "$(booted 5)" == 1 ]] || die "this VM has no pointer device: boot a profile with display: true"
  qmp click "$@"
}

# Wait until a boot other than $1 answers ssh. If none does within $2 s: a screenshot to $3,
# the end of the boot log, and what to do next.
await_guest() {
  local old="$1" limit="$2" shot="$3" start=$SECONDS now
  drop_ssh
  while (( SECONDS - start < limit )); do
    sleep 2
    running || die "VM exited; see $SERIAL"
    now="$(ssh_base 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null)" || continue
    if [[ -n "$now" && "$now" != "$old" ]]; then echo "guest answers after $((SECONDS - start))s"; return 0; fi
  done
  echo "error: the guest did not answer ssh within ${limit}s" >&2
  if qmp screenshot "$shot" >/dev/null 2>&1; then echo "screen: $shot" >&2; fi
  echo "boot log, last lines:" >&2
  tail -c 2000 "$SERIAL" | tr -d '\r' | sed 's/\x1b\[[0-9;?!]*[A-Za-z]//g; s/\x1b\][0-9;]*//g' | grep -v '^[[:space:]]*$' | tail -n 8 >&2
  echo "next: /vm restore NAME rolls back, /vm reboot --hard resets, /vm reset gives a clean disk" >&2
  exit 1
}

# reboot [--hard] [--wait S] [--shot FILE]: restart the guest and wait for it. --hard does not ask the guest.
cmd_reboot() {
  local hard=0 limit=90 shot="$VM_DIR/watchdog.png" old
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --hard) hard=1; shift ;;
      --wait) limit="$2"; shift 2 ;;
      --shot) shot="$2"; shift 2 ;;
      *) die "reboot: unknown option $1" ;;
    esac
  done
  running || die "VM is not running (/vm up)"
  old="$(ssh_base 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null || true)"
  if [[ "$hard" == 0 && -n "$old" ]]; then
    ssh_base 'sudo systemctl reboot' >/dev/null 2>&1 || true
    echo "reboot requested in the guest"
  else
    qmp reset >/dev/null
    echo "reset from outside, the guest was not asked"
  fi
  await_guest "$old" "$limit" "$shot"
}

# Snapshots live inside the VM's disk file. Taken while the VM runs they hold the memory too,
# so a restore puts the running machine back as it was, without a boot.
snap_arg() {
  [[ "${1:-}" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]] || die "usage: $2 NAME (lowercase letters, digits, hyphens)"
  [[ -f "$DISK" ]] || die "no disk (run setup)"
}
snap_rows() { qemu-img snapshot -U -l "$DISK" | awk 'NR>2'; }   # ID TAG SIZE UNIT DATE TIME CLOCK
snap_exists() { snap_rows | awk -v n="$1" '$2==n {found=1} END {exit !found}'; }
snap_has_memory() { snap_rows | awk -v n="$1" '$2==n && $3!=0 {found=1} END {exit !found}'; }
# Monitor commands that print only when they fail.
hmp_quiet() { local out; out="$(qmp hmp "$@")" || exit 1; [[ -z "$out" ]] || die "$out"; }

cmd_snapshot() {
  snap_arg "${1:-}" snapshot
  if running; then
    # Flush first: when the memory cannot be loaded later, the disk part has to stand on its own.
    ssh_base sync >/dev/null 2>&1 || true
    hmp_quiet savevm "$1"   # replaces a snapshot of the same name
    echo "snapshot $1 saved (disk and memory)"
  else
    if snap_exists "$1"; then qemu-img snapshot -d "$1" "$DISK"; fi
    qemu-img snapshot -c "$1" "$DISK"
    echo "snapshot $1 saved (disk only, the VM is stopped)"
  fi
}

# restore NAME [--wait S] [--shot FILE]
cmd_restore() {
  local name="${1:-}" limit=90 shot="$VM_DIR/watchdog.png" again=() why=""
  snap_arg "$name" restore; shift
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --wait) limit="$2"; shift 2 ;;
      --shot) shot="$2"; shift 2 ;;
      *) die "restore: unknown option $1" ;;
    esac
  done
  snap_exists "$name" || die "no snapshot '$name' (/vm snapshots)"
  if ! running; then
    qemu-img snapshot -a "$name" "$DISK"
    echo "disk restored to $name; /vm up boots it"
    return 0
  fi
  if snap_has_memory "$name"; then
    why="$(qmp hmp loadvm "$name" 2>&1)" || true
    if [[ -z "$why" ]]; then
      await_guest "" "$limit" "$shot"
      rm -f "$NET_SET"   # the snapshot's guest may point at a proxy this boot does not have, or the reverse
      ssh_base "sudo date -u -s @$(date +%s)" >/dev/null 2>&1 || true   # the guest woke up with the snapshot's clock
      echo "restored $name: disk and memory are back at the snapshot"
      return 0
    fi
    # Memory only loads into a machine built like the one it was saved from (same memory size, devices and acceleration).
    echo "the memory of $name did not load (${why//$'\n'/ }): rolling the disk back and booting instead"
  fi
  # Disk only: stop without asking the guest (its disk is discarded anyway), roll back, boot as before.
  again=(--net "$(booted 2)" --mem "$(booted 3)" --cpus "$(booted 4)" --image "$(booted 6)")
  if [[ "$(booted 2)" == allowlist ]]; then again+=(--keep-net); fi
  if [[ "$(booted 5)" == 1 ]]; then again+=(--display); fi
  stop_now
  qemu-img snapshot -a "$name" "$DISK"
  cmd_up "${again[@]}" >/dev/null
  await_guest "" "$limit" "$shot"
  echo "restored $name: the disk is back at the snapshot and the guest was booted again"
}

cmd_snapshots() {
  [[ -f "$DISK" ]] || die "no disk (run setup)"
  snap_rows | awk '{printf "%-24s %-11s %s %s\n", $2, ($3==0 ? "disk only" : $3" "$4), $5, $6} END {if (!NR) print "(no snapshots)"}'
  echo "disk file on the host: $(du -h "$DISK" | cut -f1)"
}

cmd_forget() {
  snap_arg "${1:-}" forget
  snap_exists "$1" || die "no snapshot '$1' (/vm snapshots)"
  if running; then hmp_quiet delvm "$1"; else qemu-img snapshot -d "$1" "$DISK"; fi
  echo "snapshot $1 deleted"
}

cmd_ssh_hint() {
  echo "ssh -i $KEY -p $(booted 1 || echo "$SSH_PORT") -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $VM_USER@127.0.0.1"
}

case "${1:-status}" in
  setup) cmd_setup ;;
  up) shift; cmd_up "$@" ;;
  wait) shift; cmd_wait "$@" ;;
  status) cmd_status ;;
  down) cmd_down ;;
  reset) cmd_reset ;;
  exec-b64) shift; cmd_exec_b64 "$@" ;;
  provision) shift; cmd_provision "$@" ;;
  net) shift; cmd_net "$@" ;;
  push) shift; cmd_push "$@" ;;
  push-list) shift; push_list "$@" | tr '\0' '\n' ;;
  screenshot|type-b64|key) [[ $# -eq 2 ]] || die "usage: $1 ARG"; qmp "$@" ;;
  click) shift; cmd_click "$@" ;;
  reboot) shift; cmd_reboot "$@" ;;
  snapshot) shift; cmd_snapshot "$@" ;;
  restore) shift; cmd_restore "$@" ;;
  snapshots) cmd_snapshots ;;
  forget) shift; cmd_forget "$@" ;;
  ssh) shift; if [[ $# -gt 0 ]]; then ssh_base "$@"; else cmd_ssh_hint; fi ;;
  *) die "usage: sandbox-vm.sh [--name NAME] setup|up [--net none|full|allowlist] [--allow HOST,...] [--mem MB] [--cpus N] [--disk SIZE] [--image ubuntu|debian] [--display] [--wait [s]]|wait [s]|status|down|reset|ssh [cmd]|provision RECIPE|net [LINES]|push DIR [--max-mb N]|exec-b64 T CWD CMD [NET [ALLOW_B64]]|screenshot FILE|type-b64 TEXT|key COMBO|click X Y [BUTTON]|reboot [--hard] [--wait S] [--shot FILE]|snapshot NAME|restore NAME [--wait S] [--shot FILE]|snapshots|forget NAME" ;;
esac
