import json
import os
import time
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "8765"))
lock = threading.Lock()
STALE = 4  # seconds


def make_mannequins(mode):
    if mode == '1v1':
        return [
            {'x': -10, 'z': 0, 'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},
            {'x': 10,  'z': 0, 'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},
        ]
    return [
        {'x': 30, 'z': 28,  'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},  # A
        {'x': 0,  'z': -38, 'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},  # B
        {'x': 2,  'z': 0,   'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},  # Мид
        {'x': -6, 'z': -20, 'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},  # Дворец
        {'x': 22, 'z': 10,  'y': 0, 'hp': 100, 'alive': True, 'respawnAt': 0},  # Рампа
    ]


def make_room(mode):
    return {
        'mode': mode,
        'players': {},
        'events': [],
        'next': 1,
        'mannequins': make_mannequins(mode),
    }


rooms = {'1v1': make_room('1v1'), 'ffa': make_room('ffa')}


def get_room(mode):
    return rooms.get(mode, rooms['ffa'])


def cleanup(room):
    now = time.time()
    for pid, p in list(room['players'].items()):
        if now - p.get('t', 0) > STALE:
            del room['players'][pid]
    for m in room['mannequins']:
        if (not m['alive']) and now >= m.get('respawnAt', 0):
            m['alive'] = True
            m['hp'] = 100
    if len(room['events']) > 200:
        room['events'] = room['events'][-200:]


class Handler(SimpleHTTPRequestHandler):
    def _send_json(self, obj, code=200):
        data = json.dumps(obj).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length) if length else b'{}'
        try:
            return json.loads(body.decode('utf-8'))
        except Exception:
            return {}

    def _apply_update(self, data, room):
        pid = str(data.get('id', ''))
        with lock:
            players = room['players']
            if pid in players:
                p = players[pid]
                p['x'] = float(data.get('x', p['x']))
                p['y'] = float(data.get('y', p['y']))
                p['z'] = float(data.get('z', p['z']))
                p['face'] = float(data.get('face', p['face']))
                p['pitch'] = float(data.get('pitch', p.get('pitch', 0)))
                p['moving'] = bool(data.get('moving', False))
                p['name'] = str(data.get('name', p.get('name', 'Игрок')))[:20]
                p['hp'] = int(data.get('hp', p.get('hp', 100)))
                p['dead'] = bool(data.get('dead', p.get('dead', False)))
                p['t'] = time.time()

            actions = data.get('actions') or []
            if data.get('action'):
                actions.append(data['action'])
            for action in actions:
                if not action or pid not in players:
                    continue
                atype = str(action.get('type', ''))
                if atype == 'hitMannequin':
                    idx = int(action.get('index', -1))
                    dmg = int(action.get('damage', 0))
                    ms = room['mannequins']
                    if 0 <= idx < len(ms) and ms[idx]['alive']:
                        ms[idx]['hp'] = max(0, ms[idx]['hp'] - dmg)
                        if ms[idx]['hp'] <= 0:
                            ms[idx]['alive'] = False
                            ms[idx]['respawnAt'] = time.time() + 5
                            ev = {'eid': room['next'], 'from': pid, 'type': 'mannequinKill',
                                  'killerName': str(action.get('killerName', 'Игрок'))[:20],
                                  'victimName': 'Манекен'}
                            room['next'] += 1
                            room['events'].append(ev)
                else:
                    ev = {'eid': room['next'], 'from': pid, 'type': atype}
                    for k in ('x','y','z','vx','vy','vz','target','damage','killerName','victimName'):
                        if k in action:
                            ev[k] = action[k]
                    room['next'] += 1
                    room['events'].append(ev)

            since = int(data.get('since', 0))
            cleanup(room)
            others = {k: v for k, v in players.items() if k != pid}
            new_events = [e for e in room['events'] if e['eid'] > since and e.get('from') != pid][-60:]
            last_eid = room['events'][-1]['eid'] if room['events'] else since
        return {'players': others, 'events': new_events,
                'lastEvent': last_eid, 'mannequins': room['mannequins']}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/':
            self.send_response(302)
            self.send_header('Location', '/index.html')
            self.end_headers()
            return
        if path == '/state':
            qs = parse_qs(urlparse(self.path).query)
            since = int(qs.get('since', ['0'])[0])
            me = qs.get('id', [''])[0]
            room = get_room(qs.get('mode', ['ffa'])[0])
            with lock:
                cleanup(room)
                new_events = [e for e in room['events'] if e['eid'] > since][-60:]
                last_eid = room['events'][-1]['eid'] if room['events'] else since
                others = {k: v for k, v in room['players'].items() if k != me}
                self._send_json({'players': others, 'now': time.time(),
                                 'events': new_events, 'lastEvent': last_eid,
                                 'mannequins': room['mannequins'], 'mode': room['mode']})
            return
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()
        mode = '1v1' if str(data.get('mode', '')) == '1v1' else 'ffa'
        room = get_room(mode)

        if path == '/join':
            name = str(data.get('name', 'Игрок'))[:20] or 'Игрок'
            key = str(data.get('key', ''))[:40]
            pid = str(int(time.time() * 1000)) + str(os.getpid())[-3:]
            spawns = (
                [(0, -14), (0, 14)] if mode == '1v1' else
                [(-36, 22), (38, 10), (30, 28), (0, -38),
                 (-20, 4), (-16, 24), (-4, -40), (-4, 40),
                 (2, 0), (22, 10), (-6, -20), (28, 12)]
            )
            with lock:
                cleanup(room)
                if key:
                    for old_id in [k for k, p in room['players'].items() if p.get('key') == key]:
                        del room['players'][old_id]
                if mode == '1v1' and len(room['players']) >= 2:
                    self._send_json({'error': 'full', 'mode': mode})
                    return
                # выбираем спавн подальше от остальных игроков
                best, best_d = spawns[0], -1
                for sp in spawns:
                    d = min([(sp[0]-p['x'])**2 + (sp[1]-p['z'])**2
                             for p in room['players'].values()] or [10**9])
                    if d > best_d:
                        best_d, best = d, sp
                sx, sz = best
                import math
                room['players'][pid] = {
                    'x': sx, 'y': 0, 'z': sz,
                    'face': math.atan2(-sx, -sz), 'pitch': 0,
                    'name': name, 'key': key, 't': time.time(), 'moving': False,
                    'hp': 100, 'dead': False, 'score': 0
                }
            self._send_json({'id': pid, 'x': sx, 'z': sz, 'mode': mode})
            return

        if path == '/pos':
            self._apply_update(data, room)
            self._send_json({'ok': True})
            return

        if path == '/update':
            result = self._apply_update(data, room)
            self._send_json(result)
            return

        if path == '/leave':
            pid = str(data.get('id', ''))
            with lock:
                rooms['1v1']['players'].pop(pid, None)
                rooms['ffa']['players'].pop(pid, None)
            self._send_json({'ok': True})
            return

        self._send_json({'error': 'not found'}, 404)

    def log_message(self, format, *args):
        try:
            msg = str(args[0]) if args else ''
            if '/update' in msg or '/state' in msg or '/pos' in msg:
                return
        except Exception:
            pass
        try:
            super().log_message(format, *args)
        except Exception:
            pass


if __name__ == '__main__':
    server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    print(f'Server running on http://localhost:{PORT}')
    server.serve_forever()
