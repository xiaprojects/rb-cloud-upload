#!/usr/bin/env python3
"""
Stdlib-only mock of the RB-Cloud endpoints rb_cloud_sync.py talks to, plus the local
Stratux /setEMS. It follows the contract in CLAUDE.md ("Sync protocol") and the
behaviour of rb-cloud-php (api/upload_and_extract.php, api/upload_audio.php,
api/latest_file.php, api/lib/audio.php). It is a test double, not the real server:
when the two disagree, rb-cloud-php wins and this file must be fixed.

Run alone for manual testing:
    python3 mock_cloud.py --port 8765 --storage /path/to/scratch
then point the uploader at  -u http://127.0.0.1:8765  -e http://127.0.0.1:8765/setEMS
"""

import argparse
import io
import json
import os
import re
import threading
import zipfile
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

AUDIO_NAME = re.compile(
    r'^(?:(?:vrin|vrout)_(\d{8})(\d{6})|radio_(\d{8})_(\d{6})_\d{1,10})\.wav$')
AUDIO_PREFIXES = ('vrin', 'vrout', 'radio')


class MockCloud:
    """State and fault injection. Tests flip the `fail_*` attributes between runs."""

    def __init__(self, storage: Path):
        self.storage = Path(storage)
        self.flight_dir = self.storage / 'flight'
        self.audio_dir = self.storage / 'audio'
        self.flight_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.ems_posts = []          # every JSON body POSTed to /setEMS
        self.audio_write_order = []  # names in the order upload_audio wrote them
        self.audio_zip_count = 0     # upload_audio.php calls received
        self.flight_uploads = []     # zip names received by upload_and_extract.php
        self.fail_audio_upload_at = None   # 1-based upload_audio call that returns HTTP 500
        self.fail_audio_after_writes = 0   # files written in the failing call before the 500
        self.fail_latest_prefixes = set()  # latest_file.php returns HTTP 500 for these

    # ---- helpers -------------------------------------------------------------------------
    def latest_audio(self, prefix):
        names = [p.name for p in self.audio_dir.glob(f'{prefix}_*.wav')]
        if not names:
            return None
        return max(names, key=lambda n: n[len(prefix) + 1:])


def make_handler(cloud: MockCloud):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep test output clean
            pass

        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self, qs):
            if not qs.get('Authorization', [''])[0] or not qs.get('deviceId', [''])[0]:
                self._json(403, {'success': False, 'error': 'missing Authorization/deviceId'})
                return False
            return True

        def _multipart_file(self):
            length = int(self.headers.get('Content-Length', 0))
            raw = self.rfile.read(length)
            msg = BytesParser(policy=HTTP).parsebytes(
                b'Content-Type: ' + self.headers['Content-Type'].encode() + b'\r\n\r\n' + raw)
            fields, upload = {}, None
            for part in msg.iter_parts():
                name = part.get_param('name', header='content-disposition')
                if name == 'file':
                    upload = part.get_payload(decode=True)
                else:
                    fields[name] = part.get_content().strip()
            return fields, upload

        # ---- GET -------------------------------------------------------------------------
        def do_GET(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path.endswith('/list_files.php'):
                if not self._authorized(qs):
                    return
                files = [{'name': p.name, 'size': p.stat().st_size,
                          'modified': int(p.stat().st_mtime)}
                         for p in sorted(cloud.flight_dir.iterdir())]
                return self._json(200, files)
            if url.path.endswith('/latest_file.php'):
                if not self._authorized(qs):
                    return
                prefix = qs.get('prefix', [''])[0]
                if qs.get('filetype', [''])[0] != 'audio' or prefix not in AUDIO_PREFIXES:
                    return self._json(400, {'error': 'bad filetype/prefix'})
                if prefix in cloud.fail_latest_prefixes:
                    return self._json(500, {'error': 'injected failure'})
                name = cloud.latest_audio(prefix)
                if name is None:
                    return self._json(200, {'file': None, 'size': 0, 'modified': 0,
                                            'deleted': False})
                st = (cloud.audio_dir / name).stat()
                return self._json(200, {'file': name, 'size': st.st_size,
                                        'modified': int(st.st_mtime), 'deleted': False})
            self._json(404, {'error': 'not found'})

        # ---- POST ------------------------------------------------------------------------
        def do_POST(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path.endswith('/setEMS'):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                with cloud.lock:
                    cloud.ems_posts.append(json.loads(body or b'{}'))
                return self._json(200, {'ok': True})
            if url.path.endswith('/upload_and_extract.php'):
                if not self._authorized(qs):
                    return
                fields, data = self._multipart_file()
                if data is None or fields.get('deviceId') != qs['deviceId'][0]:
                    return self._json(400, {'success': False, 'error': 'missing file/deviceId'})
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    names = [n for n in zf.namelist() if n.endswith(('.sqlite', '.sqlite3'))]
                    for n in names:
                        (cloud.flight_dir / os.path.basename(n)).write_bytes(zf.read(n))
                cloud.flight_uploads.append(len(names))
                return self._json(200, {'success': True, 'message': 'ok',
                                        'files_extracted': len(names)})
            if url.path.endswith('/upload_audio.php'):
                if not self._authorized(qs):
                    return
                fields, data = self._multipart_file()
                if data is None or fields.get('deviceId') != qs['deviceId'][0]:
                    return self._json(400, {'success': False, 'error': 'missing file/deviceId'})
                with cloud.lock:
                    cloud.audio_zip_count += 1
                    failing = cloud.audio_zip_count == cloud.fail_audio_upload_at
                written, skipped, rejected = [], [], []
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    for info in zf.infolist():  # archive order = oldest first
                        name = os.path.basename(info.filename)
                        if failing and len(written) >= cloud.fail_audio_after_writes:
                            return self._json(500, {'success': False, 'error': 'injected I/O',
                                                    'written': written, 'skipped': skipped,
                                                    'rejected': rejected})
                        content = zf.read(info)
                        if not AUDIO_NAME.match(name):
                            rejected.append({'file': name, 'reason': 'invalid name'})
                        elif not content:
                            rejected.append({'file': name, 'reason': 'empty'})
                        elif content[:4] != b'RIFF' or content[8:12] != b'WAVE':
                            rejected.append({'file': name, 'reason': 'not a WAV'})
                        elif (cloud.audio_dir / name).exists():
                            skipped.append(name)
                        else:
                            (cloud.audio_dir / name).write_bytes(content)
                            written.append(name)
                            cloud.audio_write_order.append(name)
                if failing:
                    return self._json(500, {'success': False, 'error': 'injected I/O',
                                            'written': written, 'skipped': skipped,
                                            'rejected': rejected})
                return self._json(200, {'success': True, 'written': written,
                                        'skipped': skipped, 'rejected': rejected})
            self._json(404, {'error': 'not found'})

    return Handler


def start(storage: Path, port: int = 0):
    """Start the mock in a daemon thread. Returns (cloud, server, base_url)."""
    cloud = MockCloud(storage)
    server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(cloud))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return cloud, server, f'http://127.0.0.1:{server.server_address[1]}'


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--storage', required=True, help='scratch folder for the "server" files')
    a = ap.parse_args()
    cloud = MockCloud(Path(a.storage))
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), make_handler(cloud))
    print(f'mock RB-Cloud on http://127.0.0.1:{a.port}  storage={a.storage}')
    srv.serve_forever()
