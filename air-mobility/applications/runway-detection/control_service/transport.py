# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""HTTP boundaries shared by the two small services."""

import json
from pathlib import Path, PurePosixPath

from aiohttp import ClientError, ClientTimeout, web


MAX_JSON = 1_048_576
MAX_IMAGE = 32 * 1_048_576


@web.middleware
async def boundary(request, handler):
    try:
        origin = request.headers.get("Origin")
        if origin and origin != f"{request.scheme}://{request.host}":
            raise web.HTTPForbidden(text="Cross-origin access is not allowed")
        return await handler(request)
    except (ValueError, TypeError, json.JSONDecodeError):
        return web.json_response({"error": "Invalid request"}, status=400)
    except KeyError:
        return web.json_response({"error": "Not found"}, status=404)
    except (ClientError, TimeoutError):
        return web.json_response({"error": "Upstream service unavailable"}, status=503)
    except web.HTTPException as error:
        return web.json_response({"error": error.reason}, status=error.status)


async def remote_json(session, method, url, body=None):
    async with session.request(method, url, json=body,
                               allow_redirects=False, timeout=ClientTimeout(total=30)) as response:
        if response.status >= 400:
            if response.status == 404:
                raise KeyError("Upstream resource")
            if response.status == 400:
                raise web.HTTPBadRequest()
            if response.status == 409:
                raise web.HTTPConflict()
            raise web.HTTPBadGateway()
        content = bytearray()
        async for chunk in response.content.iter_chunked(65_536):
            content.extend(chunk)
            if len(content) > MAX_JSON:
                raise web.HTTPBadGateway()
        return json.loads(content)


def image_path(root, value):
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or ".." in path.parts or "\\" in value or
            any(ord(char) < 32 for char in value) or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}):
        raise ValueError("Invalid image path")
    root = Path(root).resolve()
    candidate = (root / path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Image path escapes root")
    if not candidate.is_file():
        raise KeyError(value)
    if candidate.stat().st_size > MAX_IMAGE:
        raise ValueError("Image too large")
    return candidate