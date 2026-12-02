#!/usr/bin/env bash
# Disposable QEMU VM used by sophon's `vm` sandbox mode. Runs inside WSL/Linux.
set -euo pipefail

VM_DIR="${SOPHON_VM_DIR:-$HOME/.local/share/sophon/vm}"
SSH_PORT="${SOPHON_VM_SSH_PORT:-2222}"
MEM_MB="${SOPHON_VM_MEM_MB:-2048}"
CPUS="${SOPHON_VM_CPUS:-2}"
DISK_SIZE="${SOPHON_VM_DISK:-20G}"
IMAGE_URL="${SOPHON_VM_IMAGE_URL:-https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img}"
LOCAL_BASE_CANDIDATES=("$HOME/vms/qemu-lab/jammy-server-cloudimg-amd64.img")
VM_USER="sophon"

BASE="$VM_DIR/base.img"
DISK="$VM_DIR/disk.qcow2"
SEED="$VM_DIR/seed.iso"
KEY="$VM_DIR/id_ed25519"
PIDFILE="$VM_DIR/qemu.pid"
SERIAL="$VM_DIR/serial.log"
BOOTED="$VM_DIR/booted"   # "port net mem cpus" of the running VM
CTL="$VM_DIR/ctl.sock"    # ssh control connection: one handshake, then reused

die() { echo "error: $*" >&2; exit 1; }

need() {
  command -v "$1" >/dev/null 2>&1 || die "$1 not found (sudo apt install -y $2)"
}

kvm_usable() { [[ -r /dev/kvm && -w /dev/kvm ]]; }

