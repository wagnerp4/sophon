#!/usr/bin/env bash
# Disposable QEMU VMs used by sophon's `vm` sandbox mode. Runs inside WSL/Linux.
# `--name NAME` before the action picks a VM of its own (disk, port, sockets). No name is the default VM.
set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --want-net NET: the network the active profile asks for. Verbs that drive a running VM refuse one
# booted with another: a net=none profile never acts on an open VM.
VM_NAME="" WANT_NET=""
while [[ "${1:-}" == --name || "${1:-}" == --want-net ]]; do
  [[ -n "${2:-}" ]] || die "$1 needs a value"
  if [[ "$1" == --name ]]; then VM_NAME="$2"; else WANT_NET="$2"; fi
  shift 2
done
[[ -z "$VM_NAME" || "$VM_NAME" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]] || die "VM name must be lowercase letters, digits, hyphens"
[[ "$VM_NAME" != images ]] || die "VM name images is taken by the base images' folder"
VM_ROOT="${SOPHON_VM_DIR:-$HOME/.local/share/sophon/vm}"
VM_DIR="$VM_ROOT${VM_NAME:+-$VM_NAME}"
IMAGES="$VM_ROOT-images"   # base images, shared by every VM
SSH_PORT="${SOPHON_VM_SSH_PORT:-2222}"
MEM_MB="${SOPHON_VM_MEM_MB:-2048}"
STOP_GRACE_S="${SOPHON_VM_STOP_GRACE:-10}"   # seconds QEMU gets after TERM before KILL
DOWN_WAIT_S="${SOPHON_VM_DOWN_WAIT:-20}"     # seconds the guest gets to power off by itself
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

image_url() {
  case "$1" in
    ubuntu) echo "${SOPHON_VM_IMAGE_URL:-https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img}" ;;
    # "generic", not "genericcloud": the cloud kernel is built without graphics drivers.
    debian) echo "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2" ;;
    *) die "image must be ubuntu or debian" ;;
  esac
}

