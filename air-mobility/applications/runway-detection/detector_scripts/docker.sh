#!/usr/bin/env bash
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Run Docker with refreshed group membership when the current session is stale.
set -Eeuo pipefail

if ! id -nG | tr ' ' '\n' | grep -qx docker &&
   id -nG "$(id -un)" | tr ' ' '\n' | grep -qx docker &&
   ! docker info >/dev/null 2>&1 && command -v sg >/dev/null; then
  command='exec docker'
  for argument in "$@"; do
    command+=" '${argument//\'/\'\\\'\'}'"
  done
  exec sg docker -c "$command"
fi

exec docker "$@"