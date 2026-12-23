"""Private, synthetic rehearsal only. No access to Walkie accounts or field data."""
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).parent
DB = Path(os.environ.get("REHEARSAL_DB", ROOT / "sessions.sqlite3"))
GROUP_START_WINDOW = 24 * 3600
GROUP_ANSWER_WINDOW = 48 * 3600
GROUP_DELIVERY_GRACE = 48 * 3600


def initialize():
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS blocks (phase TEXT PRIMARY KEY, remaining TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS invitations (token TEXT PRIMARY KEY, owner TEXT, role TEXT)")
        # Old UNIQUE(owner,role,action,value) discarded A → B → A. SQLite table
        # constraints require a rebuild. Preserve rowids to break timestamp ties.
        columns = [row[1] for row in db.execute("PRAGMA table_info(events)")]
        legacy = columns and "event_id" not in columns
        if legacy:
            db.execute("ALTER TABLE events RENAME TO events_legacy")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            owner TEXT, role TEXT, action TEXT, value TEXT, at INTEGER, event_id TEXT,
            UNIQUE(owner,role,event_id))""")
        if legacy:
            db.execute("""INSERT INTO events(rowid,owner,role,action,value,at)
                          SELECT rowid,owner,role,action,value,at FROM events_legacy""")
            db.execute("DROP TABLE events_legacy")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS once_per_value
                      ON events(owner,role,action,value) WHERE action NOT IN ('vote','select')""")


def assign(db, phase, options):
    # Caller holds BEGIN IMMEDIATE. Consume one slot only on the first assignment.
    row = db.execute("SELECT remaining FROM blocks WHERE phase=?", (phase,)).fetchone()
    remaining = json.loads(row[0]) if row else []
    if not remaining:
        remaining = list(options)
    chosen = secrets.choice(remaining)
    remaining.remove(chosen)
    db.execute("INSERT OR REPLACE INTO blocks VALUES(?,?)",(phase,json.dumps(remaining)))
    return chosen


def require(ok):
    if not ok:
        raise ValueError("Invalid transition")


class EventConflict(ValueError):
    """A delivery ID was reused for a different action or choice."""


def offer_gate(s, now):
    # R1/R2 have no approved survey deadline. For this rehearsal only an
    # explicit response (including 'unknown') closes the observation.
    solo = s['kind'] == 'solo'
    earliest = s['end'] if solo else s['assigned'] + max(
        GROUP_START_WINDOW, GROUP_ANSWER_WINDOW) + GROUP_DELIVERY_GRACE
    if not s['finished']:
        return earliest, 'finish'
    if now < earliest:
        return earliest, 'window'
    if solo and s['survey'] is None:
        return earliest, 'survey'
    if not solo and s.get('free_access_used_at') is None:
        return earliest, 'share'
    return earliest, None


def record_choice(db, s, key, role, action, value, now, event_id):
    require(s['kind'] == 'group' and value in [str(i) for i in range(s['count'])])
    require(action == 'vote' or role == 'owner')
    if event_id is not None:
        require(re.fullmatch('[0-9A-Za-z._:-]{1,128}', event_id))
        existing = db.execute("""SELECT action,value FROM events
                               WHERE owner=? AND role=? AND event_id=?""",
                              (key, role, event_id)).fetchone()
        if existing:
            if existing != (action, value):
                raise EventConflict("Conflicting event ID")
            return  # A late retry must not roll back a newer decision.
    require(not s['started'])
    previous = s['choice'] if action == 'select' else s['votes'].get(role)
    if event_id is None and previous == int(value):
        return  # Older clients can only identify consecutive duplicates.
    if action == 'select':
        s['choice'] = int(value)
    else:
        s['votes'][role] = int(value)
    db.execute("INSERT INTO events(owner,role,action,value,at,event_id) VALUES(?,?,?,?,?,?)",
               (key, role, action, value, now, event_id or secrets.token_hex(16)))


