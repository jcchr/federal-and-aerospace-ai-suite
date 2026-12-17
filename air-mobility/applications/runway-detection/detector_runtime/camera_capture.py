# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Captures video from USB cameras using FFmpeg and streams it over HTTP to DLSPS.

import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from contracts import PipelineConfig, identifier


START_TIMEOUT = 12


def command(config):
    formats = {'mjpeg': 'mjpeg', 'raw': 'yuyv422', 'yuyv': 'yuyv422', 'nv12': 'nv12'}
    args = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-f', 'video4linux2',
            '-input_format', formats[config.usb_format], '-video_size', config.usb_resolution,
            '-framerate', config.usb_framerate, '-i', config.usb_device, '-an']
    if config.usb_format == 'mjpeg':
        args += ['-c:v', 'copy']
    else:
        args += ['-c:v', 'mjpeg', '-pix_fmt', 'yuvj420p', '-q:v', '3']
    return args + ['-f', 'matroska', '-cluster_time_limit', '250', '-flush_packets', '1', 'pipe:1']


class CaptureServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, Handler)
        self.lock = threading.Lock()
        self.sessions = {}

    def reserve(self, run_id, config):
        with self.lock:
            now = time.monotonic()
            self.sessions = {key: value for key, value in self.sessions.items()
                             if value.get('process') is not None or now - value['created'] < 60}
            if (run_id in self.sessions or len(self.sessions) >= 64 or
                    any(value['config'].usb_device == config.usb_device for value in self.sessions.values())):
                return False
            self.sessions[run_id] = {'config': config, 'created': now, 'process': None, 'claimed': False}
            return True

    def release(self, run_id):
        with self.lock:
            session = self.sessions.pop(run_id, None)
        process = session.get('process') if session else None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, format, *args):
        return

    def respond(self, status, payload, reason=None):
        data = json.dumps(payload).encode()
        self.send_response(status, reason)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def session_id(self, prefix):
        path = urlsplit(self.path).path
        if not path.startswith(prefix):
            raise ValueError('Invalid path')
        return identifier(path[len(prefix):])

    def do_POST(self):
        try:
            run_id = self.session_id('/sessions/')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('Invalid body')
            config = PipelineConfig.parse(json.loads(self.rfile.read(length)))
            device = Path(config.usb_device)
            if config.input_type != 'usb' or config.usb_backend != 'ffmpeg' or device.is_symlink() or not device.is_char_device():
                raise ValueError('Invalid capture')
        except (ValueError, TypeError, OSError):
            self.close_connection = True
            self.respond(400, {'error': 'Invalid capture request'})
            return
        self.respond(201 if self.server.reserve(run_id, config) else 409, {})

    def do_DELETE(self):
        try:
            run_id = self.session_id('/sessions/')
        except ValueError:
            self.respond(400, {})
            return
        self.server.release(run_id)
        self.respond(200, {})

    def do_GET(self):
        if self.path == '/health':
            self.respond(200, {'status': 'ok'})
            return
        try:
            run_id = self.session_id('/stream/')
        except ValueError:
            self.respond(404, {})
            return
        with self.server.lock:
            session = self.server.sessions.get(run_id)
            if not session or session['claimed']:
                session = None
            else:
                session['claimed'] = True
        if session is None:
            self.respond(404, {})
            return
        try:
            # Start capture only when the reserved stream is claimed.
            process = subprocess.Popen(command(session['config']), stdout=subprocess.PIPE)
            with self.server.lock:
                if self.server.sessions.get(run_id) is not session:
                    process.terminate()
                    process.wait(timeout=3)
                    return
                session['process'] = process
            # Delay streaming headers until startup succeeds so failures remain HTTP errors.
            ready, _, _ = select.select([process.stdout], [], [], START_TIMEOUT)
            if not ready:
                print('Camera capture timed out before producing frames', file=sys.stderr, flush=True)
                self.respond(504, {'error': 'Camera did not produce frames'}, 'Camera did not produce frames')
                return
            data = os.read(process.stdout.fileno(), 65536)
            if not data:
                print('Camera capture exited before producing frames', file=sys.stderr, flush=True)
                self.respond(502, {'error': 'Camera capture exited'}, 'Camera capture exited')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'video/x-matroska')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            self.wfile.write(data)
            self.wfile.flush()
            while True:
                ready, _, _ = select.select([process.stdout, self.connection], [], [], 1)
                if self.connection in ready and not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                    break
                if process.stdout in ready:
                    data = os.read(process.stdout.fileno(), 65536)
                    if not data:
                        break
                    self.wfile.write(data)
                    self.wfile.flush()
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            self.server.release(run_id)
            if session.get('process') and session['process'].stdout:
                session['process'].stdout.close()


if __name__ == '__main__':
    server = CaptureServer(('0.0.0.0', 8000))
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    finally:
        for session_id in list(server.sessions):
            server.release(session_id)
        server.server_close()