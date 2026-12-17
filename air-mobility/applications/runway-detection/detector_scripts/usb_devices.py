# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Generates a JSON overlay for USB camera devices to be used by camera-capture and control-adapter.

import json
import os
from pathlib import Path
import re
import stat
import sys


def camera_overlay(directory=Path('/dev')):
    devices = []
    groups = set()
    for path in directory.glob('video*'):
        if not re.fullmatch(r'video(?:0|[1-9][0-9]{0,3})', path.name) or path.is_symlink():
            continue
        try:
            details = path.stat()
        except OSError:
            continue
        # Only pass actual V4L2 character devices, not symlinks or unrelated nodes.
        if not stat.S_ISCHR(details.st_mode) or os.major(details.st_rdev) != 81:
            continue
        devices.append(f'/dev/{path.name}')
        groups.add(str(details.st_gid))
    devices.sort(key=lambda name: int(name.removeprefix('/dev/video')))
    if not devices:
        return {}
    return {'services': {
        service: {'devices': [f'{device}:{device}:{access}' for device in devices],
                  'group_add': sorted(groups, key=int)}
        for service, access in (('dlsps', 'rw'), ('control-adapter', 'r'), ('camera-capture', 'rw'))
    }}


if __name__ == '__main__':
    json.dump(camera_overlay(), sys.stdout)