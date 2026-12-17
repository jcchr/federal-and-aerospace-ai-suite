#!/usr/bin/env bash
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Shared host prerequisites for the runway detection application.
# Pass --detector to install accelerator drivers when Intel hardware is detected.
# Safe to re-run: installed components are detected and skipped.
set -Eeuo pipefail

NPU_DRIVER_VERSION=1.39.1
NPU_DRIVER_BUILD=1.39.1.20261119-44517102376
declare -A NPU_DRIVER_SHA256=(
  [24.04]=884a461b152281f259cd6759a8ae17a77968712b939543607360ec562d4741fc
  [26.04]=8003e3edc70ba5e4015df3c526a263fc950ee451d05d10c32813debad8957e96
)
GPU_PACKAGES=(libze-intel-gpu1 libze1 intel-opencl-icd clinfo)
GPU_OPTIONAL_PACKAGES=(intel-metrics-discovery intel-gsc)

WORK_DIR=
trap '[[ -z $WORK_DIR ]] || rm -rf "$WORK_DIR"' EXIT

info() { printf '[prereq] %s\n' "$*"; }
warn() { printf '[prereq] WARNING: %s\n' "$*" >&2; }
fail() { printf '[prereq] ERROR: %s\n' "$*" >&2; exit 1; }

as_root() {
  if [[ $EUID -eq 0 ]]; then
    "$@"
  else
    sudo --preserve-env=http_proxy,https_proxy,no_proxy,HTTP_PROXY,HTTPS_PROXY,NO_PROXY "$@"
  fi
}

installed() { [[ $(dpkg-query -W -f='${Status}' "$1" 2>/dev/null) == "install ok installed" ]]; }

