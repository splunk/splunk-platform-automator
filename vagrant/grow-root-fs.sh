#!/bin/sh
set -u
log() { echo "spa-grow-root: $*"; }

ROOT_SRC=$(findmnt -n -o SOURCE /)
FSTYPE=$(findmnt -n -o FSTYPE /)
# Do not resolve mapper paths to /dev/dm-N: lvs treats that as a VG name.
TYPE=$(lsblk -ndo TYPE "$ROOT_SRC" | awk '{print $1}')
is_lvm=0
if [ "$TYPE" = "lvm" ]; then
  is_lvm=1
fi

if [ "$is_lvm" -eq 1 ]; then
  PART=$(pvs --noheadings -o pv_name | awk '{print $1}' | head -1)
else
  PART="$ROOT_SRC"
fi
if [ -z "$PART" ]; then
  log "could not find the partition to grow"
  exit 1
fi

DISK_NAME=$(lsblk -ndo PKNAME "$PART" | awk '{print $1}')
PART_NAME=$(lsblk -ndo NAME "$PART" | awk '{print $1}')
if [ -z "$DISK_NAME" ]; then
  PARTNUM=""
else
  PARTNUM=${PART_NAME#"$DISK_NAME"}
  PARTNUM=${PARTNUM#p}
fi
DISK_DEV="/dev/${DISK_NAME}"

if ! command -v growpart >/dev/null 2>&1; then
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y cloud-utils-growpart || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y cloud-utils-growpart || true
  elif command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y
    apt-get install -y cloud-guest-utils || true
  fi
fi

if [ -n "$PARTNUM" ]; then
  if command -v growpart >/dev/null 2>&1; then
    growpart "$DISK_DEV" "$PARTNUM" || log "growpart: already grown or no-op"
  elif command -v parted >/dev/null 2>&1; then
    parted -s "$DISK_DEV" resizepart "$PARTNUM" 100% || log "parted: already grown or no-op"
  else
    log "neither growpart nor parted available"
    exit 1
  fi
else
  log "no partition number for $PART; skip partition grow"
fi

if [ "$is_lvm" -eq 1 ]; then
  pvresize "$PART" || true
  lvextend -l +100%FREE "$ROOT_SRC" || true
fi

case "$FSTYPE" in
  xfs)
    xfs_growfs /
    ;;
  ext4|ext3|ext2)
    resize2fs "$ROOT_SRC"
    ;;
  *)
    log "unsupported fstype $FSTYPE"
    exit 1
    ;;
esac

log "df after grow:"
df -h /
