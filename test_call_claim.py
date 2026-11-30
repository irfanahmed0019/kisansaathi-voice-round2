"""Call-link tests: a signed link is single use and the claim survives a restart (persistent in the database). Synthetic key and a MOCK Vapi server: no real Vapi call is ever made."""
import os, sys, json, time, hmac, hashlib, subprocess, tempfile, urllib.request, urllib.error, socket
ok = 0
def check(c, m):
    global ok
    assert c, 'FAIL: ' + m; ok += 1; print('pass', m)
SECRET = 'test-call-secret'
_sc = None
if os.environ.get('DATABASE_URL'):  # Postgres run: everything, adapters included, lives in one throwaway schema; the default schema is never touched
    import psycopg
    _sc = 't_cc' + str(int(time.time())); _adm = psycopg.connect(os.environ['DATABASE_URL'], autocommit=True); _adm.execute('CREATE SCHEMA ' + _sc)
    os.environ['PGOPTIONS'] = '-c search_path=' + _sc; os.environ.pop('KS_PG_FRESH_SCHEMA', None)

import threading, http.server
MOCK = {'mode': 'ok', 'seen': []}
class MockVapi(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        MOCK.setdefault('gets', []).append({'path': self.path, 'auth': self.headers.get('Authorization')})
        out = {'id': 'c36937f5-e771-49f7-853b-65acca5f351e', 'maxDurationSeconds': 600 if MOCK['mode'] == 'badcap' else 120, 'silenceTimeoutSeconds': 20}
        if MOCK['mode'] == 'badsilence': out['silenceTimeoutSeconds'] = 30
        if MOCK['mode'] == 'asst500': self.send_response(500); self.end_headers(); return
        b = json.dumps(out).encode(); self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0)); body = self.rfile.read(n)
        MOCK['seen'].append({'path': self.path, 'auth': self.headers.get('Authorization'), 'body': json.loads(body or b'{}')})
        m = MOCK['mode']
        if m == 'err500': self.send_response(500); self.end_headers(); self.wfile.write(b'{}'); return
        if m == 'err400': self.send_response(400); self.end_headers(); self.wfile.write(b'{}'); return
        if m == 'err408': self.send_response(408); self.end_headers(); self.wfile.write(b'{}'); return
        if m == 'garbage': self.send_response(201); self.send_header('Content-Length', '3'); self.end_headers(); self.wfile.write(b'xyz'); return
        out = {'id': 'call-synth-%d' % len(MOCK['seen']), 'assistantId': 'c36937f5-e771-49f7-853b-65acca5f351e', 'transport': {'type': 'web', 'callUrl': 'https://synthetic.daily.co/room-%d' % len(MOCK['seen'])}}
        if m == 'nourl': out['transport'].pop('callUrl')
        if m == 'evilhost': out['transport']['callUrl'] = 'https://evil.example.com/room'
        if m == 'otherassistant': out['assistantId'] = 'someone-else'
        b = json.dumps(out).encode(); self.send_response(201); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
_ms = http.server.ThreadingHTTPServer(('127.0.0.1', 8139), MockVapi); threading.Thread(target=_ms.serve_forever, daemon=True).start()
def tok(offset, nonce=None): exp = str(int(time.time()) + offset); nonce = nonce or os.urandom(4).hex(); return exp + '.' + nonce + '.' + hmac.new(SECRET.encode(), ('call:' + exp + '.' + nonce).encode(), hashlib.sha256).hexdigest()[:32]
def start(port, db, cap='3'):
    env = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='x', DB_PATH=db, PORT=str(port), CALL_MAX=cap, CALL_SECRET=SECRET, VAPI_PRIVATE_KEY='sk-synthetic', KS_TEST_MODE='1', KS_VAPI_BASE='http://127.0.0.1:8139', FARMER_KEY_HASHES='')
    if os.environ.get('DATABASE_URL'): pass
    p = subprocess.Popen([sys.executable, 'adapter.py'], env=env)
    for _ in range(120):
        try: socket.create_connection(('localhost', port), timeout=0.5).close(); break
        except OSError: time.sleep(0.5)
    return p
def claim(port, t):
    r = urllib.request.Request(f'http://localhost:{port}/call/claim', json.dumps({'t': t}).encode(), {'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b'{}')
def page(port, t):
    try:
        with urllib.request.urlopen(f'http://localhost:{port}/call?t={t}') as x: return x.status
    except urllib.error.HTTPError as e: return e.code
def page_full(port, t):
    try:
        with urllib.request.urlopen(f'http://localhost:{port}/call?t={t}') as x: return x.status, x.headers.get('Content-Type', ''), x.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.headers.get('Content-Type', ''), e.read().decode()
db = tempfile.mktemp(); t1 = tok(300); t2 = tok(301); t3 = tok(302); t4 = tok(303)
p = start(8131, db)
try:
    check(page(8131, t1) == 200, 'unused signed link opens the call page')
    s, r = claim(8131, t1); check(s == 200 and r.get('webCallUrl', '').startswith('https://synthetic.daily.co/') and r.get('id') and 'key' not in r and 'sk-synthetic' not in json.dumps(r), 'first claim returns the join URL and id, never a key')
    seen = MOCK['seen']; check(len(seen) == 1 and seen[0]['path'] == '/call/web' and seen[0]['auth'] == 'Bearer sk-synthetic' and seen[0]['body'] == {'assistantId': 'c36937f5-e771-49f7-853b-65acca5f351e'}, 'the server sent exactly one create request: fixed assistant id, no overrides, no transient assistant, private key only in the server header')
    check(MOCK['gets'][0]['path'] == '/assistant/c36937f5-e771-49f7-853b-65acca5f351e' and MOCK['gets'][0]['auth'] == 'Bearer sk-synthetic', 'assistant limits are read first (120 s / 20 s check), read-only')
    check(b'sk-synthetic' not in urllib.request.urlopen('http://localhost:8131/dash/config').read() and 'sk-synthetic' not in open('adapter.py').read(), 'private key is not in any page response or in the source')
    check(claim(8131, t1)[0] == 403 and len(MOCK['seen']) == 1, 'second claim of the same link is refused and no second provider request is made')
    check(page(8131, t1) == 404, 'a claimed link no longer opens the page')
    s, ct, bd = page_full(8131, 'bad.token'); check(s == 404 and ct.startswith('text/html') and 'expired or is no longer available' in bd and '<!doctype html>' in bd and 'No call was started' not in bd, 'an invalid or used link gets a styled HTML 404 page with neutral wording (a used link may have started a call)')
    check(claim(8131, 'bad.token')[0] == 403 and claim(8131, tok(-5))[0] == 403, 'forged and expired links are refused')
finally: p.terminate(); p.wait()
p = start(8131, db)
try:
    check(claim(8131, t1)[0] == 403 and page(8131, t1) == 404, 'claim survives a server restart (no replay after restart)')
    check(claim(8131, t2)[0] == 200 and claim(8131, t3)[0] == 200, 'two more links claim')
    check(claim(8131, t4)[0] == 403, 'fourth claim in total is refused (cap of 3 holds across restarts)')
finally: p.terminate(); p.wait()
# draft-state: structured, language-neutral yes/no-draft state for the call page, driven end-to-end through the real tool path
def ds(port, t, c):
    try:
        with urllib.request.urlopen(f'http://localhost:{port}/call/draft-state?t={t}&call={c}') as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, {}
def vapi_tool_call(port, cid, tid, name, args):
    body = json.dumps({'message': {'type': 'tool-calls', 'call': {'id': cid, 'type': 'webCall'}, 'toolCallList': [{'id': tid, 'function': {'name': name, 'arguments': args}}]}}).encode()
    r = urllib.request.Request(f'http://localhost:{port}/vapi', body, {'Content-Type': 'application/json', 'X-Adapter-Token': 'x'})
    with urllib.request.urlopen(r) as x: return json.loads(x.read())
db = tempfile.mktemp(); p = start(8135, db)
try:
    dst = tok(300)
    check(ds(8135, 'bad.token', 'call-ds-1')[0] == 404, 'draft-state refuses a forged link')
    check(ds(8135, dst, '')[0] == 404, 'draft-state needs a call id')
    check(ds(8135, dst, 'call-ds-1') == (200, {'awaiting': False}), 'no draft yet: not awaiting')
    r = vapi_tool_call(8135, 'call-ds-1', 't1', 'record_entry', {'type': 'sale', 'item': 'onion', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900, 'utterance': 'I sold 50 kg onion for 900 rupees'})
    check('results' in r and 'result' in r['results'][0], 'record_entry returns a read-back')
    s, d = ds(8135, dst, 'call-ds-1'); check(s == 200 and d.get('awaiting') is True and d.get('kind') == 'txn', 'after record_entry the structured state is awaiting confirmation')
    r = vapi_tool_call(8135, 'call-ds-1', 't2', 'confirm_reply', {'utterance': 'yes'})
    check('results' in r, 'confirm_reply answers')
    check(ds(8135, dst, 'call-ds-1') == (200, {'awaiting': False}), 'after yes the draft is saved and nothing awaits')
    r = vapi_tool_call(8135, 'call-ds-2', 't3', 'record_entry', {'type': 'sale', 'utterance': 'I sold onions'})
    check('results' in r and 'result' in r['results'][0], 'an unclear amount gets a clarifying question')
    check(ds(8135, dst, 'call-ds-2') == (200, {'awaiting': False}), 'a clarifying question is NOT awaiting confirmation')
finally: p.terminate(); p.wait()
# provider failure modes: every one fails closed, returns no URL, and BURNS the link - one-attempt scope: the claim is never released, whatever the provider outcome; the attempt is durably logged (rejected vs unknown) for audit.
CERTAIN = ('badcap', 'badsilence', 'asst500', 'err400')
for i, mode in enumerate(['nourl', 'evilhost', 'otherassistant', 'err500', 'badcap', 'badsilence', 'asst500', 'err400', 'err408', 'garbage']):  # a fresh database per mode: the total cap of 3 would otherwise hide the fourth
    db2 = tempfile.mktemp()
    if _sc:
        import ledger_core as _L; _c = _L.connect(); _c.execute('DELETE FROM call_claims'); _c.commit()  # throwaway schema only
    p = start(8132, db2)
    try:
        MOCK['mode'] = mode; before = len(MOCK['seen']); tk = tok(400 + i); s, r = claim(8132, tk)
        check(s == 502 and 'webCallUrl' not in r and len(MOCK['seen']) == before + (0 if mode in ('badcap', 'badsilence', 'asst500') else 1), 'provider mode %s fails closed with 502 and no URL' % mode)
        if mode in ('nourl', 'evilhost', 'otherassistant', 'err500', 'garbage', 'err408'): check('outcome unknown' in r['error'] and 'Do not retry' in r['error'] and r.get('retry') is False, 'mode %s is reported as UNKNOWN outcome (a call may exist), not as safe, no retry' % mode)
        if mode == 'err400': check('no call was created' in r['error'] and r.get('retry') is False, 'a 4xx provider rejection is reported as known no-call, and still offers no retry')
        s2, r2 = claim(8132, tk)
        check(s2 == 403 and 'webCallUrl' not in r2 and len(MOCK['seen']) == before + (0 if mode in ('badcap', 'badsilence', 'asst500') else 1), 'one-attempt scope: %s failure burns the link - no second provider request, no retry' % mode)
        check(r2.get('error') == 'expired or used', 'the burned link tells the next tap it is used (%s)' % mode)
    finally: MOCK['mode'] = 'ok'; p.terminate(); p.wait()
MOCK['mode'] = 'ok'
# no private key configured: the route is off, nothing is sent to the provider
def start_nokey(port, db):
    env = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='x', DB_PATH=db, PORT=str(port), CALL_SECRET=SECRET, KS_TEST_MODE='1', KS_VAPI_BASE='http://127.0.0.1:8139', FARMER_KEY_HASHES='')
    env.pop('VAPI_PRIVATE_KEY', None); pr = subprocess.Popen([sys.executable, 'adapter.py'], env=env)
    for _ in range(120):
        try: socket.create_connection(('localhost', port), timeout=0.5).close(); break
        except OSError: time.sleep(0.5)
    return pr
before = len(MOCK['seen']); p = start_nokey(8133, tempfile.mktemp())
try: check(claim(8133, tok(500))[0] == 403 and page(8133, tok(501)) == 404 and len(MOCK['seen']) == before, 'no private key configured: page 404, claim 403, no provider request')
finally: p.terminate(); p.wait()
# the base-URL override works in test mode only
env = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='x', DB_PATH=tempfile.mktemp(), PORT='8134', CALL_SECRET=SECRET, VAPI_PRIVATE_KEY='sk-synthetic', KS_VAPI_BASE='http://127.0.0.1:8139', FARMER_KEY_HASHES='')
env.pop('KS_TEST_MODE', None); pr = subprocess.Popen([sys.executable, 'adapter.py'], env=env)
for _ in range(120):
    try: socket.create_connection(('localhost', 8134), timeout=0.5).close(); break
    except OSError: time.sleep(0.5)