def process(token, body, now):
    require(re.fullmatch('[a-f0-9]{32}',token))
    action = body['action']
    value = body.get('value','')
    key = hashlib.sha256(token.encode()).hexdigest()
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        role = 'owner'
        invite = db.execute("SELECT owner,role FROM invitations WHERE token=?", (key,)).fetchone()
        if invite:
            key, role = invite
        row = db.execute("SELECT payload FROM sessions WHERE key=?", (key,)).fetchone()
        if not row:
            require(action in ('solo','group') and role == 'owner' and body.get('consent') == 'yes')
            start, end = int(body['start']),int(body['end'])
            require(now-90 <= start < end <= now+7*86400)
            require(body['area'] in ('0','1') and body['method'] in ('maps','lists','other')
                    and body['motive'] in ('0','1','2'))
            solo = action == 'solo'
            require(solo or end <= now+86400)
            arm = assign(db,action,'ABC' if solo else 'ABCD')
            links = {}
            for person in (['survey'] if solo else ['friend1','friend2']):
                link = secrets.token_hex(16)
                links[person] = link
                db.execute("INSERT INTO invitations VALUES(?,?,?)",
                           (hashlib.sha256(link.encode()).hexdigest(),key,person))
            s = dict(kind=action, arm=arm, start=start, end=end, assigned=now, sample='qa',
                     area=int(body['area']), motive=int(body['motive']), method=body['method'],
                     links=links, count=(0 if arm=='A' else 1) if solo else (1 if arm in 'AB' else 3),
                     answers={}, votes={}, choice=None, started=False, finished=False,
                     survey=None, offer=None, clicked=False, consent='qa-v1')
        else:
            s = json.loads(row[0])
        solo = s['kind'] == 'solo'
        owner = role == 'owner'
        friend = role.startswith('friend')
        # Access by a friend token is the only observable sharing evidence in
        # this synthetic service. Link creation alone does not count.
        if not solo and s.get('free_access_used_at') is None:
            first = db.execute("""SELECT MIN(at) FROM events WHERE owner=?
                                  AND role IN ('friend1','friend2')
                                  AND action IN ('open','answer','vote')""", (key,)).fetchone()[0]
            if first is not None or (friend and action in ('open','answer','vote')):
                s['free_access_used_at'] = first if first is not None else now
                db.execute("INSERT OR IGNORE INTO events(owner,role,action,value,at) VALUES(?,?,?,?,?)",
                           (key, 'owner', 'free_access_used', '', s['free_access_used_at']))
        event_action = action
        if action in ('solo','group'):
            require(owner and action == s['kind'])
        elif action == 'survey':
            require(solo and now >= s['end'] and value in ('yes','no','unknown'))
            minutes = body.get('minutes','')
            require(minutes=='' or (minutes.isdigit() and int(minutes)<=1440))
            places = body.get('places','')
            require(isinstance(places,str) and len(places)<=250)
            response = dict(answer=value, minutes=minutes, places=places if value=='yes' else '')
            require(s['survey'] in (None,response))
            s['survey'] = response
        elif action == 'answer':
            require(friend and now < s['assigned']+GROUP_ANSWER_WINDOW and value in ('yes','no'))
            require(s['answers'].get(role,value)==value)
            s['answers'][role] = value
        elif action in ('vote','select'):
            record_choice(db, s, key, role, action, value, now, body.get('event_id'))
        elif action == 'start':
            require(owner and s['count'] and (solo or s['choice'] is not None))
            s['started'] = True
        elif action == 'finish':
            require(owner and s['started'])
            s['finished'] = True
        elif action == 'next':
            require(owner and s['finished'])
            if offer_gate(s, now)[1]:
                event_action = 'next_early'
            elif 'offer_assigned_at' not in s:
                # Keep the original value for legacy sessions. A valid new request
                # is still needed before the previous price becomes visible.
                if not s['offer']:
                    phase = ('R3' if solo else 'G2.intent') + '.' + s['arm']
                    options = ['99','199'] if solo else ['subscription','once']
                    s['offer'] = assign(db, phase, options)
                s['offer_assigned_at'] = now
        elif action == 'intent':
            require(owner and s['offer'] is not None and 'offer_assigned_at' in s
                    and not offer_gate(s, now)[1])
            s['clicked'] = True
        else:
            require(action in ('read','open','card','details','notice') and not value)
            require(owner or action in ('read','open'))
        db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?)",(key,json.dumps(s)))
        if action not in ('vote','select'):
            db.execute("INSERT OR IGNORE INTO events(owner,role,action,value,at) VALUES(?,?,?,?,?)",
                       (key,role,event_action,value,now))
        if not owner:
            return dict(role=role, ready=now>=s['end'], interactive=s['arm'] in 'BD',
                        done=s['survey'] is not None if solo else role in s['answers'],
                        count=0 if solo else s['count'], area=s['area'], end=s['end'],
                        started=s['started'], vote=s['votes'].get(role))
        earliest, blocker = offer_gate(s, now)
        return {**s, 'ready':now>=s['end'], 'offer_at':earliest,
                'offer_ready':blocker is None, 'offer_blocker':blocker,
                'offer':s['offer'] if blocker is None and 'offer_assigned_at' in s else None}


class Handler(BaseHTTPRequestHandler):
    def send(self,status,data,mime='application/json'):
        self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        assets = {'/':('index.html','text/html'),'/study.js':('study.js','text/javascript'),'/study.css':('study.css','text/css')}
        if self.path not in assets:
            return self.send(404,b'{}')
        name,kind = assets[self.path]
        self.send(200,(ROOT/name).read_bytes(),kind)

    def do_POST(self):
        try:
            require(self.path=='/session' and self.headers.get_content_type()=='application/json')
            n = int(self.headers['Content-Length'])
            require(0<n<=4096)
            data = json.loads(self.rfile.read(n))
            require(isinstance(data,dict) and all(isinstance(v,str) for v in data.values()))
            response = process(self.headers.get('X-Session',''),data,int(time.time()))
            self.send(200,json.dumps(response).encode())
        except EventConflict:
            self.log_error('Conflicting delivery ID for a rehearsal decision')
            self.send(409,b'{"error":"event_conflict"}')
        except (ValueError,TypeError,KeyError,OverflowError):
            self.send(400,b'{}')


if __name__ == '__main__':
    os.umask(0o077)
    initialize()
    ThreadingHTTPServer((os.getenv('BIND','127.0.0.1'),8766),Handler).serve_forever()
