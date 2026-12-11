#!/usr/bin/env python3
"""Iris job tracker: a local page to search every job Iris applied to, skipped or looked at.

    python3 tracker/server.py [--port 8767] [--open]

It answers on 127.0.0.1 only, reads Iris's files without changing them, and keeps its index in the cache folder
(see build_index.py). The index is rebuilt in the background, at low priority, when Iris's files have changed and
someone is using the page, so a running Iris is not slowed down.
"""
import argparse, json, os, subprocess, sys, threading, time, urllib.parse, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_index  # noqa: E402
import search  # noqa: E402

STATIC = os.path.join(HERE, 'static')
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
         '.svg': 'image/svg+xml', '.ico': 'image/x-icon'}
REFRESH_AFTER = 180  # seconds between rebuilds while Iris keeps changing its files
DB_LOCK = threading.Lock()  # one search at a time on the shared connection


class Index:
    def __init__(self, path, args):
        self.path, self.args = path, args
        self.lock = threading.Lock()
        self.building = False
        self.last_error = ''
        self.last_build = 0
        self.built_signature = None
        self.db, self.db_mtime = None, None

    def signature(self):
        iris = self.args.iris or build_index.default_iris_dir()
        parts = []
        for p in [os.path.join(iris, 'iris-applications.json'), os.path.join(iris, 'iris-postings.jsonl'),
                  self.args.emails or build_index.default_emails(), self.args.resumes or build_index.default_resumes_dir()] + \
                (self.args.extra if self.args.extra is not None else build_index.default_extra()):
            try:
                st = os.stat(p)
                parts.append((p, st.st_mtime, st.st_size))
            except OSError:
                parts.append((p, None, None))
        newest = 0
        try:
            with os.scandir(os.path.join(iris, 'iris-sessions')) as it:
                for e in it:
                    if e.name.endswith('.json'):
                        newest = max(newest, e.stat().st_mtime)
        except OSError:
            pass
        parts.append(('sessions', newest))
        return tuple(parts)

    def rebuild(self, wait=False):
        with self.lock:
            if self.building:
                return False
            self.building = True
        sig = self.signature()

        def run():
            cmd = [sys.executable, os.path.join(HERE, 'build_index.py'), '--out', self.path, '--nice']
            if self.args.iris:
                cmd += ['--iris', self.args.iris]
            if self.args.resumes:
                cmd += ['--resumes', self.args.resumes]
            if self.args.emails:
                cmd += ['--emails', self.args.emails]
            if self.args.extra is not None:
                cmd += ['--extra'] + self.args.extra
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                self.last_error = '' if p.returncode == 0 else (p.stderr or p.stdout)[-2000:]
                if p.returncode == 0:
                    self.built_signature = sig
                print(time.strftime('%H:%M:%S'), (p.stdout or p.stderr).strip()[-300:], flush=True)
            except Exception as e:  # keep serving the old index
                self.last_error = str(e)
            finally:
                self.last_build = time.time()
                self.building = False

        t = threading.Thread(target=run, daemon=True)
        t.start()
        if wait:
            t.join()
        return True

    def maybe_refresh(self):
        if self.building or time.time() - self.last_build < REFRESH_AFTER:
            return
        if self.built_signature is None or self.signature() != self.built_signature:
            self.rebuild()

    def connect(self):
        if not os.path.exists(self.path):
            return None
        m = os.path.getmtime(self.path)
        if self.db is None or m != self.db_mtime:
            self.db, self.db_mtime = search.connect(self.path), m
        return self.db


class Handler(BaseHTTPRequestHandler):
    index = None
    port = 0
    server_version = 'IrisTracker/1'

    def log_message(self, fmt, *a):
        pass

    def _host_ok(self):
        # only this machine's own page may ask (stops other sites reaching it through DNS tricks)
        host = (self.headers.get('Host') or '').lower()
        return host in ('127.0.0.1:%d' % self.port, 'localhost:%d' % self.port)

    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if ctype.startswith('text/html'):
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {'error': 'forbidden'})
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == '/' or u.path == '/index.html':
            return self._static('index.html')
        if u.path.startswith('/static/'):
            return self._static(u.path[len('/static/'):])
        if u.path.startswith('/api/'):
            self.index.maybe_refresh()
            db = self.index.connect()
            if u.path == '/api/status':
                st = {'building': self.index.building, 'error': self.index.last_error, 'index': self.index.path,
                      'gmail_user': os.environ.get('IRIS_TRACKER_GMAIL_USER', '')}
                if db:
                    st.update(search.status(db))
                return self._send(200, st)
            if not db:
                return self._send(503, {'error': 'The index is being built for the first time. Try again in a minute.',
                                        'building': True})
            try:
                DB_LOCK.acquire()
                if u.path == '/api/search':
                    filters = {k: q.get(k) for k in ('status', 'site', 'days', 'postings')}
                    r = search.search(db, q.get('q', ''), filters, limit=min(int(q.get('limit') or 150), 500))
                    r['building'] = self.index.building
                    return self._send(200, r)
                if u.path == '/api/job':
                    d = search.job_detail(db, q.get('id', ''))
                    return self._send(200 if d else 404, d or {'error': 'no such job'})
            except Exception as e:
                return self._send(500, {'error': str(e)})
            finally:
                DB_LOCK.release()
        return self._send(404, {'error': 'not found'})

    def do_POST(self):
        # a custom header means another site's page cannot send these
        if not self._host_ok() or self.headers.get('X-Tracker') != '1':
            return self._send(403, {'error': 'forbidden'})
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == '/api/refresh':
            return self._send(200, {'started': self.index.rebuild(), 'building': True})
        if u.path == '/api/reveal':
            db = self.index.connect()
            with DB_LOCK:
                d = search.job_detail(db, q.get('id', '')) if db else None
            path = (d or {}).get('resume') or ''
            if not path or not os.path.isfile(path):
                return self._send(404, {'error': 'no resume file for this job'})
            if sys.platform == 'darwin':
                subprocess.Popen(['open', '-R', path])
            elif os.name == 'nt':
                subprocess.Popen(['explorer', '/select,', path])
            else:
                subprocess.Popen(['xdg-open', os.path.dirname(path)])
            return self._send(200, {'shown': path})
        return self._send(404, {'error': 'not found'})

    def _static(self, name):
        path = os.path.normpath(os.path.join(STATIC, name))
        if not path.startswith(STATIC + os.sep) or not os.path.isfile(path):
            return self._send(404, {'error': 'not found'})
        with open(path, 'rb') as f:
            self._send(200, f.read(), TYPES.get(os.path.splitext(path)[1], 'application/octet-stream'))


def main():
    ap = argparse.ArgumentParser(description='Search every job Iris applied to (a local page).')
    ap.add_argument('--port', type=int, default=int(os.environ.get('IRIS_TRACKER_PORT') or 8767))
    ap.add_argument('--index', default=os.path.join(build_index.default_cache_dir(), 'index.db'))
    ap.add_argument('--iris', default=None)
    ap.add_argument('--resumes', default=None)
    ap.add_argument('--emails', default=None)
    ap.add_argument('--extra', nargs='*', default=None)
    ap.add_argument('--open', action='store_true', help='open the page in the browser')
    a = ap.parse_args()
    idx = Index(a.index, a)
    Handler.index, Handler.port = idx, a.port
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), Handler)
    url = 'http://localhost:%d/' % a.port
    print('Iris job tracker on', url, '— index', a.index, flush=True)
    idx.rebuild()  # always start from fresh data; the old index answers meanwhile
    if a.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
