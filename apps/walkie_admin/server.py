"""Private, read-only browser console for the Walkie research pilot."""
import argparse
import json
import logging
import os
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from analytics_catalog import TABS, dashboard
from pilot_dashboard import pilot_dashboard, qa_dashboard
from route_metrics import load_route
from together_metrics import load_together
from walk_records import WalkSourceError, load_walks

ROOT = Path(__file__).resolve().parent
ASSETS = {
    '/': ('analytics.html', 'text/html; charset=utf-8'),
    '/analytics.css': ('analytics.css', 'text/css; charset=utf-8'),
    '/analytics.js': ('analytics.js', 'text/javascript; charset=utf-8'),
    '/journal': ('index.html', 'text/html; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/console.js': ('console.js', 'text/javascript; charset=utf-8'),
    '/route-template.csv': ('route_observations_template.csv', 'text/csv; charset=utf-8'),
}


class ConsoleHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, data_dir, **kwargs):
        self.data_dir = data_dir
        super().__init__(*args, **kwargs)

    def reply(self, status, content_type, payload):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, status, data):
        self.reply(status, 'application/json; charset=utf-8', json.dumps(data, ensure_ascii=False).encode())

    def do_GET(self):
        try:
            hostname = urlsplit('//' + self.headers.get('Host', '')).hostname
            request = urlsplit(self.path)
        except ValueError:
            return self.send_json(400, {'error': 'Некорректный адрес.'})
        if hostname not in {'localhost', '127.0.0.1', '::1'}:
            return self.send_json(403, {'error': 'Откройте консоль через локальный адрес туннеля.'})
        asset = ASSETS.get(request.path)
        if asset:
            filename, media = asset
            return self.reply(200, media, (ROOT / filename).read_bytes())
        q = parse_qs(request.query, keep_blank_values=True)
        try:
            if request.path == '/analytics/runs' and not q:
                return self.send_json(200, {'runs': []})
            if request.path == '/analytics/dashboard':
                tab, = q.get('tab', ['project'])
                sample, = q.get('sample', ['field'])
                if tab not in TABS or sample not in {'field','pilot'} or set(q) - {'tab','sample'}:
                    raise ValueError
                if sample == 'pilot':
                    source = self.data_dir / 'pilot' / 'walkie_207.csv'
                    return self.send_json(200, pilot_dashboard(tab, source) if source.exists() else qa_dashboard(tab))
                return self.send_json(200, dashboard(tab))
            if request.path == '/api/walks':
                page = int(q.get('page', ['1'])[0])
                status = q.get('status', ['all'])[0]
                cohort = q.get('cohort', ['participants'])[0]
                if not 1 <= page <= 1000000 or status not in {'all','in_progress','completed','not_completed'} or cohort not in {'participants','internal','all'}:
                    raise ValueError
                result = load_walks(page, status=status, cohort=cohort)
            elif request.path == '/api/route':
                result = {'cards': load_route(self.data_dir)}
            elif request.path == '/api/together':
                if q:
                    raise ValueError
                result = {'cards': load_together(self.data_dir)}
            else:
                return self.send_json(404, {'error': 'Страница не найдена.'})
        except WalkSourceError:
            return self.send_json(503, {'error': 'Нет связи с базой прогулок. Проверьте подключение и повторите запрос.'})
        except (ValueError, OverflowError):
            return self.send_json(400, {'error': 'Проверьте параметры запроса или формат загруженных данных.'})
        except Exception:
            logging.exception('Research data unavailable for %s', request.path)
            return self.send_json(503, {'error': 'Источник данных недоступен. Проверьте журнал консоли.'})
        result['read_at'] = datetime.now(timezone.utc).isoformat()
        return self.send_json(200, result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', type=Path, default=Path(os.environ.get('WALKIE_ADMIN_DATA_DIR', Path.home() / '.walkie-admin')))
    parser.add_argument('--container', action='store_true', help='listen inside a container with a loopback-only published port')
    options = parser.parse_args()
    handler = partial(ConsoleHandler, data_dir=options.data_dir.expanduser())
    with ThreadingHTTPServer(('0.0.0.0' if options.container else '127.0.0.1', options.port), handler) as httpd:
        print(f'Walkie console: http://127.0.0.1:{options.port}', flush=True)
        httpd.serve_forever()