APT_UPDATED=
apt_install() {
  local missing=() package
  for package in "$@"; do installed "$package" || missing+=("$package"); done
  ((${#missing[@]})) || return 0
  if [[ -z $APT_UPDATED ]]; then as_root apt-get update; APT_UPDATED=1; fi
  info "Installing ${missing[*]}"
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
}

ensure_group_switch() {
  if command -v sg >/dev/null; then return; fi
  if [[ $VERSION_ID == 24.04 ]]; then
    apt_install login
  else
    apt_install util-linux-extra
  fi
  command -v sg >/dev/null || fail "cannot refresh Docker group membership: sg is unavailable"
}

# Matches an Intel PCI device whose class code starts with $1 (e.g. 0x03 display, 0x1200 NPU).
has_intel_pci() {
  local device
  for device in /sys/bus/pci/devices/*; do
    [[ -r $device/vendor && -r $device/class ]] || continue
    [[ $(<"$device/vendor") == 0x8086 && $(<"$device/class") == "$1"* ]] && return 0
  done
  return 1
}

is_wsl() {
  grep -qi microsoft /proc/sys/kernel/osrelease
}

has_intel_opencl_gpu() {
  command -v clinfo >/dev/null && clinfo -l | awk '
    /^Platform #[0-9]+:/ { intel = /Intel\(R\) OpenCL Graphics/ }
    intel && /Device #[0-9]+:/ { found = 1 }
    END { exit !found }
  '
}

has_wsl_intel_gpu() {
  [[ -c /dev/dxg ]] && has_intel_opencl_gpu
}

ensure_group() {
  local group=$1 user=${SUDO_USER:-$USER}
  getent group "$group" >/dev/null || return 0
  id -nG "$user" | tr ' ' '\n' | grep -qx "$group" && return 0
  info "Adding $user to the $group group"
  as_root usermod -aG "$group" "$user"
  RELOGIN=1
}

INTEL_PPA_ADDED=
ensure_intel_ppa() {
  # Ubuntu 24.04 ships an old compute runtime / Level Zero loader; Intel documents this PPA for client GPUs and NPUs.
  [[ $VERSION_ID == 24.04 && -z $INTEL_PPA_ADDED ]] || return 0
  if ! grep -rqs kobuk-team/intel-graphics /etc/apt/sources.list.d/; then
    apt_install software-properties-common
    info "Adding ppa:kobuk-team/intel-graphics"
    as_root add-apt-repository -y ppa:kobuk-team/intel-graphics
    APT_UPDATED=
  fi
  INTEL_PPA_ADDED=1
}

check_os() {
  [[ -r /etc/os-release ]] || fail "cannot identify the operating system"
  # shellcheck source=/dev/null
  . /etc/os-release
  [[ $ID == ubuntu ]] || fail "Ubuntu 24.04 or 26.04 is required (found $ID $VERSION_ID)"
  [[ $VERSION_ID == 24.04 || $VERSION_ID == 26.04 ]] || warn "only Ubuntu 24.04 and 26.04 are validated (found $VERSION_ID)"
  [[ $(uname -m) == x86_64 ]] || fail "x86_64 is required (found $(uname -m))"
  if [[ $EUID -ne 0 ]] && ! command -v sudo >/dev/null; then fail "sudo is required to install packages"; fi
}

install_docker() {
  if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    info "Docker $(docker version --format '{{.Client.Version}}' 2>/dev/null || echo '?') with Compose $(docker compose version --short) found"
  else
    info "Installing Docker Engine and Compose plugin from download.docker.com"
    apt_install ca-certificates curl
    as_root install -m 0755 -d /etc/apt/keyrings
    as_root curl -fsSL --retry 3 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    as_root chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" |
      as_root tee /etc/apt/sources.list.d/docker.list >/dev/null
    APT_UPDATED=
    apt_install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  fi
  if ! docker info >/dev/null 2>&1 && command -v systemctl >/dev/null && ! systemctl is-active --quiet docker; then
    info "Starting the Docker service"
    as_root systemctl enable --now docker || fail "could not start the Docker service; start dockerd and re-run 'make prereq'"
  fi
  ensure_group docker
}

install_gpu() {
  if is_wsl; then
    if has_wsl_intel_gpu; then
      info "Intel GPU detected through WSL OpenCL"
    else
      warn "Could not verify an Intel GPU through WSL OpenCL; check /dev/dxg and clinfo"
    fi
    return
  fi
  if ! has_intel_pci 0x03; then
    info "No Intel GPU detected; skipping the GPU driver"
    return
  fi
  info "Intel GPU detected"
  if installed intel-opencl-icd && { installed libze-intel-gpu1 || installed intel-level-zero-gpu; }; then
    info "Intel GPU compute runtime already installed"
  else
    ensure_intel_ppa
    apt_install "${GPU_PACKAGES[@]}"
    local package
    for package in "${GPU_OPTIONAL_PACKAGES[@]}"; do
      if LC_ALL=C apt-cache policy "$package" | awk '$1 == "Candidate:" && $2 != "(none)" { found = 1 } END { exit !found }'; then
        apt_install "$package"
      else
        warn "Optional GPU package $package is unavailable; skipping"
      fi
    done
  fi
  ensure_group render
  ensure_group video
  compgen -G '/dev/dri/renderD*' >/dev/null ||
    warn "no /dev/dri/renderD* node: the i915/xe kernel driver is not loaded; update the kernel (linux-generic-hwe) or reboot, otherwise use DEVICE=CPU"
}

install_npu() {
  if ! has_intel_pci 0x1200; then
    info "No Intel NPU detected; skipping the NPU driver"
    return
  fi
  info "Intel NPU detected"
  local wanted="${NPU_DRIVER_BUILD}~ubuntu${VERSION_ID}" current
  current=$(dpkg-query -W -f='${Version}' intel-level-zero-npu 2>/dev/null || true)
  if [[ -n $current ]] && installed intel-fw-npu && installed intel-driver-compiler-npu &&
     dpkg --compare-versions "$current" ge "$wanted"; then
    info "Intel NPU driver $current already installed"
  else
    local sha=${NPU_DRIVER_SHA256[$VERSION_ID]:-}
    [[ -n $sha ]] || fail "no Intel NPU driver package for Ubuntu $VERSION_ID; install it manually from https://github.com/intel/linux-npu-driver/releases"
    ensure_intel_ppa
    apt_install libze1 libtbb12 curl ca-certificates
    local archive="linux-npu-driver-v${NPU_DRIVER_BUILD}-ubuntu${VERSION_ID//./}.tar.gz"
    WORK_DIR=$(mktemp -d)
    local work=$WORK_DIR
    info "Downloading Intel NPU driver v${NPU_DRIVER_VERSION}"
    curl -fL --retry 3 -o "$work/$archive" \
      "https://github.com/intel/linux-npu-driver/releases/download/v${NPU_DRIVER_VERSION}/${archive}"
    echo "$sha  $work/$archive" | sha256sum -c --quiet - || fail "Intel NPU driver checksum mismatch"
    tar -xzf "$work/$archive" -C "$work"
    as_root dpkg --purge --force-remove-reinstreq intel-driver-compiler-npu intel-fw-npu intel-level-zero-npu intel-level-zero-npu-dbgsym >/dev/null 2>&1 || true
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$work"/*.deb
    # Reload the kernel driver so it picks up the new firmware.
    if lsmod | grep -q '^intel_vpu'; then
      as_root modprobe -r intel_vpu && as_root modprobe intel_vpu || warn "could not reload intel_vpu; reboot to load the new NPU firmware"
    else
      as_root modprobe intel_vpu || true
    fi
  fi
  ensure_group render
  compgen -G '/dev/accel/accel*' >/dev/null ||
    warn "no /dev/accel/accel* node: the intel_vpu kernel driver is not loaded; Linux 6.6+ is required (reboot may be needed), otherwise use DEVICE=CPU"
}

check_docker_access() {
  if docker info >/dev/null 2>&1; then return; fi
  if ! id -nG | tr ' ' '\n' | grep -qx docker &&
     id -nG "$(id -un)" | tr ' ' '\n' | grep -qx docker; then
    ensure_group_switch
  fi
  if bash "$(dirname -- "${BASH_SOURCE[0]}")/docker.sh" info >/dev/null; then return; fi
  fail "cannot reach the Docker daemon as $USER; check 'bash detector_scripts/docker.sh info'"
}

main() {
  local detector=false
  case ${1:-} in
    "") ;;
    --detector) detector=true ;;
    *) fail "Usage: $0 [--detector]" ;;
  esac

  check_os
  apt_install ca-certificates curl python3
  install_docker
  if [[ $detector == true ]]; then
    install_gpu
    install_npu
  fi
  [[ -z ${RELOGIN:-} ]] || info "Group membership updated; application Docker commands will refresh access when needed"
  check_docker_access
  info "Host prerequisites satisfied"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