before = len(MOCK['seen'])
try: s, r = claim(8134, tok(600)); check(len(MOCK['seen']) == before and s in (502, 403), 'outside test mode the provider base URL override is ignored (nothing reaches the mock)')
finally: pr.terminate(); pr.wait()
# operator-only mint: off by default, adapter-token only, minted link works exactly once and respects the cap
def post_mint(port, token=None, body=b'{}'):
    h = {'Content-Type': 'application/json'}
    if token: h['X-Adapter-Token'] = token
    r = urllib.request.Request(f'http://localhost:{port}/call/mint', body, h)
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b'{}')
def start_mint(port, db, mint, secret=SECRET, key='sk-synthetic'):
    if _sc:
        import ledger_core as _L2; _c2 = _L2.connect(); _c2.execute('DELETE FROM call_claims'); _c2.commit()  # throwaway schema only: fresh claim table per server
    env = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='admin-synth', DB_PATH=db, PORT=str(port), KS_TEST_MODE='1', KS_VAPI_BASE='http://127.0.0.1:8139', FARMER_KEY_HASHES='')
    for k, v in (('CALL_MINT', mint), ('CALL_SECRET', secret), ('VAPI_PRIVATE_KEY', key)):
        if v: env[k] = v
        else: env.pop(k, None)
    pr = subprocess.Popen([sys.executable, 'adapter.py'], env=env)
    for _ in range(120):
        try: socket.create_connection(('localhost', port), timeout=0.5).close(); break
        except OSError: time.sleep(0.5)
    return pr
MOCK['mode'] = 'ok'; nseen = len(MOCK['seen'])
p = start_mint(8135, tempfile.mktemp(), None)
try: check(post_mint(8135, 'admin-synth')[0] == 404, 'mint is off by default (CALL_MINT unset): 404 even for the operator')
finally: p.terminate(); p.wait()
for nm, kw in (('no secret', dict(secret='')), ('no private key', dict(key=''))):
    p = start_mint(8135, tempfile.mktemp(), '1', **kw)
    try: check(post_mint(8135, 'admin-synth')[0] == 404, 'mint refuses when the call route is not fully configured (%s)' % nm)
    finally: p.terminate(); p.wait()
p = start_mint(8135, tempfile.mktemp(), '1')
try:
    check(post_mint(8135)[0] == 401 and post_mint(8135, 'wrong')[0] == 401, 'mint without the operator token is refused (401)')
    s, r = post_mint(8135, 'admin-synth', b'{"ttl_seconds": 99999}'); check(s == 200 and r['expires_in'] == 900 and r['path'].startswith('/call?t=') and SECRET not in json.dumps(r), 'operator mint works, ttl is capped at 900 s, the signing secret is never returned')
    tk = r['path'].split('t=')[1]; check(page(8135, tk) == 200, 'minted link opens the page (no provider call yet)')
    check(len(MOCK['seen']) == nseen, 'minting and opening placed no provider request')
    s, c = claim(8135, tk); check(s == 200 and c.get('webCallUrl'), 'minted link claims once (mock provider)')
    check(claim(8135, tk)[0] == 403, 'minted link cannot be claimed twice')
    s3, r3 = post_mint(8135, 'admin-synth'); tk3 = r3['path'].split('t=')[1]; check(claim(8135, tk3)[0] == 403 and len(MOCK['seen']) == nseen + 1, 'DEFAULT cap is ONE claim in total: a second, freshly minted link is refused and no second provider request is made')
    s, r2 = post_mint(8135, 'admin-synth', b'{"ttl_seconds": 1}'); check(s == 200 and r2['expires_in'] == 60, 'ttl has a 60 s floor')
finally: p.terminate(); p.wait()
# operator-only read-only check: key and limits, no claim, no create
p = start_mint(8136, tempfile.mktemp(), None); nseen = len(MOCK['seen']); MOCK['mode'] = 'ok'
try:
    check(post_mint(8136)[0] == 401, 'check endpoint needs the operator token')
    import urllib.request as _u
    def pc(tok):
        r = _u.Request('http://localhost:8136/call/check', b'{}', {'X-Adapter-Token': tok})
        with _u.urlopen(r) as x: return x.status, json.loads(x.read())
    s, r = pc('admin-synth'); check(s == 200 and r['key_accepted'] is True and r['limits_ok'] is True and r['maxDurationSeconds'] == 120 and 'sk-synthetic' not in json.dumps(r), 'check reports key accepted and 120/20 without returning the key')
    MOCK['mode'] = 'badcap'; s, r = pc('admin-synth'); check(r['limits_ok'] is False and r['maxDurationSeconds'] == 600, 'check reports changed limits')
    MOCK['mode'] = 'ok'; check(len(MOCK['seen']) == nseen, 'check made no create request and spent no claim')
finally: p.terminate(); p.wait()
import threading
# default cap of one, concurrent: 8 distinct signed links raced on one server, exactly one provider create request
MOCK['mode'] = 'ok'; p = start_mint(8137, tempfile.mktemp(), None); n0 = len(MOCK['seen']); res = []
try:
    toks = [tok(700 + k) for k in range(8)]
    def go(k): res.append(claim(8137, toks[k])[0])
    ths = [threading.Thread(target=go, args=(k,)) for k in range(8)]; [x.start() for x in ths]; [x.join() for x in ths]
    check(sorted(res) == [200] + [403] * 7 and len(MOCK['seen']) == n0 + 1, 'default cap one: 8 concurrent links, exactly 1 claimed and exactly 1 provider create request')
finally: p.terminate(); p.wait()
# lifetime cap 4 with 3 claims already recorded (the live 26 Nov history): exactly ONE more claim may succeed, even if the env asks for more; history is kept, never reset
sys.path.insert(0, '.'); import ledger_core as _L4
_d4 = tempfile.mktemp(); _c4 = _L4.connect(_d4)
for _k in range(3): _L4.claim_call(_c4, 'prior-%d' % _k, 3, 'prior')
check(_c4.execute('SELECT COUNT(*) FROM call_claims').fetchone()[0] == 3, 'cap-4 setup: 3 prior claims seeded')
_c4.close(); p = start(8143, _d4, '9')
try:
    n0 = len(MOCK['seen']); MOCK['mode'] = 'ok'
    s_a = claim(8143, tok(900))[0]; s_b = claim(8143, tok(901))[0]; s_c = claim(8143, tok(902))[0]
    check((s_a, s_b, s_c) == (200, 403, 403) and len(MOCK['seen']) == n0 + 1, 'CALL_MAX=9 clamps to 4: with 3 prior claims exactly one more claim and one provider create request, then refused')