# The default VM keeps its own Ubuntu base.img from before images were shared.
base_image() {
  if [[ "$1" == ubuntu && -f "$VM_DIR/base.img" ]]; then echo "$VM_DIR/base.img"; else echo "$IMAGES/$1.img"; fi
}
# The image this VM was built from, recorded with its disk. A disk without the record predates
# images: Ubuntu. A VM with no disk yet takes the image asked for.
vm_image() {
  if [[ ! -f "$DISK" ]]; then echo "$IMAGE"
  elif [[ -f "$VM_DIR/image" ]]; then cat "$VM_DIR/image"
  else echo ubuntu; fi
}
same_image() {
  [[ "$(vm_image)" == "$IMAGE" ]] \
    || die "this VM was built from $(vm_image), not $IMAGE: /vm reset rebuilds it from $IMAGE (its disk is lost)"
}
has_value() { [[ $# -ge 2 ]] || die "$1 needs a value"; }
no_options() { [[ $# -eq 0 ]] || die "unexpected $1"; }

# expected_sum URL: "TOOL HASH" for the image, from the checksum list published next to it.
# It comes over the same HTTPS as the image: it catches a truncated or corrupted download.
expected_sum() {
  local url="$1" name="${1##*/}" list tool hash
  # The checksum belongs to the custom Ubuntu URL, not to the Debian image.
  if [[ -n "${SOPHON_VM_IMAGE_SHA256:-}" && "$url" == "${SOPHON_VM_IMAGE_URL:-}" ]]; then
    echo "sha256 $SOPHON_VM_IMAGE_SHA256"; return
  fi
  case "$url" in
    https://cloud-images.ubuntu.com/*) list=SHA256SUMS; tool=sha256 ;;
    https://cloud.debian.org/*) list=SHA512SUMS; tool=sha512 ;;
    *) die "no checksum list for $url: set SOPHON_VM_IMAGE_SHA256" ;;
  esac
  hash="$(curl -fsSL "${url%/*}/$list" | awk -v n="$name" '$2 == n || $2 == "*" n {print $1; exit}')"
  [[ -n "$hash" ]] || die "no checksum for $name in ${url%/*}/$list"
  echo "$tool $hash"
}

file_sum() {
  if command -v "${1}sum" >/dev/null 2>&1; then "${1}sum" "$2"; else shasum -a "${1#sha}" "$2"; fi | awk '{print $1}'
}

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

same_net() {
  [[ -z "$WANT_NET" || "$(booted 2)" == "$WANT_NET" ]] \
    || die "VM runs with net=$(booted 2) but the profile wants net=$WANT_NET: /vm down, then /vm up"
}

# QEMU's control socket: works whatever state the guest is in. Client: src/integrations/shell/qmp.py.
qmp() {
  running || die "VM is not running (/vm up)"
  same_net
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
  local image
  image="$(vm_image)"
  rm -f "$DISK"
  qemu-img create -q -f qcow2 -F qcow2 -b "$(base_image "$image")" "$DISK" "$DISK_SIZE"
  echo "$image" >"$VM_DIR/image"
  write_seed
}

# fetch_base IMAGE: the shared base image, linked from a local copy or downloaded and checked.
fetch_base() {
  local base url found=""
  base="$(base_image "$1")"
  [[ ! -f "$base" ]] || return 0
  url="$(image_url "$1")"
  if [[ "$1" == ubuntu ]]; then
    for cand in "${LOCAL_BASE_CANDIDATES[@]}"; do
      [[ -f "$cand" ]] && found="$cand" && break
    done
  fi
  if [[ -n "$found" ]]; then
    echo "base image: linking $found"
    ln "$found" "$base" 2>/dev/null || cp "$found" "$base"
    return 0
  fi
  local sum tool want
  sum="$(expected_sum "$url")" || exit 1
  read -r tool want <<<"$sum"
  echo "base image: downloading $url"
  curl -fL --progress-bar -o "$base.part" "$url"
  if [[ "$(file_sum "$tool" "$base.part")" != "$want" ]]; then
    rm -f "$base.part"
    die "base image: $tool checksum of $url does not match"
  fi
  mv "$base.part" "$base"
}

# setup [--image ubuntu|debian]
cmd_setup() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --image) has_value "$@"; IMAGE="$2"; image_url "$IMAGE" >/dev/null; same_image; shift 2 ;;
      *) die "setup: unknown option $1" ;;
    esac
  done
  need qemu-system-x86_64 qemu-system-x86
  need qemu-img qemu-utils
  need xorriso xorriso
  need ssh openssh-client
  mkdir -p "$VM_DIR" "$IMAGES"
  [[ -f "$KEY" ]] || ssh-keygen -q -t ed25519 -N "" -C sophon-sandbox -f "$KEY"
  fetch_base "$(vm_image)"
  [[ -f "$DISK" ]] || new_disk
  echo "setup ok: $VM_DIR"
  kvm_usable || echo "note: /dev/kvm not usable by $(id -un); VM will use slow TCG emulation. Fix: sudo usermod -aG kvm $(id -un), then 'wsl --shutdown'."
}

# up [--net none|full] [--mem MB] [--cpus N] [--disk SIZE] [--image ubuntu|debian] [--display] [--wait [s]]
cmd_up() {
  local net="full" wait_s="" mem="" cpus="" gpu=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --net) has_value "$@"; net="$2"; shift 2 ;;
      --mem) has_value "$@"; mem="$2"; MEM_MB="$2"; shift 2 ;;
      --cpus) has_value "$@"; cpus="$2"; CPUS="$2"; shift 2 ;;
      --disk) has_value "$@"; DISK_SIZE="$2"; shift 2 ;;
      --image) has_value "$@"; IMAGE="$2"; shift 2 ;;
      --display) DISPLAY_ON=1; shift ;;
      --wait) shift; if [[ $# -gt 0 && "$1" =~ ^[0-9]+$ ]]; then wait_s="$1"; shift; else wait_s=900; fi ;;
      *) die "up: unknown option $1" ;;
    esac
  done
  [[ "$net" == none || "$net" == full ]] || die "up: --net must be none or full"
  image_url "$IMAGE" >/dev/null
  [[ -f "$DISK" ]] || cmd_setup
  same_image
  if running; then
    [[ "$(booted 2)" == "$net" ]] || die "VM runs with net=$(booted 2), wanted $net: /vm down first"
    # Limits apply at boot only: a running VM with others would ignore them.
    [[ -z "$mem" || "$(booted 3)" == "$mem" ]] || die "VM runs with mem=$(booted 3)M, wanted ${mem}M: /vm down first"
    [[ -z "$cpus" || "$(booted 4)" == "$cpus" ]] || die "VM runs with cpus=$(booted 4), wanted $cpus: /vm down first"
    # A VM booted before displays existed has no fifth field: it has no display.
    [[ "$(booted 5)" == "$DISPLAY_ON" || ( -z "$(booted 5)" && "$DISPLAY_ON" == 0 ) ]] \
      || die "VM runs with display=$(booted 5), wanted $DISPLAY_ON: /vm down first"
    echo "already running (pid $(cat "$PIDFILE"), net=$net)"
    if [[ -n "$wait_s" ]]; then cmd_wait "$wait_s"; fi
    return 0
  fi
  local accel="tcg" cpu="max" port restrict=off
  if kvm_usable; then accel="kvm"; cpu="host"; fi
  [[ "$net" == none ]] && restrict=on   # guest reaches nothing; the ssh forward still works
  port="$(free_port)"
  rm -f "$CTL" "$QMP"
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
    -nic user,model=virtio-net-pci,restrict="$restrict",hostfwd=tcp:127.0.0.1:"$port"-:22 \
    -display none -serial file:"$SERIAL" "${gpu[@]}" \
    -qmp unix:"$QMP",server=on,wait=off \
    -daemonize -pidfile "$PIDFILE"
  echo "$port $net $MEM_MB $CPUS $DISPLAY_ON $IMAGE" >"$BOOTED"
  echo "started (pid $(cat "$PIDFILE"), accel=$accel, image=$IMAGE, display=$DISPLAY_ON, net=$net, mem=${MEM_MB}M, cpus=$CPUS, ssh port $port)"
  if [[ -n "$wait_s" ]]; then cmd_wait "$wait_s"; fi
}

cmd_wait() {
  [[ $# -le 1 && "${1:-0}" =~ ^[0-9]+$ ]] || die "usage: wait [SECONDS]"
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

# Whether a pid is QEMU: 0 yes, 1 another process (a stale pid file, e.g. after a WSL restart),
# 2 cannot tell. Only QEMU is ever killed with -9.
pid_is_qemu() {
  local comm
  if [[ -r "/proc/$1/comm" ]]; then
    comm="$(cat "/proc/$1/comm" 2>/dev/null)" || return 1   # Linux and WSL, also without ps
  elif command -v ps >/dev/null 2>&1; then
    comm="$(ps -p "$1" -o comm= 2>/dev/null)" || return 1  # macOS gives the path
  else
    return 2
  fi
  [[ "${comm##*/}" == qemu-system* ]]   # Linux keeps the first 15 characters
}

alive() { kill -0 "$1" 2>/dev/null; }

# Wait up to $2 tenths of a second for pid $1 to be gone. (seq 1 0 counts down on macOS.)
gone_within() {
  local i; for ((i = 0; i < $2; i++)); do alive "$1" || return 0; sleep 0.1; done
  ! alive "$1"
}

# End QEMU after waiting up to $1 s for it to go by itself: TERM, then KILL after STOP_GRACE_S.
# It holds the lock on the disk file until it is gone. A pid that is not QEMU is left alone.
stop_now() {
  local pid is; pid="$(cat "$PIDFILE")"
  drop_ssh
  if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && alive "$pid"; then
    is=0; pid_is_qemu "$pid" || is=$?
    if [[ "$is" == 1 ]]; then
      ! alive "$pid" || echo "note: pid $pid is not QEMU (a stale pid file): left alone" >&2
    elif ! gone_within "$pid" $(( ${1:-0} * 10 )); then
      kill "$pid" 2>/dev/null || true
      if ! gone_within "$pid" $((STOP_GRACE_S * 10)) && pid_is_qemu "$pid"; then
        kill -9 "$pid" 2>/dev/null || true   # checked again: the pid may have been reused meanwhile
        gone_within "$pid" 20 || true
      fi
      ! alive "$pid" || die "QEMU (pid $pid) did not stop"
    fi
  fi
  rm -f "$PIDFILE" "$BOOTED" "$CTL" "$QMP"
}

cmd_down() {
  running || { echo "not running"; rm -f "$PIDFILE"; return 0; }
  ssh_base 'sudo poweroff' >/dev/null 2>&1 || true
  stop_now "$DOWN_WAIT_S"
  echo "stopped"
}

# reset [--image ubuntu|debian]: a clean disk, from another image only when one is named.
cmd_reset() {
  local asked=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --image) has_value "$@"; asked="$2"; image_url "$asked" >/dev/null; shift 2 ;;
      *) die "reset: unknown option $1" ;;
    esac
  done
  IMAGE="${asked:-$(vm_image)}"
  cmd_down
  if [[ ! -f "$DISK" || "$(vm_image)" != "$IMAGE" ]]; then
    # The new base first: a failed download leaves the old disk as it was.
    mkdir -p "$VM_DIR" "$IMAGES"
    fetch_base "$IMAGE"
    rm -f "$DISK" "$VM_DIR/image"
    cmd_setup
    echo "disk rebuilt from $IMAGE"
    return
  fi
  new_disk
  echo "disk reset to a clean base image (its snapshots are gone too)"
}

# exec-b64 <timeout_s> <cwd_b64> <command_b64> [net]; base64 keeps quoting intact through wsl.exe and ssh.
# With net, refuse a VM booted with a different network: a net=none profile never runs on an open VM.
cmd_exec_b64() {
  [[ $# -ge 3 && $# -le 4 ]] || die "usage: exec-b64 T CWD CMD [NET]"
  local timeout_s="$1" cwd_b64="$2" cmd_b64="$3" want_net="${4:-}"
  running || die "VM is not running (/vm up)"
  if [[ -n "$want_net" && "$(booted 2)" != "$want_net" ]]; then
    die "VM runs with net=$(booted 2) but the profile wants net=$want_net: /vm down, then /vm up"
  fi
  ssh_ready || die "VM is still booting (/vm status)"
  ssh_base "mkdir -p ~/work; cd -- \"\$(echo $cwd_b64 | base64 -d)\" 2>/dev/null || cd ~; timeout -k 5 ${timeout_s} bash -lc \"\$(echo $cmd_b64 | base64 -d)\""
}

# provision RECIPE: run scripts/vm-provision/RECIPE.sh inside the guest.
cmd_provision() {
  [[ $# -le 1 ]] || die "usage: provision RECIPE"
  local recipe="${1:-}" file
  [[ "$recipe" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "usage: provision RECIPE"
  file="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/vm-provision/$recipe.sh"
  [[ -f "$file" ]] || die "no recipe '$recipe' in scripts/vm-provision"
  running || die "VM is not running (/vm up)"
  ssh_ready || die "VM is still booting (/vm status)"
  ssh_base 'bash -s' <"$file"
}

cmd_click() {
  [[ $# -ge 2 && $# -le 3 ]] || die "usage: click X Y [left|right|middle]"
  running || die "VM is not running (/vm up)"
  [[ "$(booted 5)" == 1 ]] || die "this VM has no pointer device: boot a profile with display: true"
  qmp click "$@"
}

# The end of the boot log, as plain ASCII: the guest writes it, a terminal shows it. Bytes, not
# characters (LC_ALL=C): one invalid byte must not stop sed or turn grep's output into a note.
# Every control byte but newline goes, and every byte above 0x7e, C1 controls in UTF-8 included.
boot_tail() {
  tail -c 2000 "$SERIAL" | LC_ALL=C sed 's/\x1b\[[0-9;?!]*[A-Za-z]//g' \
    | LC_ALL=C tr -d '\000-\011\013-\037\177-\377' | LC_ALL=C grep -av '^[[:space:]]*$' | tail -n 8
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
  boot_tail >&2 || true
  echo "next: /vm restore NAME rolls back, /vm reboot --hard resets, /vm reset gives a clean disk" >&2
  exit 1
}

# reboot [--hard] [--wait S] [--shot FILE]: restart the guest and wait for it. --hard does not ask the guest.
cmd_reboot() {
  local hard=0 limit=90 shot="$VM_DIR/watchdog.png" old
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --hard) hard=1; shift ;;
      --wait) has_value "$@"; [[ "$2" =~ ^[0-9]+$ ]] || die "--wait takes seconds"; limit="$2"; shift 2 ;;
      --shot) has_value "$@"; shot="$2"; shift 2 ;;
      *) die "reboot: unknown option $1" ;;
    esac
  done
  running || die "VM is not running (/vm up)"
  same_net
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
# so a restore puts the running machine back as it was, without a boot. Names start with a letter:
# qemu-img matches a number against snapshot ids first.
snap_arg() {
  [[ "${1:-}" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "usage: $2 NAME (a lowercase letter, then letters, digits, hyphens)"
  [[ -f "$DISK" ]] || die "no disk (run setup)"
}
snap_rows() { qemu-img snapshot -U -l "$DISK" | awk 'NR>2'; }   # ID TAG SIZE UNIT DATE TIME CLOCK
snap_exists() { snap_rows | awk -v n="$1" '$2 == n {found=1} END {exit !found}'; }
snap_has_memory() { snap_rows | awk -v n="$1" '$2 == n && $3 != "0" {found=1} END {exit !found}'; }
# Monitor commands that print only when they fail.
hmp_quiet() { local out; out="$(qmp hmp "$@")" || exit 1; [[ -z "$out" ]] || die "$out"; }

# A name is never reused: replacing a checkpoint would delete it before the new one exists,
# and the model would be able to destroy the one the human keeps. /vm forget frees a name.
cmd_snapshot() {
  [[ $# -eq 1 ]] || die "usage: snapshot NAME"
  snap_arg "$1" snapshot
  ! snap_exists "$1" || die "snapshot $1 exists: /vm forget $1 first, or pick another name"
  if running; then
    same_net
    # Flush first: when the memory cannot be loaded later, the disk part has to stand on its own.
    ssh_base sync >/dev/null 2>&1 || true
    hmp_quiet savevm "$1"
    echo "snapshot $1 saved (disk and memory)"
  else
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
      --wait) has_value "$@"; [[ "$2" =~ ^[0-9]+$ ]] || die "--wait takes seconds"; limit="$2"; shift 2 ;;
      --shot) has_value "$@"; shot="$2"; shift 2 ;;
      *) die "restore: unknown option $1" ;;
    esac
  done
  snap_exists "$name" || die "no snapshot '$name' (/vm snapshots)"
  if ! running; then
    qemu-img snapshot -a "$name" "$DISK"
    echo "disk restored to $name; /vm up boots it"
    return 0
  fi
  same_net
  if snap_has_memory "$name"; then
    why="$(qmp hmp loadvm "$name" 2>&1)" || true
    if [[ -z "$why" ]]; then
      await_guest "" "$limit" "$shot"
      ssh_base "sudo date -u -s @$(date +%s)" >/dev/null 2>&1 || true   # the guest woke up with the snapshot's clock
      echo "restored $name: disk and memory are back at the snapshot"
      return 0
    fi
    # Memory only loads into a machine built like the one it was saved from (memory size, devices, acceleration).
    echo "the memory of $name did not load (${why//$'\n'/ }): rolling the disk back and booting instead"
  fi
  # Disk only: stop without asking the guest (its disk is discarded anyway), roll back, boot as before.
  again=(--net "$(booted 2)" --mem "$(booted 3)" --cpus "$(booted 4)" --image "$(booted 6)")
  if [[ "$(booted 5)" == 1 ]]; then again+=(--display); fi
  stop_now
  qemu-img snapshot -a "$name" "$DISK"
  cmd_up "${again[@]}" >/dev/null
  await_guest "" "$limit" "$shot"
  echo "restored $name: the disk is back at the snapshot and the guest was booted again"
}

cmd_snapshots() {
  [[ -f "$DISK" ]] || die "no disk (run setup)"
  snap_rows | awk '{printf "%-24s %-11s %s %s\n", $2, ($3 == "0" ? "disk only" : $3" "$4), $5, $6} END {if (!NR) print "(no snapshots)"}'
  echo "disk file on the host: $(du -h "$DISK" | cut -f1)"
}

cmd_forget() {
  [[ $# -eq 1 ]] || die "usage: forget NAME"
  snap_arg "$1" forget
  snap_exists "$1" || die "no snapshot '$1' (/vm snapshots)"
  if running; then hmp_quiet delvm "$1"; else qemu-img snapshot -d "$1" "$DISK"; fi
  echo "snapshot $1 deleted"
}

cmd_ssh_hint() {
  echo "ssh -i $KEY -p $(booted 1 || echo "$SSH_PORT") -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $VM_USER@127.0.0.1"
}

case "${1:-status}" in
  setup) shift; cmd_setup "$@" ;;
  up) shift; cmd_up "$@" ;;
  wait) shift; cmd_wait "$@" ;;
  status) shift; no_options "$@"; cmd_status ;;
  down) shift; no_options "$@"; cmd_down ;;
  reset) shift; cmd_reset "$@" ;;
  exec-b64) shift; cmd_exec_b64 "$@" ;;
  provision) shift; cmd_provision "$@" ;;
  screenshot|type-b64|key) [[ $# -eq 2 ]] || die "usage: $1 ARG"; qmp "$@" ;;
  click) shift; cmd_click "$@" ;;
  reboot) shift; cmd_reboot "$@" ;;
  snapshot) shift; cmd_snapshot "$@" ;;
  restore) shift; cmd_restore "$@" ;;
  snapshots) shift; no_options "$@"; cmd_snapshots ;;
  forget) shift; cmd_forget "$@" ;;
  ssh) shift; if [[ $# -gt 0 ]]; then ssh_base "$@"; else cmd_ssh_hint; fi ;;
  *) die "usage: sandbox-vm.sh [--name NAME] [--want-net none|full] setup|up [--net none|full] [--mem MB] [--cpus N] [--disk SIZE] [--image ubuntu|debian] [--display] [--wait [s]]|wait [s]|status|down|reset [--image ubuntu|debian]|ssh [cmd]|provision RECIPE|exec-b64 T CWD CMD [NET]|screenshot FILE|type-b64 TEXT|key COMBO|click X Y [BUTTON]|reboot [--hard] [--wait S] [--shot FILE]|snapshot NAME|restore NAME [--wait S] [--shot FILE]|snapshots|forget NAME" ;;
esac