running() {
  [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

booted() { [[ -f "$BOOTED" ]] && awk -v f="$1" '{print $f}' "$BOOTED"; }

ssh_base() {
  ssh -i "$KEY" -p "$(booted 1 || echo "$SSH_PORT")" \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=5 \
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

write_seed() {
  local tmp
  tmp="$(mktemp -d)"
  cat >"$tmp/meta-data" <<EOF
instance-id: sophon-$(date +%s)
local-hostname: sophon-sandbox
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
  qemu-img create -q -f qcow2 -F qcow2 -b "$BASE" "$DISK" "$DISK_SIZE"
  write_seed
}

cmd_setup() {
  need qemu-system-x86_64 qemu-system-x86
  need qemu-img qemu-utils
  need xorriso xorriso
  need ssh openssh-client
  mkdir -p "$VM_DIR"
  [[ -f "$KEY" ]] || ssh-keygen -q -t ed25519 -N "" -C sophon-sandbox -f "$KEY"
  if [[ ! -f "$BASE" ]]; then
    local found=""
    for cand in "${LOCAL_BASE_CANDIDATES[@]}"; do
      [[ -f "$cand" ]] && found="$cand" && break
    done
    if [[ -n "$found" ]]; then
      echo "base image: linking $found"
      ln "$found" "$BASE" 2>/dev/null || cp "$found" "$BASE"
    else
      echo "base image: downloading $IMAGE_URL"
      curl -fL --progress-bar -o "$BASE.part" "$IMAGE_URL"
      mv "$BASE.part" "$BASE"
    fi
  fi
  [[ -f "$DISK" ]] || new_disk
  echo "setup ok: $VM_DIR"
  kvm_usable || echo "note: /dev/kvm not usable by $(id -un); VM will use slow TCG emulation. Fix: sudo usermod -aG kvm $(id -un), then 'wsl --shutdown'."
}

has_value() { [[ $# -ge 2 ]] || die "up: $1 needs a value"; }

# up [--net none|full] [--mem MB] [--cpus N] [--wait [s]]
cmd_up() {
  local net="full" wait_s="" mem="" cpus=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --net) has_value "$@"; net="$2"; shift 2 ;;
      --mem) has_value "$@"; mem="$2"; MEM_MB="$2"; shift 2 ;;
      --cpus) has_value "$@"; cpus="$2"; CPUS="$2"; shift 2 ;;
      --wait) shift; if [[ $# -gt 0 && "$1" =~ ^[0-9]+$ ]]; then wait_s="$1"; shift; else wait_s=900; fi ;;
      *) die "up: unknown option $1" ;;
    esac
  done
  [[ "$net" == none || "$net" == full ]] || die "up: --net must be none or full"
  [[ -f "$DISK" ]] || cmd_setup
  if running; then
    [[ "$(booted 2)" == "$net" ]] || die "VM runs with net=$(booted 2), wanted $net: /vm down first"
    # Limits apply at boot only: a running VM with others would ignore them.
    [[ -z "$mem" || "$(booted 3)" == "$mem" ]] || die "VM runs with mem=$(booted 3)M, wanted ${mem}M: /vm down first"
    [[ -z "$cpus" || "$(booted 4)" == "$cpus" ]] || die "VM runs with cpus=$(booted 4), wanted $cpus: /vm down first"
    echo "already running (pid $(cat "$PIDFILE"), net=$net)"
    if [[ -n "$wait_s" ]]; then cmd_wait "$wait_s"; fi
    return 0
  fi
  local accel="tcg" cpu="max" port restrict=off
  if kvm_usable; then accel="kvm"; cpu="host"; fi
  [[ "$net" == none ]] && restrict=on   # guest reaches nothing; the ssh forward still works
  port="$(free_port)"
  rm -f "$CTL"
  : >"$SERIAL"
  qemu-system-x86_64 \
    -name sophon-sandbox \
    -machine q35,accel="$accel" -cpu "$cpu" \
    -m "$MEM_MB" -smp "$CPUS" \
    -drive file="$DISK",format=qcow2,if=virtio \
    -drive file="$SEED",format=raw,media=cdrom,readonly=on \
    -nic user,model=virtio-net-pci,restrict="$restrict",hostfwd=tcp:127.0.0.1:"$port"-:22 \
    -display none -serial file:"$SERIAL" \
    -daemonize -pidfile "$PIDFILE"
  echo "$port $net $MEM_MB $CPUS" >"$BOOTED"
  echo "started (pid $(cat "$PIDFILE"), accel=$accel, net=$net, mem=${MEM_MB}M, cpus=$CPUS, ssh port $port)"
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
    echo "state: ready (pid $(cat "$PIDFILE"), ssh 127.0.0.1:$(booted 1), net=$(booted 2), mem=$(booted 3)M, cpus=$(booted 4))"
    ssh_base 'echo "guest: $(. /etc/os-release; echo $PRETTY_NAME), kernel $(uname -r), up $(uptime -p)"'
  else
    echo "state: booting (pid $(cat "$PIDFILE")); tail: $(tail -c 300 "$SERIAL" | tr -d '\r' | tail -n 1)"
  fi
  kvm_usable && echo "accel: kvm" || echo "accel: tcg (slow; add yourself to the kvm group)"
}

cmd_down() {
  running || { echo "not running"; rm -f "$PIDFILE"; return 0; }
  local pid; pid="$(cat "$PIDFILE")"
  ssh_base 'sudo poweroff' >/dev/null 2>&1 || true
  ssh -O exit -o ControlPath="$CTL" x >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  kill -0 "$pid" 2>/dev/null && kill "$pid" 2>/dev/null || true
  rm -f "$PIDFILE" "$BOOTED" "$CTL"
  echo "stopped"
}

cmd_reset() {
  cmd_down
  new_disk
  echo "disk reset to a clean base image"
}

# exec-b64 <timeout_s> <cwd_b64> <command_b64> [net]; base64 keeps quoting intact through wsl.exe and ssh.
# With net, refuse a VM booted with a different network: a net=none profile never runs on an open VM.
cmd_exec_b64() {
  local timeout_s="$1" cwd_b64="$2" cmd_b64="$3" want_net="${4:-}"
  running || die "VM is not running (/vm up)"
  if [[ -n "$want_net" && "$(booted 2)" != "$want_net" ]]; then
    die "VM runs with net=$(booted 2) but the profile wants net=$want_net: /vm down, then /vm up"
  fi
  ssh_ready || die "VM is still booting (/vm status)"
  ssh_base "mkdir -p ~/work; cd -- \"\$(echo $cwd_b64 | base64 -d)\" 2>/dev/null || cd ~; timeout -k 5 ${timeout_s} bash -lc \"\$(echo $cmd_b64 | base64 -d)\""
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
  ssh) shift; if [[ $# -gt 0 ]]; then ssh_base "$@"; else cmd_ssh_hint; fi ;;
  *) die "usage: sandbox-vm.sh setup|up [--net none|full] [--mem MB] [--cpus N] [--wait [s]]|wait [s]|status|down|reset|ssh [cmd]|exec-b64 T CWD CMD [NET]" ;;
esac