finally: p.terminate(); p.wait()
_c4 = _L4.connect(_d4); check(_c4.execute('SELECT COUNT(*) FROM call_claims').fetchone()[0] == 4, 'cap-4: history kept, 4 lifetime claims total')
# web-call credential: with VAPI_ORG_ID set the create request carries a short-lived PUBLIC JWT (not the raw key); the read-only assistant check still uses the key
import base64 as _b64j
_ORG = '11111111-2222-4333-8444-555555555555'; os.environ['VAPI_ORG_ID'] = _ORG
_dj = tempfile.mktemp(); p = start(8144, _dj, '1')
try:
    MOCK['mode'] = 'ok'; n0 = len(MOCK['seen']); g0 = len(MOCK.get('gets', []))
    s_j = claim(8144, tok(950))[0]
    check(s_j == 200 and len(MOCK['seen']) == n0 + 1, 'jwt variant: link still claims once and creates once')
    _rq = MOCK['seen'][-1]; _au = _rq['auth']; _tk = _au.split(' ', 1)[1]; _h, _p, _s = _tk.split('.')
    _dec = lambda x: json.loads(_b64j.urlsafe_b64decode(x + '=' * (-len(x) % 4)))
    check(_rq['path'] == '/call/web' and _rq['body'] == {'assistantId': 'c36937f5-e771-49f7-853b-65acca5f351e'}, 'jwt variant: POST /call/web with only assistantId')
    check(_au.startswith('Bearer ') and 'sk-synthetic' not in _au and _dec(_h) == {'alg': 'HS256', 'typ': 'JWT'}, 'jwt variant: bearer is an HS256 JWT, never the raw key')
    _good = _b64j.urlsafe_b64encode(hmac.new(b'sk-synthetic', (_h + '.' + _p).encode(), hashlib.sha256).digest()).rstrip(b'=').decode()
    check(hmac.compare_digest(_s, _good), 'jwt variant: signature verifies with the private key as secret')
    _c = _dec(_p)
    check(_c['orgId'] == _ORG and _c['token'] == {'tag': 'public', 'restrictions': {'allowedAssistantIds': ['c36937f5-e771-49f7-853b-65acca5f351e']}} and 0 < _c['exp'] - time.time() <= 300, 'jwt variant: orgId, public tag, one assistant, exp within 5 minutes')
    check(MOCK['gets'][-1]['auth'] == 'Bearer sk-synthetic' and len(MOCK['gets']) > g0, 'jwt variant: read-only assistant limit check still uses the key, not the JWT')
finally: p.terminate(); p.wait(); os.environ.pop('VAPI_ORG_ID', None)
# mock parser: currency and particle words must not leak into the item name, and real item words must survive
import rules_intent as _RI
def _it(u): return (_RI.parse_ml(u) or {}).get('extraction', {}).get('item')
check(_it('innu 20 kilo vazhakka 800 rupakku vittu') == 'vazhakka', 'item: Manglish "rupakku" is not part of the item')
check(_it('gubbi 300 rupaye ka beej kharida') == 'gubbi beej', 'item: Hindi particle "ka" dropped, other words kept')
check(_it('aaj 500 rupaye ka tamatar becha') == 'tomato', 'item: time word aaj and particle dropped, tamatar mapped')
check(_it('kala 40 kilo kakri 500 rupakku vittu') == 'kala kakri', 'item: words that merely start with ka/ki/ke are kept')
check(_it('maine 50 kilo pyaz 900 rupaye mein becha') == 'onion', 'item: Hindi sale line unchanged')
check(_it('10 kilo kela 100 rupaykku vitt') == 'kela', 'item: "rupaykku" variant stripped')
check(_RI.parse('मैंने 300 रुपये का खाद खरीदा', False)['extraction']['item'] == 'fertilizer', 'item: Devanagari particle का dropped')

# concurrency: many different tokens racing on separate connections must pass the cap of 3 exactly, every round
import threading
sys.path.insert(0, '.'); import ledger_core as L
def race(mk, rounds=5, threads=10):
    for r in range(rounds):
        c0 = mk(); c0.execute('DELETE FROM call_claims'); c0.commit()
        res = []; barrier = threading.Barrier(threads)
        def w(k):
            c = mk(); barrier.wait(); res.append(L.claim_call(c, 'tok-%d-%d' % (r, k), 3, 'now'))
        ts = [threading.Thread(target=w, args=(k,)) for k in range(threads)]
        [x.start() for x in ts]; [x.join() for x in ts]
        check(res.count(True) == 3 and len(res) == threads, 'round %d: %d distinct tokens raced, exactly 3 claimed' % (r, threads))
        c = mk(); c.execute('DELETE FROM call_claims'); c.commit()
# farmer-bound minted links: the operator can bind one link to a real farmer; that web call reaches the private ledger only after the spoken authenticator code, and unbound links stay on the public SAMPLE farmer
import base64 as _b64
def post_dash(port, op, body, key):
    r = urllib.request.Request(f'http://localhost:{port}/dash/{op}', json.dumps(body).encode(), {'Content-Type': 'application/json', 'X-Dashboard-Key': key})
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b'{}')
def post_vapi(port, body):
    r = urllib.request.Request(f'http://localhost:{port}/vapi', json.dumps(body).encode(), {'Content-Type': 'application/json', 'X-Adapter-Token': 'admin-synth'})
    with urllib.request.urlopen(r) as x: return json.loads(x.read())
def tool_body(cid, calls):
    return {'message': {'type': 'tool-calls', 'timestamp': int(time.time() * 1000), 'call': {'id': cid, 'type': 'webCall'}, 'toolCallList': [{'id': i, 'function': f} for i, f in calls]}}
