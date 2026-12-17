#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIR/../../detector_scripts/host_prereq.sh"

(
  calls=()
  check_os() { calls+=(os); }
  apt_install() { [[ $* == 'ca-certificates curl python3' ]]; calls+=(packages); }
  install_docker() { calls+=(docker); }
  install_gpu() { calls+=(gpu); }
  install_npu() { calls+=(npu); }
  check_docker_access() { calls+=(access); }
  info() { :; }
  unset RELOGIN
  main
  [[ ${calls[*]} == 'os packages docker access' ]]
)

(
  calls=()
  check_os() { calls+=(os); }
  apt_install() { [[ $* == 'ca-certificates curl python3' ]]; calls+=(packages); }
  install_docker() { calls+=(docker); }
  install_gpu() { calls+=(gpu); }
  install_npu() { calls+=(npu); }
  check_docker_access() { calls+=(access); }
  info() { :; }
  unset RELOGIN
  main --detector
  [[ ${calls[*]} == 'os packages docker gpu npu access' ]]
)

(
  clinfo() { printf '%s\n' 'Platform #0: Intel(R) OpenCL Graphics' ' `-- Device #0: Intel(R) Graphics [0x7d41]'; }
  has_intel_opencl_gpu
  clinfo() { printf '%s\n' 'Platform #0: Intel(R) OpenCL Graphics' 'Platform #1: Other' ' `-- Device #0: Other GPU'; }
  if has_intel_opencl_gpu; then exit 1; fi
  clinfo() { printf '%s\n' 'Platform #0: Other' ' `-- Device #0: Other GPU'; }
  if has_intel_opencl_gpu; then exit 1; fi
  clinfo() { return 1; }
  if has_intel_opencl_gpu; then exit 1; fi
)

(
  is_wsl() { return 0; }
  has_wsl_intel_gpu() { return 0; }
  has_intel_pci() { echo 'unexpected PCI check' >&2; return 1; }
  output=$(install_gpu 2>&1)
  [[ $output == *'Intel GPU detected through WSL OpenCL'* ]]
  has_wsl_intel_gpu() { return 1; }
  output=$(install_gpu 2>&1)
  [[ $output == *'Could not verify an Intel GPU through WSL OpenCL'* ]]
)

(
  is_wsl() { return 1; }
  has_intel_pci() { [[ $1 == 0x03 ]]; }
  installed() { return 0; }
  ensure_group() { :; }
  compgen() { return 0; }
  output=$(install_gpu 2>&1)
  [[ $output == *'Intel GPU detected'* && $output == *'compute runtime already installed'* ]]
  has_intel_pci() { return 1; }
  output=$(install_gpu 2>&1)
  [[ $output == *'No Intel GPU detected'* ]]
)

(
  is_wsl() { return 1; }
  has_intel_pci() { [[ $1 == 0x03 ]]; }
  installed() { return 1; }
  ensure_intel_ppa() { :; }
  ensure_group() { :; }
  compgen() { return 0; }
  apt_install() { printf 'INSTALL: %s\n' "$*"; }
  apt-cache() { printf '  Candidate: (none)\n'; }
  output=$(install_gpu 2>&1)
  [[ $output == *'INSTALL: libze-intel-gpu1 libze1 intel-opencl-icd clinfo'* ]]
  [[ $output != *'INSTALL: intel-metrics-discovery'* && $output != *'INSTALL: intel-gsc'* ]]
  [[ $output == *'intel-metrics-discovery'* && $output == *'intel-gsc'* ]]
  apt-cache() { printf '  Candidate: 1.0\n'; }
  output=$(install_gpu 2>&1)
  [[ $output == *'INSTALL: intel-metrics-discovery'* && $output == *'INSTALL: intel-gsc'* ]]
  apt-cache() {
    if [[ $2 == intel-metrics-discovery ]]; then printf '  Candidate: 1.0\n'; else printf '  Candidate: (none)\n'; fi
  }
  output=$(install_gpu 2>&1)
  [[ $output == *'INSTALL: intel-metrics-discovery'* && $output != *'INSTALL: intel-gsc'* ]]
  [[ $output == *'Optional GPU package intel-gsc is unavailable'* ]]
)

(
  sg_available=false
  command() {
    if [[ $1 == -v && $2 == sg ]]; then [[ $sg_available == true ]]; else builtin command "$@"; fi
  }
  apt_install() { printf 'INSTALL: %s\n' "$*"; sg_available=true; }
  for version in 24.04 26.04; do
    VERSION_ID=$version
    sg_available=false
    output=$(ensure_group_switch)
    if [[ $version == 24.04 ]]; then
      [[ $output == *'INSTALL: login'* ]]
    else
      [[ $output == *'INSTALL: util-linux-extra'* ]]
    fi
  done
  sg_available=true
  [[ -z $(ensure_group_switch) ]]
)

(
  VERSION_ID=26.04
  sg_available=false
  installed_package=
  docker() { return 1; }
  id() {
    if [[ $1 == -un ]]; then printf 'tester\n';
    elif (($# == 1)); then printf 'tester\n';
    else printf 'tester docker\n'; fi
  }
  command() {
    if [[ $1 == -v && $2 == sg ]]; then [[ $sg_available == true ]]; else builtin command "$@"; fi
  }
  apt_install() { installed_package=$1; sg_available=true; }
  bash() { [[ $1 == */docker.sh && $2 == info && $sg_available == true ]]; }
  check_docker_access
  [[ $installed_package == util-linux-extra ]]
)

printf 'Host prerequisite GPU checks passed\n'