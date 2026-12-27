import json
import os
import time
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "8765"))
players = {}
events = []  # {id, type, ...}
next_event_id = 1
lock = threading.Lock()
STALE = 4  # seconds

def make_mannequins():
    return [
        {'x':0,  'z':-22, 'y':0, 'hp':100, 'alive':True, 'respawnAt':0},
        {'x':0,  'z':22,  'y':0, 'hp':100, 'alive':True, 'respawnAt':0},
        {'x':-22,'z':0,   'y':0, 'hp':100, 'alive':True, 'respawnAt':0},
        {'x':22, 'z':0,   'y':0, 'hp':100, 'alive':True, 'respawnAt':0},
        {'x':0,  'z':0,   'y':2, 'hp':100, 'alive':True, 'respawnAt':0},
    ]

mannequins = make_mannequins()
gameMode = '1v1'


def cleanup():
    global events
    now = time.time()
    dead = [pid for pid, p in players.items() if now - p.get('t', 0) > STALE]
    for pid in dead:
        del players[pid]
    # respawn mannequins
    for m in mannequins:
        if (not m['alive']) and now >= m.get('respawnAt', 0):
            m['alive'] = True
            m['hp'] = 100
    # keep recent events only
    if len(events) > 200:
        events = events[-200:]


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

    def _apply_update(self, data):
        global next_event_id
        pid = str(data.get('id', ''))
        with lock:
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
                    if 0 <= idx < len(mannequins) and mannequins[idx]['alive']:
                        mannequins[idx]['hp'] = max(0, mannequins[idx]['hp'] - dmg)
                        if mannequins[idx]['hp'] <= 0:
                            mannequins[idx]['alive'] = False
                            mannequins[idx]['respawnAt'] = time.time() + 5
                            ev = {'eid': next_event_id, 'from': pid, 'type': 'mannequinKill',
                                  'killerName': str(action.get('killerName', 'Игрок'))[:20],
                                  'victimName': 'Манекен'}
                            next_event_id += 1
                            events.append(ev)
                else:
                    ev = {'eid': next_event_id, 'from': pid, 'type': atype}
                    for k in ('x','y','z','vx','vy','vz','target','damage','killerName','victimName'):
                        if k in action:
                            ev[k] = action[k]
                    next_event_id += 1
                    events.append(ev)

            since = int(data.get('since', 0))
            cleanup()
            others = {k: v for k, v in players.items() if k != pid}
            new_events = [e for e in events if e['eid'] > since and e.get('from') != pid][-60:]
            last_eid = events[-1]['eid'] if events else since
        return {'players': others, 'events': new_events,
                'lastEvent': last_eid, 'mannequins': mannequins}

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
            with lock:
                cleanup()
                new_events = [e for e in events if e['eid'] > since][-60:]
                last_eid = events[-1]['eid'] if events else since
                others = {k: v for k, v in players.items() if k != me}
                self._send_json({'players': others, 'now': time.time(),
                                 'events': new_events, 'lastEvent': last_eid,
                                 'mannequins': mannequins})
            return
        return super().do_GET()

    def do_POST(self):
        global next_event_id
        path = urlparse(self.path).path
        data = self._read_json()

        if path == '/join':
            global gameMode
            name = str(data.get('name', 'Игрок'))[:20] or 'Игрок'
            key = str(data.get('key', ''))[:40]
            req_mode = str(data.get('mode', '1v1'))
            pid = str(int(time.time() * 1000)) + str(os.getpid())[-3:]
            spawns = [(0, -10), (0, 10), (-10, 0), (10, 0), (-10, -10), (10, 10)]
            with lock:
                # удаляем старую запись того же клиента (иначе появляются «клоны»)
                if key:
                    for old_id in [k for k, p in players.items() if p.get('key') == key]:
                        del players[old_id]
                if not players:
                    gameMode = 'ffa' if req_mode == 'ffa' else '1v1'
                if gameMode == '1v1' and len(players) >= 2:
                    self._send_json({'error': 'full', 'mode': gameMode})
                    return
                n = len(players)
                sx, sz = spawns[n % len(spawns)]
                players[pid] = {
                    'x': sx, 'y': 0, 'z': sz, 'face': 0, 'pitch': 0,
                    'name': name, 'key': key, 't': time.time(), 'moving': False,
                    'hp': 100, 'dead': False, 'score': 0
                }
            self._send_json({'id': pid, 'x': sx, 'z': sz, 'mode': gameMode})
            return

        if path == '/pos':
            self._apply_update(data)
            self._send_json({'ok': True})
            return

        if path == '/update':
            result = self._apply_update(data)
            self._send_json(result)
            return

        if path == '/leave':
            pid = str(data.get('id', ''))
            with lock:
                players.pop(pid, None)
            self._send_json({'ok': True})
            return

        self._send_json({'error': 'not found'}, 404)

    def log_message(self, format, *args):
        try:
            msg = str(args[0]) if args else ''
            if '/update' in msg or '/state' in msg:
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