MOCK['mode'] = 'ok'; os.environ['TOTP_KEY'] = 'seal-synth-key'; os.environ['CALL_MAX'] = '3'
db8 = tempfile.mktemp(); p = start_mint(8138, db8, '1')
try:
    ph = '+919000000099'
    dkey = hmac.new(b'admin-synth', ('dash:' + ph).encode(), hashlib.sha256).hexdigest()[:32]
    s, r = post_dash(8138, 'totp/enroll', {'phone': ph}, dkey); check(s == 200 and r.get('seed'), 'farmer enrolls an authenticator through the dashboard route')
    seed = r['seed']
    s, r = post_dash(8138, 'totp/confirm', {'phone': ph, 'code': L.totp_code(_b64.b32decode(seed), int(time.time()) // 30)}, dkey); check(s == 200 and r.get('enrolled') is True, 'enrollment confirmed with a valid code')
    check(post_mint(8138, 'admin-synth', json.dumps({'phone': '123'}).encode())[0] == 400 and post_mint(8138, 'admin-synth', json.dumps({'phone': '+910000000000'}).encode())[0] == 400, 'a bound mint refuses a malformed number and the demo id')
    s, r = post_mint(8138, 'admin-synth', json.dumps({'phone': ph}).encode()); check(s == 200 and r.get('farmer') == ph, 'operator mints a link bound to the real farmer')
    tk = r['path'].split('t=')[1]; s, c = claim(8138, tk); check(s == 200 and c.get('scope') == 'private' and c.get('id'), 'bound link claims once and reports private scope')
    cid = c['id']
    r = post_vapi(8138, tool_body(cid, [('a', {'name': 'get_balance', 'arguments': {}})]))
    check('6 digit code' in r['results'][0].get('result', ''), 'private web call is gated: balance first asks for the spoken authenticator code')
    r = post_vapi(8138, tool_body(cid, [('b', {'name': 'verify_code', 'arguments': {'code': '000000'}})]))
    check('did not work' in r['results'][0].get('result', ''), 'a wrong spoken code is rejected')
    r = post_vapi(8138, tool_body(cid, [('c', {'name': 'verify_code', 'arguments': {'code': L.totp_code(_b64.b32decode(seed), int(time.time()) // 30 + 1)}})]))  # next step: the enroll-confirm already spent the current one (one-step anti-replay)
    check(r['results'][0].get('result') == 'Verified.', 'the correct spoken code verifies this one call')
    r = post_vapi(8138, tool_body(cid, [('d', {'name': 'record_entry', 'arguments': {'type': 'sale', 'item': 'onion', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900, 'utterance': 'sold 50 kg onion for 900'}})]))
    r = post_vapi(8138, tool_body(cid, [('e', {'name': 'confirm_reply', 'arguments': {'utterance': 'yes'}})]))
    check('900' in r['results'][0].get('result', ''), 'verified private call records and confirms a sale')
    con = L.connect() if _sc else L.connect(db8)
    rows = con.execute("SELECT f.phone, t.amount_paise FROM farmers f JOIN transactions t ON t.farmer_id = f.id").fetchall()
    check(any(x['phone'] == ph and x['amount_paise'] == 90000 for x in rows), 'the sale landed on the REAL farmer ledger')
    check(not any(x['phone'] == '+910000000000' for x in rows), 'the sample farmer ledger is untouched by the private call')
    r = post_vapi(8138, tool_body('call-unbound-1', [('f', {'name': 'get_balance', 'arguments': {}})]))
    check('6 digit code' not in r['results'][0].get('result', ''), 'an unbound web call is not gated and stays on the public sample farmer')
    n0 = len(MOCK['seen'])
    s, r = post_mint(8138, 'admin-synth', json.dumps({'phone': '+919000000098'}).encode())
    check(s == 409, 'minting a bound link for a farmer with no authenticator is refused (409), no unusable link handed out')
    con2 = L.connect() if _sc else L.connect(db8)
    L.bind_call_link(con2, tok(801, 'deadbeef'), '+919000000098', 'now')  # defense in depth: a binding that exists anyway (e.g. unenrolled later) must still fail closed
    s, r = claim(8138, tok(801, 'deadbeef'))
    check(s == 409 and len(MOCK['seen']) == n0, 'claim of a bound link for an unenrolled farmer is rejected BEFORE any provider create (no billed unusable call)')
finally:
    p.terminate(); p.wait(); os.environ.pop('TOTP_KEY', None); os.environ.pop('CALL_MAX', None)
# ---- outage injection: a failed read/write or lost commit ack must never be labelled "unused" unless a durable check proves it, and the provider is never called on that path
ffile = tempfile.mktemp(); os.environ['KS_FAULT_FILE'] = ffile; MOCK['mode'] = 'ok'
def setf(v): open(ffile, 'w').write(v)
dbo = tempfile.mktemp(); po = start(8141, dbo)
try:
    n0 = len(MOCK['seen']); ta, tb, tc, td, te = tok(400), tok(401), tok(402), tok(403), tok(404)
    setf('before_claim'); s, r = claim(8141, ta)
    check(s == 503 and r.get('used') is False and len(MOCK['seen']) == n0, 'outage BEFORE claim, durable check proves unused: 503 link-not-used, no provider request')
    setf(''); s, r = claim(8141, ta)
    check(s == 200 and len(MOCK['seen']) == n0 + 1, 'that link really was unused: it claims fine afterwards, exactly one provider request')
    n1 = len(MOCK['seen'])
    setf('lost_commit'); s, r = claim(8141, tb)
    check(s == 403 and len(MOCK['seen']) == n1, 'lost commit ack but durable check shows the claim exists: treated as used, no provider request (call never started from the uncertain path)')
    setf(''); check(claim(8141, tb)[0] == 403 and len(MOCK['seen']) == n1, 'and the link stays consumed: no replay')
    setf('lost_commit,recon_down'); s, r = claim(8141, tc)
    check(s == 502 and r.get('retry') is False and 'used' not in r and len(MOCK['seen']) == n1, 'lost commit and durable check also down: uncertain 502, never "not used", no provider request')
    setf('before_claim,recon_down'); s, r = claim(8141, td)
    check(s == 502 and r.get('used') is not False and len(MOCK['seen']) == n1, 'failed read with reconciliation down is NOT labelled unused')
    po.terminate(); po.wait(); po = start(8141, tempfile.mktemp())  # fresh db: the cap of 3 is already used up above
    setf('after_claim'); s, r = claim(8141, te)
    check(s == 502 and r.get('retry') is False and len(MOCK['seen']) == n1, 'error after a durable claim: 502 do-not-retry, no provider request')
    setf(''); check(claim(8141, te)[0] == 403 and len(MOCK['seen']) == n1, 'post-claim error link is consumed, never auto-retried')
finally: po.terminate(); po.wait(); os.environ.pop('KS_FAULT_FILE', None)
# ---- issuance audit + page outage
import sqlite3 as _sq
if not _sc:
    mdb = tempfile.mktemp(); pm = start_mint(8142, mdb, '1')
    try:
        s, r = post_mint(8142, 'admin-synth'); lk = r.get('path', ''); tk = lk.split('t=')[-1]
        check(s == 200 and tk, 'mint still works')
        rows = _sq.connect(mdb).execute('SELECT token_hash,ttl_seconds,bound FROM call_mints').fetchall()
        check(len(rows) == 1 and tk not in rows[0][0] and len(rows[0][0]) >= 16 and rows[0][1] == 600, 'one durable audit row per mint, hash only, never the token itself')
        post_mint(8142, 'admin-synth'); check(len(_sq.connect(mdb).execute('SELECT 1 FROM call_mints').fetchall()) == 2, 'every issuance leaves a row')
        open(ffile, 'w').write('page_down'); os.environ['KS_FAULT_FILE'] = ffile
    finally: pm.terminate(); pm.wait()
    os.environ['KS_FAULT_FILE'] = ffile; open(ffile, 'w').write('page_down')
    pg = start_mint(8143, tempfile.mktemp(), '1')
    try:
        s, ct, bd = page_full(8143, tok(500))
        check(s == 503 and ct.startswith('text/html') and 'Nothing was started' in bd and 'expired' not in bd.lower(), 'database failure on the call page: styled 503, never labelled expired or used')
    finally: pg.terminate(); pg.wait(); os.environ.pop('KS_FAULT_FILE', None)
if _sc:
    L.connect()  # tables exist before the race, as after startup
    try: race(lambda: L.connect())
    finally: _adm.execute('DROP SCHEMA %s CASCADE' % _sc)
else:
    path = tempfile.mktemp(); L.connect(path)
    def mk2(): return L.connect(path)
    race(mk2)

# confirmation language regression: production respond_to_confirmation across English / Hindi / Malayalam (text only; proves the logic, not audio)
import ledger_core as _L, datetime as _dt
def _conf(u):
    d = _L.connect(':memory:'); f = _L.get_or_create_farmer(d, '+911234567890')
    _L.make_draft(d, f, 'c1', {'type': 'sale', 'item': 'onion', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900}, 'sold 50 kg onion 900', _dt.date(2026, 11, 27))
    r = _L.respond_to_confirmation(d, f, 'c1', u); say = r.get('say', '')
    return 'save' if 'saved' in r else 'drop' if 'not saved' in say else 'corr' if 'Save this' in say else 'ask'
for _u, _e in [('yes', 'save'), ('ശരി', 'save'), ('അതെ', 'save'), ('ഓക്കേ', 'save'), ('ശരിയാണ്', 'save'), ('हाँ', 'save'), ('हां जी', 'save'), ('ठीक है', 'save'), ('सही', 'save'), ('haan', 'save'),
               ('no', 'drop'), ('ഇല്ല', 'drop'), ('വേണ്ട', 'drop'), ('नहीं', 'drop'), ('नही', 'drop'), ('mat karo', 'drop'), ("don't save", 'drop'),
               ('not ok', 'ask'), ('no ok', 'ask'), ('yes 950', 'corr'), ('ശരി 950', 'corr'), ('no 950', 'corr'), ('९५०', 'corr'), ('൯൫൦', 'corr'), ('yes 900', 'save'), ('ഹലോ', 'ask')]:
    check(_conf(_u) == _e, 'confirm %r -> %s' % (_u, _e))

# multilingual drafts, totals and reminders through the production core (text only)
def _mk(): 
    d = _L.connect(':memory:'); return d, _L.get_or_create_farmer(d, '+911234567890')
_T = _dt.date(2026, 11, 27)
for _tr, _ex, _okk in [('50 kg ഉള്ളി 900 രൂപയ്ക്ക് വിറ്റു', {'type': 'sale', 'item': 'ഉള്ളി', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900}, True),
                       ('मैंने 50 किलो प्याज 900 रुपये में बेचा', {'type': 'sale', 'item': 'प्याज', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900}, True),
                       ('मैंने ५० किलो प्याज ९०० रुपये में बेचा', {'type': 'sale', 'item': 'प्याज', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900}, True),
                       ('൫൦ കിലോ ഉള്ളി ൯൦൦ രൂപ', {'type': 'sale', 'item': 'ഉള്ളി', 'quantity': 50, 'unit': 'kg', 'amount_inr': 900}, True),
                       ('bought fertiliser for 450.50', {'type': 'expense', 'item': 'fertiliser', 'amount_inr': 450.5}, True),
                       ('sold for 1,200 rupees', {'type': 'sale', 'item': 'rice', 'amount_inr': 1200}, True),
                       ('sold rice for 500', {'type': 'sale', 'item': 'rice', 'amount_inr': 900}, False)]:
    _d, _f = _mk(); check(bool(_L.make_draft(_d, _f, 'c', _ex, _tr, _T).get('ok')) == _okk, 'draft grounding %r -> %s' % (_tr[:28], _okk))
_d, _f = _mk()
for _i, (_tr, _ex, _reply) in enumerate([('sold onion 900', {'type': 'sale', 'item': 'onion', 'amount_inr': 900}, 'yes'),
                                         ('ഉള്ളി 1000 രൂപയ്ക്ക് വിറ്റു', {'type': 'sale', 'item': 'ഉള്ളി', 'amount_inr': 1000}, 'ശരി 1100'),
                                         ('खाद 300 रुपये का खर्च', {'type': 'expense', 'item': 'खाद', 'amount_inr': 300}, 'हाँ'),
                                         ('sold rice 700', {'type': 'sale', 'item': 'rice', 'amount_inr': 700}, 'no')]):
    _L.make_draft(_d, _f, 'k%d' % _i, _ex, _tr, _T); _L.respond_to_confirmation(_d, _f, 'k%d' % _i, _reply)
    if _i == 1: _L.respond_to_confirmation(_d, _f, 'k1', 'yes')  # the corrected 1100 draft is confirmed after the read-back
_s = _L.summary(_d, _f, '0000-01-01', '9999-12-31')
check((_s['sales'], _s['expenses'], _s['balance'], _s['count']) == (200000, 30000, 170000, 3), 'totals: 900 + corrected 1100 sold, 300 expense, "no" draft excluded -> Rs 2000 / 300 / 1700 over 3 records')
check(_L.respond_to_confirmation(_d, _f, 'k0', 'yes').get('handled') is False, 'a repeated yes after save does nothing (no duplicate)')
_r = _L.make_reminder(_d, _f, 'r1', 'pay labour', '2026-12-01')
check(_r.get('ok') and _L.list_reminders(_d, _f) == [], 'reminder draft is not listed before confirmation')
_L.respond_to_confirmation(_d, _f, 'r1', 'ശരി'); check(len(_L.list_reminders(_d, _f)) == 1, 'Malayalam yes saves the reminder')
_L.make_reminder(_d, _f, 'r2', 'sell wheat', '2026-12-02'); _L.respond_to_confirmation(_d, _f, 'r2', 'नहीं'); check(len(_L.list_reminders(_d, _f)) == 1, 'Hindi no discards the reminder draft')
_L.make_reminder(_d, _f, 'r3', 'x', '2026-12-03'); _L.respond_to_confirmation(_d, _f, 'r3', 'not ok'); check(len(_L.list_reminders(_d, _f)) == 1, 'ambiguous "not ok" does not save a reminder')
check(_L.make_reminder(_d, _f, 'r4', 'x', 'next friday').get('ok') is False, 'unparseable reminder date is asked again, not stored')

# spoken-number grounding: number words accepted only when they spell exactly the extracted value
for _tr, _amt, _okk in [('sold onion for nine hundred rupees', 900, True), ('sold for nine hundred and fifty', 950, True), ('one thousand two hundred rupees', 1200, True), ('two lakh', 200000, True), ('twenty five kg', 25, True),
                        ('नौ सौ पचास रुपये', 950, True), ('डेढ़ सौ रुपये', 150, True), ('ढाई हज़ार रुपये', 2500, True), ('एक हज़ार दो सौ', 1200, True), ('തൊള്ളായിരം രൂപ', 900, True), ('അഞ്ഞൂറ് രൂപ', 500, True),
                        ('sold for nine hundred', 950, False), ('नौ सौ', 900.5, False), ('five ten', 15, False), ('hello there', 900, False), ('twenty twenty', 40, False)]:
    _d, _f = _mk(); check(bool(_L.make_draft(_d, _f, 'c', {'type': 'sale', 'item': 'x', 'amount_inr': _amt}, _tr, _T).get('ok')) == _okk, 'spoken amount %r vs %s -> %s' % (_tr, _amt, _okk))
for _u, _e in [('no nine hundred fifty', 'corr'), ('नहीं नौ सौ पचास', 'corr'), ('yes nine fifty', 'ask'), ('yes nine hundred fifty', 'corr'), ('no five ten', 'drop')]:
    check(_conf(_u) == _e, 'word-spoken correction %r -> %s' % (_u, _e))
# keyless demo parser: spelled amounts and Hindi ledger lines (mock parser, not the Vapi/Groq model)
import rules_intent as _RI
for _u, _it, _am in [('I sold fifty kg onion for nine hundred rupees', 'ledger_sale', 900), ('spent five hundred rupees on fertilizer', 'ledger_expense', 500), ('मैंने 50 किलो प्याज 900 रुपये में बेचा', 'ledger_sale', 900),
                     ('मैंने पचास किलो प्याज नौ सौ रुपये में बेचा', 'ledger_sale', 900), ('मैंने नौ सौ रुपये खाद पर खर्च किए', 'ledger_expense', 900)]:
    _p = _RI.parse(_u, False); check(_p['intent'] == _it and _p['extraction']['amount_inr'] == _am, 'demo parser %r -> %s %s' % (_u, _it, _am))
check(_RI.parse('मैंने नौ सौ रुपये खाद पर खर्च किए', False)['extraction']['item'] == 'fertilizer', 'Hindi expense item has no stray verb')
check(_RI.parse('हाँ', True)['intent'] == 'confirm_reply' and _RI.parse('नहीं नौ सौ पचास', True)['intent'] == 'confirm_reply', 'Hindi yes/no and word-spoken correction reach the confirmation step')
check(_RI.is_malayalam_input('njan 50 kilo ulli 900 rupee-k vittu') and _RI.is_malayalam_input('ഞാൻ ഉള്ളി 900 രൂപയ്ക്ക് വിറ്റു') and not _RI.is_malayalam_input('मैंने 50 किलो प्याज 900 रुपये में बेचा') and not _RI.is_malayalam_input('mainne pyaaz becha 900'), 'Malayalam read-back only for Malayalam/Manglish input, never Hindi')
_hs = _L.readback_hi({'type': 'sale', 'item': 'onion', 'quantity': 50.0, 'unit': 'kg', 'amount_inr': 900.0}); _he = _L.readback_hi({'type': 'expense', 'item': 'fertilizer', 'amount_inr': 500.0})
check('50 किलो प्याज 900 रुपये में बेचा' in _hs and 'खाद पर खर्च' in _he and '500 रुपये' in _he, 'Hindi read-back wording: %s | %s' % (_hs, _he))
check(_RI.is_hindi_input('मैंने 50 किलो प्याज 900 रुपये में बेचा') and _RI.is_hindi_input('maine pyaaz becha 900') and not _RI.is_hindi_input('I sold fifty kg onion'), 'Hindi input detection')
check(_L.localize('Okay, not saved.', 'hi') == 'ठीक है, सेव नहीं किया।' and _L.localize('Okay, not saved.', 'ml').startswith('ശരി') and _L.localize('Okay, not saved.', None) == 'Okay, not saved.' and _L.localize('unknown text', 'hi') == 'unknown text', 'localize: fixed phrases, unknown text and English unchanged')
check(_L.localize('Saved. For 2026-11-01 to 2026-11-30, sales Rs 4,900, expenses Rs 1,200, balance Rs 3,700 from 4 saved records.', 'hi') == 'सेव हो गया। 2026-11-01 से 2026-11-30 तक: बिक्री Rs 4,900, खर्च Rs 1,200, बैलेंस Rs 3,700, 4 सेव रिकॉर्ड से।', 'localize: Hindi saved line keeps every number')
check('950 रुपये' in _L.localize('You sold 50 kg onion for Rs 950 on 2026-11-27. Save this? Say yes or no, or say the correct amount.', 'hi'), 'localize: corrected read-back in Hindi')
check(_RI.input_lang('हाँ') == 'hi' and _RI.input_lang('ശരി') == 'ml' and _RI.input_lang('yes') is None, 'input_lang')
check(_RI.parse('hello five ten', False)['intent'] == 'other', 'ambiguous number words are not guessed')
for _u in ('So what are the loans available for my rice cultivation', 'what loan can i get for farming', 'can i borrow money for seeds'):
    check(_RI.parse(_u, False)['intent'] == 'scheme_query' and _RI.parse(_u, False)['scheme'] == 'kcc', 'loan question routes to the checked KCC record %r' % _u)
check(_RI.parse('मुझे फसल के लिए कर्ज चाहिए', False).get('scheme') == 'kcc' and _RI.parse('കൃഷിക്ക് വായ്പ എവിടെ കിട്ടും', False).get('scheme') == 'kcc', 'Hindi and Malayalam loan words route to KCC')
check(_RI.parse('I sold 50 kg onion for 900 rupees', False)['intent'] == 'ledger_sale', 'a ledger sentence with money still parses as a sale, not a scheme query')
# Hindi scheme routing: positives and negatives (rules only, offline)
for _u, _k in (('पीएम किसान योजना के बारे में बताओ', 'pm-kisan'), ('पी एम किसान', 'pm-kisan'), ('प्रधानमंत्री किसान सम्मान निधि', 'pm-kisan'), ('फसल बीमा क्या है', 'pmfby'), ('फ़सल बीमा', 'pmfby'), ('किसान क्रेडिट कार्ड', 'kcc'), ('केसीसी', 'kcc'), ('कौन सी योजना है', '')):
    _p = _RI.parse(_u, False)
    check(_p['intent'] == 'scheme_query' and _p.get('scheme') == _k, 'Hindi scheme phrase routes %r -> %r (got %r)' % (_u, _k, _p))
for _u in ('कौन सी योजना है', 'योजना', 'कोई सरकारी योजना बताओ', 'किसानों के लिए क्या योजना है', 'योजना के बारे में जानकारी चाहिए'):
    check(_RI.parse(_u, False)['intent'] == 'scheme_query', 'actual Hindi scheme inquiry still routes %r' % _u)
for _u in ('मैंने खेत के लिए योजना बनाई', 'कल खेत की योजना बनानी है', 'मैं योजना बना रहा हूँ टमाटर बोने की', 'हमारी योजना अगले हफ्ते बुवाई की है'):
    check(_RI.parse(_u, False)['intent'] != 'scheme_query', 'ordinary Hindi plan sentence is not a scheme query %r' % _u)
for _u in ('500 रुपये का टमाटर बेचा', '50 किलो प्याज 900 रुपये में बेचा', 'टमाटर के पत्ते पीले हो रहे हैं', 'आज का मौसम कैसा है', 'नमस्ते', 'हाँ'):
    check(_RI.parse(_u, False)['intent'] not in ('scheme_query',), 'Hindi non-scheme phrase is not routed to schemes %r' % _u)
check(_RI.parse('500 रुपये का टमाटर बेचा', False)['intent'] == 'ledger_sale', 'Hindi sale sentence still a sale')
import tempfile as _tf2
_sdb = _L.connect(_tf2.mktemp(suffix='.db')); _L.seed_schemes(_sdb)
for _k in ('pm-kisan', 'pmfby', 'kcc'):
    _en = _L.scheme_answer(_sdb, _k); _hi = _L.scheme_answer(_sdb, _k, True)
    check('2026-11-29' in _hi and 'http' in _hi and 'सहेजा हुआ सारांश' in _hi and 'लाइव खोज नहीं' in _hi and 'पात्रता तय नहीं करता' in _hi, 'Hindi %s answer has source, date, saved-summary and no-eligibility wording' % _k)
import re as _re2
_nums = lambda t: sorted(set(_re2.findall(r'\d[\d,]*(?:\.\d+)?', _re2.sub(r'https?://\S+', '', t))) - {'2026', '11', '29'})
check(_nums(_L.scheme_answer(_sdb, 'pm-kisan', True)) == _nums(_L.scheme_answer(_sdb, 'pm-kisan')), 'Hindi PM-KISAN has the same numbers as English: %s vs %s' % (_nums(_L.scheme_answer(_sdb, 'pm-kisan', True)), _nums(_L.scheme_answer(_sdb, 'pm-kisan'))))
check(_nums(_L.scheme_answer(_sdb, 'kcc', True)) == [] and _nums(_L.scheme_answer(_sdb, 'pmfby', True)) == [], 'Hindi KCC and PMFBY quote no financial numbers')
check(_L.scheme_answer(_sdb, 'soil-health-card', True).startswith('मेरे पास इनके जाँचे हुए रिकॉर्ड हैं') and 'Soil' not in _L.scheme_answer(_sdb, 'soil-health-card', True), 'unserved scheme gets the Hindi checked-records-only message')
# speech-to-text: the free voice host answers 502 while it wakes; the read-only transcribe call retries instead of failing the farmer
import base64 as _b64t
_TRN = {'n': 0, 'fail': 2}; _TXT = {'t': 'I sold fifty kilo onion for nine hundred'}
class _TH(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0))); _TRN['n'] += 1
        if _TRN.get('app'): d = json.dumps({'error': 'Speech service failed (401).'}).encode(); self.send_response(502); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d); return
        if _TRN['n'] <= _TRN['fail']: self.send_response(502); self.end_headers(); return
        d = json.dumps({'text': _TXT['t']}).encode(); self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_ths = http.server.ThreadingHTTPServer(('127.0.0.1', 8151), _TH); threading.Thread(target=_ths.serve_forever, daemon=True).start()
_envt = dict(os.environ, MODE='demo', DB_PATH=tempfile.mktemp(), PORT='8152', TRANSCRIBE_URL='http://127.0.0.1:8151/t', TR_RETRY_WAIT='0.05', TR_BUDGET='8', FARMER_KEY_HASHES='')
_pt = subprocess.Popen([sys.executable, 'adapter.py'], env=_envt)
try:
    for _ in range(120):
        try: socket.create_connection(('127.0.0.1', 8152), 0.2).close(); break
        except OSError: time.sleep(0.1)
    _aud = _b64t.b64encode(b'x' * 2000).decode()
    s, r = post_dash(8152, 'transcribe', {'audio': _aud, 'lang': 'en'}, 'x')
    check(s == 200 and 'onion' in r.get('text', '') and _TRN['n'] == 3, 'transcribe retries a waking voice host (502, 502, then 200) instead of failing')
    _TRN['n'] = 0; _TRN['fail'] = 99
    s, r = post_dash(8152, 'transcribe', {'audio': _aud, 'lang': 'en'}, 'x')
    check(s == 502 and _TRN['n'] >= 3 and 'type' in r.get('error', ''), 'a voice host that stays down is retried within the time budget, then gives up with a type-instead message (tries: %d)' % _TRN['n'])
    _TRN['n'] = 0; _TRN['fail'] = 0
    for _w in ('Yes.', 'हाँ', 'ശരി'):
        _TXT['t'] = _w; s, r = post_dash(8152, 'transcribe', {'audio': _aud, 'lang': 'en'}, 'x')
        check(s == 200 and r.get('text') == _w, 'a short spoken confirmation word is kept, not dropped as no clear speech: ' + _w)
    _TXT['t'] = 'um'; s, r = post_dash(8152, 'transcribe', {'audio': _aud, 'lang': 'en'}, 'x')
    check(s == 200 and 'error' in r, 'filler words are still dropped ' + str((s, r)))
finally:
    _pt.terminate(); _pt.wait(); _ths.shutdown()

# ---- small talk: greetings and a stated name get a plain reply; ledger lines and unknown text are untouched
_st = _RI.smalltalk
check('Nice to meet you, Irfan' in (_st('hi my name is Irfan') or ''), 'name greeting is answered with the name')
check((_st('hello') or '').startswith('Hello!'), 'plain greeting is answered')
check(_st('I sold 50 kg onion for 900 rupees') is None and _st('What is my balance?') is None and _st('yes') is None, 'ledger lines and yes are not small talk')
check(_st('I am going to sell onion') is None and _st('I am fine') is None, 'I am + a non-name word is not taken as a name')
check('cannot answer weather' in (_st('what is the weather today') or ''), 'weather is declined honestly, not guessed')
check(_st('blah blah random words here') is None, 'unknown text still falls through to the fallback')

# ---- chat model (Sarvam) for non-ledger talk: mocked server, no network, no key
_LREQ = []
class _LH(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers['Content-Length']))); _LREQ.append(b); u = b['messages'][-1]['content']
        if 'boom' in u: self.send_response(500); self.end_headers(); return
        r = 'I saved your sale.' if 'savething' in u else 'Hello Irfan, turns=%d' % len(b['messages'])
        d = json.dumps({'choices': [{'message': {'content': r}}]}).encode(); self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_ls = http.server.ThreadingHTTPServer(('127.0.0.1', 8183), _LH); threading.Thread(target=_ls.serve_forever, daemon=True).start()
_ldb = tempfile.mktemp()
_lenv = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='x', DB_PATH=_ldb, PORT='8184', KS_TEST_MODE='1', KS_LLM_URL='http://127.0.0.1:8183/x', SARVAM_API_KEY='k', LLM_ON='1')
_lp = subprocess.Popen([sys.executable, 'adapter.py'], env=_lenv)
try:
    time.sleep(2)
    def _say(t): return post_dash(8184, 'say', {'utterance': t}, '')
    s1, r1 = _say('hi my name is Irfan'); s2, r2 = _say('and what is your job')
    check(r1.get('intent') == 'chat' and 'Hello Irfan' in r1.get('say', ''), 'chat model answers small talk ' + str(r1))
    check('turns=4' in r2.get('say', ''), 'chat model sees earlier turns ' + str(r2))
    check(_LREQ[0]['messages'][0]['role'] == 'system' and 'never say that something was saved' in _LREQ[0]['messages'][0]['content'], 'system prompt forbids claiming saves')
    _sq2 = __import__('sqlite3').connect(_ldb); _cnt = lambda: tuple(_sq2.execute('select count(*) from ' + x).fetchone()[0] for x in ('transactions', 'dialog', 'reminders'))
    _c0 = _cnt(); _say('tell me something nice'); _c1 = _cnt()
    check(_c0 == _c1 and r2.get('intent') == 'chat', 'a chat-model turn (with the commit before the model call) writes no ledger, draft, dialog or reminder rows ' + str((_c0, _c1)))
    _n0 = len(_LREQ)
    _f1s, _f1 = _say('The leaves of my tomato plants are turning yellow. What should I do?')
    _f2s, _f2 = _say('मेरे धान की पत्तियाँ पीली हो रही हैं, क्या करूँ?')
    _f3s, _f3 = _say('How do I kill the pests on my cotton? What should I spray?')
    _f4s, _f4 = _say('my tomato leaves are curling')
    check(_f1.get('intent') == 'farm_guidance' and _f1.get('grounded') is True and 'TNAU' in _f1.get('say', '') and 'tnau.ac.in' in (_f1.get('source_url') or ''), 'tomato yellow leaves: fixed answer with a named source ' + str(_f1))
    check(len(_f1.get('sources', [])) == 4 and all('agritech.tnau.ac.in' in x['url'] for x in _f1['sources']) and all(x['url'] in (' '.join(str(y) for y in [x['url']])) for x in _f1['sources']), 'tomato yellow answer lists one source link per claim (nitrogen, sulphur, magnesium, iron) ' + str(_f1.get('sources')))
    check(_f2.get('intent') == 'farm_guidance' and 'आईसीएआर' in _f2.get('say', '') and 'ccari' in (_f2.get('source_url') or ''), 'Hindi rice question: Hindi answer with the ICAR-CCARI source ' + str(_f2))
    check(_f3.get('grounded') is False and _f3.get('intent') == 'farm_guidance' and 'cannot answer' in _f3.get('say', ''), 'a farming question outside the checked set abstains ' + str(_f3))
    check(_f4.get('intent') == 'farm_guidance' and 'whitefly' in _f4.get('say', ''), 'tomato leaf curl: its own answer ' + str(_f4))
    check(len(_f1.get('say', '')) < 420 and '?' in _f1.get('say', '') and 'nitrogen' in (_f1.get('details') or '').lower(), 'tomato yellow: short spoken reply with one follow-up question, full differential in the optional details ' + str(len(_f1.get('say', ''))))
    _g1s, _g1 = _say('tomato leaves are yellow what should I do'); _g2s, _g2 = _say('it is on the older lower leaves')
    _g3s, _g3 = _say('मेरे टमाटर की पत्तियाँ पीली हैं क्या करें'); _g4s, _g4 = _say('ऊपर की नई पत्तियाँ')
    check(_g2.get('grounded') is True and 'nitrogen' in _g2.get('say', '') and 'magnesium' in _g2.get('say', '') and len(_g2.get('sources', [])) == 4, 'follow-up answer (older leaves) names its two look-alikes with sources ' + str(_g2))
    check(_g4.get('grounded') is True and 'सल्फर' in _g4.get('say', '') and 'लोहे' in _g4.get('say', ''), 'Hindi follow-up (young leaves) ' + str(_g4))
    check(len(_LREQ) == _n0, 'farming questions never reach the model')
    _h1s, _h1 = _say('मेरे टमाटर की पत्तियाँ पीली हैं क्या करें'); _h2s, _h2 = _say('old leaves')
    check(_h2.get('grounded') is True and 'नाइट्रोजन' in _h2.get('say', ''), 'follow-up keeps the language of the original question ' + str(_h2))
    _i1s, _i1 = _say('tomato leaves are yellow what should I do'); _i2s, _i2 = _say('I sold 10 kg onion for 100 rupees'); _i3s, _i3 = _say('no')
    _i4s, _i4 = _say('the older lower leaves')
    check(_i2.get('intent') == 'ledger_sale' and _i4.get('grounded') is not True, 'a ledger turn ends the open farming follow-up and a stale reply is not captured ' + str((_i2.get('intent'), _i4)))
    _j1s, _j1 = _say('मेरे टमाचर के पत्ते पीले हो रहे हैं')
    check(_j1.get('grounded') is True and _j1.get('intent') == 'farm_guidance', 'Hindi speech-recognition spelling variant of tomato (observed from a real recognition run) still reaches the grounded answer ' + str(_j1))
    _k1s, _k1 = _say('मेरे आम के पत्ते पीले हो रहे हैं'); _k2s, _k2 = _say('टमाटर की कीमत क्या है'); _k3s, _k3 = _say('मेरे टमाचर के पत्ते मुड़ रहे हैं')
    check(_k1.get('grounded') is not True and _k2.get('grounded') is not True, 'the tomato spelling aliases do not widen scope: another crop, or a tomato question with no leaf problem, is not answered as a checked case ' + str((_k1.get('say'), _k2.get('say'))))
    check(_k3.get('grounded') is True and 'whitefly' in _k3.get('say', '').lower() or _k3.get('grounded') is True and 'सफ़ेद मक्खी' in _k3.get('say', ''), 'the variant spelling also reaches the leaf-curl case when the problem is curling ' + str(_k3.get('say')))
    check(all(w not in (_f1.get('say', '') + _f2.get('say', '') + _f4.get('say', '')).lower() for w in ('urea', 'dose', 'kg/ha', 'spray 1')), 'grounded answers carry no chemical names or doses')
    _say('I sold 20 kg rice for 500 rupees'); _p = _cnt(); _say('boom'); 
    check(_cnt() == _p, 'a pending unconfirmed draft is not changed or saved by a later chat turn ' + str((_p, _cnt())))
    _n = _sq2.execute("select count(*) from transactions where status='saved'").fetchone()[0] if False else None
    _sp = _LREQ[0]['messages'][0]['content']
    check('must NOT give farming' in _sp and 'Krishi Vigyan Kendra' in _sp, 'model prompt forbids farming advice (grounded answers come only from the fixed guidance)')
    s3, r3 = _say('savething')
    check(r3.get('intent') != 'chat' and 'saved' not in r3.get('say', '').lower(), 'model text claiming a save is dropped ' + str(r3))
    s4, r4 = _say('boom')
    check(s4 == 200 and 'did not understand' in r4.get('say', ''), 'model failure falls back to the fixed reply ' + str(r4))
    n = len(_LREQ); s5, r5 = _say('I sold 50 kg onion for 900 rupees')
    check(r5.get('intent') == 'ledger_sale' and 'Save this?' in r5.get('say', '') and len(_LREQ) == n, 'ledger lines never reach the model and still need a yes ' + str(r5))
    cfg = json.loads(urllib.request.urlopen('http://127.0.0.1:8184/dash/config').read())
    check(cfg.get('tts') == 'client', 'without a gemini key the config keeps the device voice ' + str(cfg))
    s6, r6 = post_dash(8184, 'tts', {'text': 'Hello farmer'}, '')
    check(s6 == 200 and r6.get('audio') is None, 'without a gemini key the voice route returns no audio ' + str((s6, r6)))
finally:
    _lp.terminate(); _lp.wait(); _ls.shutdown()

# ---- Gemini provider: chat + server voice, mocked endpoints, no network, no real key
_GREQ = []; _TREQ = []
class _GH(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        _parts = b['contents'][-1]['parts']
        if any('inline_data' in p or 'inlineData' in p for p in _parts):
            _GREQ.append(b)
            _raw = _b64.b64decode((_parts[1].get('inline_data') or _parts[1].get('inlineData'))['data'])
            if _raw.startswith(b'BOOM'): self.send_response(500); self.end_headers(); return
            _t = ('NOSPEECH' if _raw.startswith(b'NOSND')
                  else 'I sold 50 kg onion for 900 rupees' if _raw.startswith(b'SALEQ')
                  else 'yes' if _raw.startswith(b'YESQQ')
                  else 'what is my balance this month' if _raw.startswith(b'BALQQ')
                  else 'remind me to pay labour tomorrow' if _raw.startswith(b'REMQQ')
                  else 'mock gemini transcript')
            d = json.dumps({'candidates': [{'content': {'parts': [{'text': _t}]}}]}).encode()
            self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d); return
        if (b.get('generationConfig') or {}).get('responseModalities') == ['AUDIO']:
            _TREQ.append(b)
            t = b['contents'][-1]['parts'][0]['text']
            if 'boom' in t: self.send_response(500); self.end_headers(); return
            d = json.dumps({'candidates': [{'content': {'parts': [{'inlineData': {'mimeType': 'audio/wav', 'data': _b64.b64encode(b'RIFFsynth').decode()}}]}}]}).encode()
        else:
            _GREQ.append(b)
            u = b['contents'][-1]['parts'][0]['text']
            if 'boom' in u or 'gfails' in u: self.send_response(500); self.end_headers(); return
            r = 'I saved your sale.' if 'savething' in u else 'Namaste from Gemini, turns=%d' % len(b['contents'])
            d = json.dumps({'candidates': [{'content': {'parts': [{'text': r}]}}]}).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_gs = http.server.ThreadingHTTPServer(('127.0.0.1', 8185), _GH); threading.Thread(target=_gs.serve_forever, daemon=True).start()
class _SH2(http.server.BaseHTTPRequestHandler):  # sarvam fallback mock for this block (the earlier one is shut down)
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers['Content-Length']))); u = b['messages'][-1]['content']
        if 'boom' in u: self.send_response(500); self.end_headers(); return
        d = json.dumps({'choices': [{'message': {'content': 'Hello Irfan, turns=%d' % len(b['messages'])}}]}).encode(); self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_ls2 = http.server.ThreadingHTTPServer(('127.0.0.1', 8187), _SH2); threading.Thread(target=_ls2.serve_forever, daemon=True).start()
_gdb = tempfile.mktemp(); _fk2 = hashlib.sha256(b'fk2').hexdigest()
class _TH2(http.server.BaseHTTPRequestHandler):  # whisper fallback mock for the gemini block
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0))); _TRN2['n'] += 1
        d = json.dumps({'text': 'whisper transcript'}).encode(); self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_TRN2 = {'n': 0}
_th2 = http.server.ThreadingHTTPServer(('127.0.0.1', 8188), _TH2); threading.Thread(target=_th2.serve_forever, daemon=True).start()
_PPR = {'n': 0, 'mode': 'ok'}
class _PH(http.server.BaseHTTPRequestHandler):  # piper fallback mock on the voice host
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0))); _PPR['n'] += 1
        if _PPR['mode'] == 'fail': self.send_response(503); self.send_header('Content-Length', '0'); self.end_headers(); return
        d = b'RIFFpiper-mock-wav'; self.send_response(200); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
_ph = http.server.ThreadingHTTPServer(('127.0.0.1', 8189), _PH); threading.Thread(target=_ph.serve_forever, daemon=True).start()
_genv = dict(os.environ, MODE='hybrid', ADAPTER_TOKEN='x', DB_PATH=_gdb, PORT='8186', KS_TEST_MODE='1', KS_GEMINI_URL='http://127.0.0.1:8185/x', KS_TTS_URL='http://127.0.0.1:8185/x', GEMINI_API_KEY='k', KS_LLM_URL='http://127.0.0.1:8187/x', SARVAM_API_KEY='k', LLM_ON='1', FARMER_KEY_HASHES=json.dumps({'+919000000002': _fk2}), TRANSCRIBE_URL='http://127.0.0.1:8188/t', KS_PIPER_URL='http://127.0.0.1:8189/speak', TR_RETRY_WAIT='0.05')
_gp = subprocess.Popen([sys.executable, 'adapter.py'], env=_genv)
try:
    time.sleep(2)
    def _gsay(t): return post_dash(8186, 'say', {'utterance': t}, '')
    s1, r1 = _gsay('hi my name is Irfan'); s2, r2 = _gsay('and what is your job')
    check(r1.get('intent') == 'chat' and 'Gemini' in r1.get('say', ''), 'gemini provider answers small talk ' + str(r1))
    check('turns=3' in r2.get('say', ''), 'gemini provider sees earlier turns ' + str(r2))
    check(_GREQ and _GREQ[0]['systemInstruction']['parts'][0]['text'] == _sp and _GREQ[0]['contents'][0]['role'] == 'user', 'gemini gets the same system prompt and user/model roles')
    check(all('AIza' not in json.dumps(q) and 'x-goog-api-key' not in json.dumps(q) for q in _GREQ + _TREQ), 'the key travels in a header, never inside the request body')
    s3, r3 = _gsay('savething')
    check('saved' not in r3.get('say', '').lower(), 'gemini text claiming a save is dropped (the fallback provider or the fixed reply answers instead) ' + str(r3))
    n = len(_GREQ); _f1s, _f1 = _gsay('The leaves of my tomato plants are turning yellow. What should I do?')
    check(_f1.get('intent') == 'farm_guidance' and _f1.get('grounded') is True and len(_GREQ) == n, 'grounded farming answers never reach gemini either ' + str(_f1.get('intent')))
    _hi1s, _hi1 = _gsay('मेरे तमाचर के पत्ते पीले हो रही हैं')
    check(_hi1.get('intent') == 'farm_guidance' and _hi1.get('grounded') is True and 'टीएनएयू' in _hi1.get('say', '') and len(_GREQ) == n, 'the observed Whisper mis-hearing तमाचर still gets the grounded Hindi tomato answer ' + str(_hi1.get('intent')))
    _hi2s, _hi2 = _gsay('मेरे तमाचर के पत्ते मुड़ रहे हैं')
    check(_hi2.get('intent') == 'farm_guidance' and _hi2.get('grounded') is True and 'मरोड़' in _hi2.get('say', ''), 'तमाचर with curled leaves goes to the leaf-curl case, not yellow-leaf ' + str(_hi2.get('say', '')[:30]))
    _hi3s, _hi3 = _gsay('मेरे बैंगन के पत्ते पीले हो रहे हैं, क्या करूं?')
    check(_hi3.get('intent') == 'farm_guidance' and _hi3.get('grounded') is False and 'जाँची हुई' in _hi3.get('say', ''), 'an uncovered crop question in Hindi still abstains with the KVK referral ' + str(_hi3.get('intent')))
    _hi4s, _hi4 = _gsay('मेरे बैंगन के पत्ते पीले हो रही हैं')
    check(_hi4.get('intent') != 'farm_guidance' or _hi4.get('grounded') is False, 'an uncovered crop statement in Hindi never gets generated advice ' + str(_hi4.get('intent')))
    n = len(_GREQ)  # refreshed after the Hindi robustness checks, which legitimately include one chat-refusal call
    s5, r5 = _gsay('I sold 50 kg onion for 900 rupees')
    check(r5.get('intent') == 'ledger_sale' and 'Save this?' in r5.get('say', '') and len(_GREQ) == n, 'ledger lines never reach gemini and still need a yes ' + str(r5))
    _gsay('no')  # discard the open draft so later turns are not treated as confirmations
    s4, r4 = _gsay('gfails')
    check(r4.get('intent') == 'chat' and 'Hello Irfan' in r4.get('say', ''), 'a gemini failure falls back to sarvam ' + str(r4))
    s6, r6 = _gsay('boom')
    check(s6 == 200 and 'did not understand' in r6.get('say', ''), 'when every provider fails the fixed reply answers ' + str(r6))
    cfg = json.loads(urllib.request.urlopen('http://127.0.0.1:8186/dash/config').read())
    check(cfg.get('tts') == 'server', 'config advertises the server voice when the gemini key is set ' + str(cfg))
    s, r = post_dash(8186, 'tts', {'text': 'Hello farmer'}, '')
    check(s == 200 and r.get('audio') and r.get('mime') == 'audio/wav' and _b64.b64decode(r['audio']) == b'RIFFsynth', 'sample voice returns wav audio ' + str((s, r.get('mime'))))
    check(_TREQ and _TREQ[-1]['contents'][0]['parts'][0]['text'] == 'Hello farmer' and 'speechConfig' in json.dumps(_TREQ[-1]['generationConfig']), 'the voice call sends only the reply text')
    _tn = len(_TREQ)
    s, r = post_dash(8186, 'tts', {'text': 'Hello farmer'}, '')
    check(s == 200 and r.get('cached') is True and _b64.b64decode(r['audio']) == b'RIFFsynth' and len(_TREQ) == _tn, 'an identical repeat reply is re-spoken from cache without another voice call ' + str((s, r.get('cached'))))
    _pn = _PPR['n']
    s, r = post_dash(8186, 'tts', {'text': 'boom'}, '')
    check(s == 200 and r.get('voice') == 'piper' and _b64.b64decode(r['audio']) == b'RIFFpiper-mock-wav' and _PPR['n'] == _pn + 1, 'when the gemini voice fails the piper fallback on the voice host answers ' + str((s, r.get('voice'))))
    s, r = post_dash(8186, 'tts', {'text': 'boom'}, '')
    check(s == 200 and r.get('voice') == 'piper' and r.get('cached') is True and _PPR['n'] == _pn + 1, 'the piper-voiced repeat comes from cache without hitting the voice host ' + str((s, r.get('cached'))))
    _PPR['mode'] = 'fail'
    s, r = post_dash(8186, 'tts', {'text': 'boomx'}, '')
    check(s == 200 and r.get('audio') is None, 'when both voices fail, no audio returns so the client falls back to its device voice ' + str((s, r)))
    _pn = _PPR['n']
    s, r = post_dash(8186, 'tts', {'text': 'boom' + 'x' * 400}, '')
    check(s == 200 and r.get('audio') is None and _PPR['n'] == _pn, 'a reply over the piper length limit skips the fallback and uses the device voice ' + str(s))
    s, r = post_dash(8186, 'tts', {'phone': '+919000000002', 'text': 'x'}, 'badkey')
    check(s == 401, 'a wrong farmer key on the voice route is unauthorized ' + str(s))
    s, r = post_dash(8186, 'tts', {'phone': '+919000000002', 'text': 'x'}, 'fk2')
    check(s == 403 and not r.get('audio'), 'a signed-in private farmer gets no server voice: reply text stays on the device ' + str(s))
    _PPR['mode'] = 'fail'  # isolate the gemini cap: piper failing means a capped call must return no audio
    for _i in range(4): post_dash(8186, 'tts', {'text': 'cap check %d' % _i}, '')
    s, r = post_dash(8186, 'tts', {'text': 'cap check 4'}, '')
    check(r.get('audio') is None, 'the voice cap stops a burst (4 per minute) and the client would fall back ' + str(r))
    _PPR['mode'] = 'ok'
    _aud2 = _b64.b64encode(b'x' * 2000).decode()
    _gn = len(_GREQ)
    s, r = post_dash(8186, 'transcribe', {'audio': _aud2, 'lang': 'en', 'mime': 'audio/webm'}, '')
    check(s == 200 and r.get('text') == 'mock gemini transcript' and r.get('stt') == 'gemini', 'sample speech is transcribed by gemini ' + str((s, r)))
    check(len(_GREQ) == _gn + 1 and any('inline_data' in p or 'inlineData' in p for p in _GREQ[-1]['contents'][-1]['parts']) and 'English' in _GREQ[-1]['contents'][-1]['parts'][0]['text'], 'the transcription call sends the audio inline with a transcribe-only prompt')
    s, r = post_dash(8186, 'transcribe', {'audio': _b64.b64encode(b'NOSND' + b'x' * 2000).decode(), 'lang': 'en'}, '')
    check(s == 200 and 'error' in r and _TRN2['n'] == 0, 'gemini reporting no clear speech does not fall through to whisper ' + str((s, r)))
    s, r = post_dash(8186, 'transcribe', {'audio': _b64.b64encode(b'BOOM' + b'x' * 2000).decode(), 'lang': 'en'}, '')
    check(s == 200 and r.get('text') == 'whisper transcript' and r.get('stt') == 'whisper' and _TRN2['n'] == 1, 'a gemini transcription failure falls back to the whisper host ' + str((s, r)))
    _gn = len(_GREQ)
    s, r = post_dash(8186, 'transcribe', {'phone': '+919000000002', 'audio': _aud2, 'lang': 'en'}, 'fk2')
    check(s == 200 and r.get('stt') == 'whisper' and len(_GREQ) == _gn, 'a signed-in private farmer speech never reaches gemini ' + str((s, r)))
    # voice-path chain on a FRESH adapter (port 8190, same mocks): its own honest 6/min transcribe budget, shipped caps unchanged. The call UI's exact per-turn sequence transcribe -> say (same call_id) -> tts, over the dash endpoints with mocked providers (no live quota).
    _genv2 = dict(_genv, PORT='8190', DB_PATH=tempfile.mktemp(suffix='.db'))
    _gp2 = subprocess.Popen([sys.executable, 'adapter.py'], env=_genv2)
    time.sleep(2)
    _cid = 'voice-chain-1'
    def _vchain(aud):
        s, r = post_dash(8190, 'transcribe', {'audio': _b64.b64encode(aud + b'y' * 2000).decode(), 'lang': 'en'}, '')
        assert s == 200 and r.get('text'), (s, r)
        s2, r2 = post_dash(8190, 'say', {'utterance': r['text'], 'call_id': _cid}, '')
        assert s2 == 200, (s2, r2)
        s3, r3 = post_dash(8190, 'tts', {'text': r2.get('say', '')}, '')
        assert s3 == 200, (s3, r3)
        return r, r2, r3
    _t1, _d1, _v1 = _vchain(b'SALEQ')
    check(_t1.get('stt') == 'gemini' and _d1.get('intent') == 'ledger_sale' and 'Save this?' in _d1.get('say', '') and _d1.get('awaiting') is True, 'voice chain: a spoken sale becomes a draft that waits for a yes on the same call ' + str((_t1.get('stt'), _d1.get('intent'), _d1.get('awaiting'))))
    check(_v1.get('audio'), 'voice chain: the draft question is spoken back with server audio ' + str((_v1.get('voice'), _v1.get('cached'))))
    _t2, _d2, _v2 = _vchain(b'YESQQ')
    check(_d2.get('intent') == 'confirm_reply' and 'aved' in _d2.get('say', '') and _d2.get('awaiting') is False, 'voice chain: the spoken yes on the same call saves the sale ' + str((_d2.get('intent'), _d2.get('say', '')[:60])))
    _t3, _d3, _v3 = _vchain(b'BALQQ')
    check(_d3.get('intent') == 'query_balance' and '900' in _d3.get('say', ''), 'voice chain: the spoken balance question answers with the just-saved 900 ' + str(_d3.get('say', '')[:80]))
    _t4, _d4, _v4 = _vchain(b'REMQQ')
    check(_d4.get('intent') == 'set_reminder' and _d4.get('awaiting') is True, 'voice chain: a spoken reminder becomes a draft that waits for a yes ' + str((_d4.get('intent'), _d4.get('awaiting'))))
    _t5, _d5, _v5 = _vchain(b'YESQQ')
    check(_d5.get('intent') == 'confirm_reply' and _d5.get('awaiting') is False, 'voice chain: the spoken yes saves the reminder ' + str(_d5.get('say', '')[:60]))
    s, r = post_dash(8190, 'reminders', {}, '')
    check(s == 200 and any('pay labour' in str(x) for x in r.get('reminders', [])), 'voice chain: the saved reminder is listed on the dashboard ' + str(r)[:120])
    _gp2.terminate(); _gp2.wait()
finally:
    _gp.terminate(); _gp.wait(); _gs.shutdown(); _ls2.shutdown(); _th2.shutdown()

print('call claim tests passed:', ok)

# Voice-cache internals, exercised in-process against the shipped adapter module (not a copy).
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.setdefault('ADAPTER_TOKEN', 'x')
import adapter as _ad
_ad.TTS_CACHE.clear(); _ad.TTS_CACHE_BYTES[0] = 0
_ad.TTS_CACHE_MAX_BYTES = 100
_ad._tts_cache_put(_ad._tts_key('a'), ('audio/wav', b'x' * 60, 'piper'))
_ad._tts_cache_put(_ad._tts_key('b'), ('audio/wav', b'x' * 60, 'piper'))
check(len(_ad.TTS_CACHE) == 1 and _ad._tts_key('b') in _ad.TTS_CACHE and _ad.TTS_CACHE_BYTES[0] == 60, 'the voice cache evicts the oldest entry when its byte budget is exceeded ' + str((_ad.TTS_CACHE_BYTES[0], len(_ad.TTS_CACHE))))
_ad._tts_cache_put(_ad._tts_key('huge'), ('audio/wav', b'x' * 5000, 'piper'))
check(_ad._tts_key('huge') not in _ad.TTS_CACHE, 'an entry bigger than the whole voice-cache budget is never stored')
_k0 = _ad._tts_key('same text')
os.environ['GEN_TTS_VOICE'] = 'OtherVoice'
check(_ad._tts_key('same text') != _k0, 'the voice-cache key covers the configured voice, not the text alone')
del os.environ['GEN_TTS_VOICE']
_ad.GEN_TTS_MODEL = 'other-model'
check(_ad._tts_key('same text') != _k0, 'the voice-cache key covers the configured model, not the text alone')
_ad.TR_URL = 'http://other-host/api/transcribe'
check(_ad._tts_key('same text') != _k0, 'the voice-cache key covers the piper endpoint, not the text alone')
print('voice cache checks passed')

# Loose sale/expense lines: quantity without a price asks for the price, STT slips are tolerated, and nothing is saved before an explicit yes.
os.environ['MODE'] = 'demo'
_pc = [0]
def _say(u, call):
    return _ad._route('/say', {'phone': _ad.DEMO, 'call_id': call, 'utterance': u})
def _count():
    return _ad.DB.execute('select count(*) from transactions where confirmed=1').fetchone()[0]
_c0 = _count()
r = _say('I sold 900 kilogram over rice', 'lr1')
check(r['intent'] == 'ledger_ask' and 'rice' in r['say'] and '900' in r['say'], 'a sale with a quantity, a slip for "of" and no price asks for the total amount ' + str(r))
check(_count() == _c0, 'asking for the price saves nothing')
r = _say('4000 rupees', 'lr1')
check(r['intent'] == 'ledger_sale' and 'Rs 4,000' in r['say'] and 'Save this' in r['say'] and _count() == _c0, 'the price the farmer says next gives a read-back and still waits for yes ' + str(r))
r = _say('yes', 'lr1')
check(_count() == _c0 + 1, 'yes saves the loose sale')
r = _say('I sold 900 kilo of tomato', 'lr2')
check(r['intent'] == 'ledger_ask', 'kilo of tomato without a price asks for it ' + str(r))
r = _say('what is my balance', 'lr2')
check(r['intent'] == 'query_balance', 'a different request replaces the open price question')
r = _say('by 900 kilograms of tomato', 'lr3')
check(r['intent'] == 'ledger_ask' and 'sale or an expense' in r['say'], 'a quantity line with no clear verb asks sale or expense, it never guesses ' + str(r))
r = _say('it was a sale', 'lr3'); r = _say('nine hundred rupees', 'lr3')
check('Rs 900' in r['say'] and 'Save this' in r['say'], 'spoken-word price completes the draft ' + str(r))
r = _say('I sold 900 kilo of tomato', 'lr4'); r = _say('40 rupees per kilo', 'lr4')
check(r['intent'] == 'ledger_ask' and 'total' in r['say'], 'a per-kilo rate is not taken as the total ' + str(r))
r = _say('I sold 900 kilo of tomato', 'lr5'); r = _say('no', 'lr5')
check(r['say'] == 'Okay, not saved.', 'no cancels the price question')
r = _say('मैंने 900 किलो टमाटर बेचे', 'lr6')
check(r['intent'] == 'ledger_ask' and 'टमाटर' not in r['say'] or 'tomato' in r['say'], 'Hindi quantity line without price asks for the price ' + str(r))
r = _say('4000 रुपये', 'lr6')
check('4000' in r['say'] and 'सेव' in r['say'], 'Hindi price completes the draft ' + str(r))
r = _say('I sold 900 kg of tomatoes for 4000', 'lr7')
check(r['intent'] == 'ledger_sale' and 'tomato for Rs 4,000' in r['say'], 'plural item with full price still works ' + str(r))
r = _say('good morning', 'lr8'); check(r['intent'] != 'ledger_ask', 'small talk is not treated as a missing price')
print('loose ledger line checks passed')
