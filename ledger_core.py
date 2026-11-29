"""KisanSaathi ledger core: drafts, spoken confirmation, deterministic sums, reminders, schemes.
Storage is SQLite behind a small adapter. Every query is keyed by farmer_id (tenant isolation).
Models only extract fields. Money is integer paise. Nothing is written as confirmed without an explicit yes."""
import unicodedata, sqlite3, re, uuid, json, base64, hmac, hashlib, struct, os, time
from datetime import date, datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS farmers(id TEXT PRIMARY KEY, phone TEXT UNIQUE NOT NULL, name TEXT, language TEXT DEFAULT 'ml', demo INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS transactions(id TEXT PRIMARY KEY, farmer_id TEXT NOT NULL REFERENCES farmers(id), type TEXT CHECK(type IN('sale','expense')),
  item TEXT NOT NULL, quantity REAL, unit TEXT, amount_paise INTEGER NOT NULL CHECK(amount_paise>=0), date TEXT NOT NULL,
  confirmed INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, call_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS reminders(id TEXT PRIMARY KEY, farmer_id TEXT NOT NULL REFERENCES farmers(id), message TEXT NOT NULL,
  scheduled_at TEXT NOT NULL, status TEXT DEFAULT 'draft', call_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS schemes(id TEXT PRIMARY KEY, name TEXT, benefit TEXT, eligibility TEXT, source_url TEXT, verified_date TEXT, state TEXT, scope_note TEXT);
CREATE TABLE IF NOT EXISTS farmer_totp(phone TEXT PRIMARY KEY, secret_enc TEXT NOT NULL, enrolled INTEGER DEFAULT 0, last_step INTEGER DEFAULT 0, fails INTEGER DEFAULT 0, locked_until INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS call_claims(token_hash TEXT PRIMARY KEY, claimed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS call_mints(token_hash TEXT NOT NULL, minted_at TEXT NOT NULL, ttl_seconds INTEGER NOT NULL, bound INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS call_attempts(token_hash TEXT NOT NULL, attempted_at TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS call_link_farmers(token_hash TEXT PRIMARY KEY, phone TEXT NOT NULL, call_id TEXT, bound_at TEXT);
CREATE TABLE IF NOT EXISTS dialog(call_id TEXT NOT NULL, farmer_id TEXT NOT NULL, kind TEXT, ref_id TEXT, PRIMARY KEY(farmer_id, call_id));
"""
YES = ('yes', 'yeah', 'yep', 'ok', 'okay', 'correct', 'right', 'sheri', 'sari', 'athe', 'ethe', 'haan', 'han', 'ha', 'theek', 'thik', 'sahi', 'हाँ', 'हां', 'ठीक', 'सही', 'जी', 'അതെ', 'ശരി', 'ശരിയാണ്', 'ഓക്കേ', 'ഓകെ', 'ഓക്കെ', 'സേവ്')
NO = ('no', 'not', 'nahi', 'nahin', 'nope', 'mat', 'illa', 'alla', 'venda', 'cancel', 'dont', 'don', 'never', 'नहीं', 'नही', 'मत', 'ना', 'ഇല്ല', 'അല്ല', 'വേണ്ട', 'വേണ്ടാ', 'റദ്ദാക്കൂ')


class _PgDB:
    """Postgres behind the same tiny interface the core uses (execute/commit, dict rows, rowcount). Needs psycopg (free, pip)."""
    def __init__(self, url, fresh_schema=False):
        import psycopg
        from psycopg.rows import dict_row
        self._url, self._fresh = url, fresh_schema
        try: self.c = psycopg.connect(url, row_factory=dict_row, autocommit=False)
        except Exception as e: raise RuntimeError('database connection failed (%s)' % type(e).__name__) from None  # never echo the DSN or password
        if fresh_schema:  # tests only: isolated schema per connection
            sch = 't_' + uuid.uuid4().hex[:12]; self.c.execute('CREATE SCHEMA ' + sch); self.c.execute('SET search_path TO ' + sch)
            import atexit
            def _drop(u=url, s=sch, me=self):  # tests only: always remove the throwaway schema when the process ends
                try: me.c.close()
                except Exception: pass
                try:
                    import psycopg as _p
                    with _p.connect(u, autocommit=True) as _c: _c.execute("SET lock_timeout='5s'"); _c.execute('DROP SCHEMA IF EXISTS %s CASCADE' % s)
                except Exception: pass
            atexit.register(_drop)
            try:
                import signal, sys as _s; signal.signal(signal.SIGTERM, lambda *a: _s.exit(0))  # tests only: terminate() must still run atexit so the schema is dropped
            except Exception: pass
        for stmt in [x for x in SCHEMA.split(';') if x.strip()]: self.c.execute(stmt)
        self.c.commit()
    @staticmethod
    def _tr(sql):
        sql = sql.replace('?', '%s')
        if 'INSERT OR REPLACE INTO dialog' in sql: sql = sql.replace('INSERT OR REPLACE INTO', 'INSERT INTO') + ' ON CONFLICT(farmer_id,call_id) DO UPDATE SET kind=EXCLUDED.kind, ref_id=EXCLUDED.ref_id'
        elif 'INSERT OR REPLACE INTO farmer_totp' in sql: sql = sql.replace('INSERT OR REPLACE INTO', 'INSERT INTO') + ' ON CONFLICT(phone) DO UPDATE SET secret_enc=EXCLUDED.secret_enc, enrolled=0, last_step=0, fails=0, locked_until=0, created_at=EXCLUDED.created_at'
        elif 'INSERT OR REPLACE INTO call_link_farmers' in sql: sql = sql.replace('INSERT OR REPLACE INTO', 'INSERT INTO') + ' ON CONFLICT(token_hash) DO UPDATE SET phone=EXCLUDED.phone, call_id=EXCLUDED.call_id, bound_at=EXCLUDED.bound_at'
        elif 'INSERT OR IGNORE INTO call_claims' in sql: sql = sql.replace('INSERT OR IGNORE INTO', 'INSERT INTO') + ' ON CONFLICT DO NOTHING'
        elif 'INSERT OR REPLACE INTO schemes' in sql: sql = sql.replace('INSERT OR REPLACE INTO', 'INSERT INTO') + ' ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name, benefit=EXCLUDED.benefit, eligibility=EXCLUDED.eligibility, source_url=EXCLUDED.source_url, verified_date=EXCLUDED.verified_date, state=EXCLUDED.state, scope_note=EXCLUDED.scope_note'
        return sql
    def _reconnect(self):
        import psycopg
        from psycopg.rows import dict_row
        try: self.c.close()
        except Exception: pass
        try: self.c = psycopg.connect(self._url, row_factory=dict_row, autocommit=False)
        except Exception as e: raise RuntimeError('database reconnect failed (%s)' % type(e).__name__) from None
    def execute(self, sql, params=()):
        # Neon auto-suspend kills idle connections (AdminShutdown). Reconnect and retry once, but only when no transaction is open, so no earlier statement of an open transaction is silently lost.
        import psycopg
        from psycopg.pq import TransactionStatus
        if not self._fresh and (self.c.closed or self.c.broken): self._reconnect()
        idle = self.c.info.transaction_status == TransactionStatus.IDLE
        try: return self.c.execute(self._tr(sql), params)
        except psycopg.OperationalError:
            if self._fresh or not idle: raise
            self._reconnect()
            return self.c.execute(self._tr(sql), params)
    def commit(self): self.c.commit()
    def rollback(self): self.c.rollback()


def connect(path=':memory:'):
    import os
    if os.environ.get('DATABASE_URL'): return _PgDB(os.environ['DATABASE_URL'], fresh_schema=os.environ.get('KS_PG_FRESH_SCHEMA') == '1')
    c = sqlite3.connect(path, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.executescript(SCHEMA)
    return c


def uid(): return str(uuid.uuid4())
def paise(rupees): return int(round(float(rupees) * 100))
def fmt(p): return 'Rs %s' % ('{:,.2f}'.format(p / 100) if p % 100 else '{:,}'.format(p // 100))


def get_or_create_farmer(db, phone, name=None, language='ml', demo=0):
    r = db.execute('SELECT id FROM farmers WHERE phone=?', (phone,)).fetchone()
    if r: return r['id']
    i = uid(); db.execute('INSERT INTO farmers(id,phone,name,language,demo) VALUES(?,?,?,?,?)', (i, phone, name, language, demo)); db.commit(); return i


# ---- spoken-number words (grounding only) ----
EN = {w: i for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split())}
EN.update({'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90})
EN_MULT = {'hundred': 100, 'thousand': 1000, 'lakh': 100000, 'lakhs': 100000, 'lac': 100000, 'lacs': 100000}
_HI = ('शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस '
       'इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चौवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास '
       'इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर '
       'इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे '
       'इक्यानवे बानवे तिरानवे चौरानवे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे').split()
HI = {w: i for i, w in enumerate(_HI)}
HI.update({'पांच': 5, 'छः': 6, 'छे': 6, 'पन्द्रह': 15, 'डेढ़': 1.5, 'ढाई': 2.5, 'डेढ': 1.5})
HI_MULT = {'सौ': 100, 'सो': 100, 'हज़ार': 1000, 'हजार': 1000, 'लाख': 100000}
# Malayalam: only unambiguous whole-word round forms (hundreds, thousands) plus units; no guessing at agglutinated compounds
ML = {'ഒന്ന്': 1, 'രണ്ട്': 2, 'മൂന്ന്': 3, 'നാല്': 4, 'അഞ്ച്': 5, 'ആറ്': 6, 'ഏഴ്': 7, 'എട്ട്': 8, 'ഒൻപത്': 9, 'ഒമ്പത്': 9, 'പത്ത്': 10,
      'ഇരുപത്': 20, 'മുപ്പത്': 30, 'നാല്പത്': 40, 'അമ്പത്': 50, 'അറുപത്': 60, 'എഴുപത്': 70, 'എൺപത്': 80, 'തൊണ്ണൂറ്': 90,
      'നൂറ്': 100, 'നൂറ്റി': 100, 'ഇരുനൂറ്': 200, 'മുന്നൂറ്': 300, 'നാനൂറ്': 400, 'അഞ്ഞൂറ്': 500, 'അറുനൂറ്': 600, 'എഴുനൂറ്': 700, 'എണ്ണൂറ്': 800, 'തൊള്ളായിരം': 900,
      'ആയിരം': 1000, 'രണ്ടായിരം': 2000, 'മൂവായിരം': 3000, 'നാലായിരം': 4000, 'അയ്യായിരം': 5000, 'ആറായിരം': 6000, 'ഏഴായിരം': 7000, 'എണ്ണായിരം': 8000, 'ഒമ്പതായിരം': 9000, 'പതിനായിരം': 10000, 'ലക്ഷം': 100000}
def _sn_tok(text):
    return re.findall(r'[\w\u0900-\u0D7F]+', unicodedata.normalize('NFC', text or '').lower())
def _spoken_numbers(text):
    """Set of float values the words in `text` spell out. Runs of number words are composed; anything not a number word breaks a run."""
    vals, total, cur, last_small, any_ = set(), 0.0, 0.0, None, False
    def flush():
        nonlocal total, cur, last_small, any_
        if any_:
            v = total + cur
            if v > 0 or True: vals.add(float(v))
        total = cur = 0.0; last_small = None; any_ = False
    for w in _sn_tok(text):
        if w == 'and' and any_: continue
        if w in EN_MULT or w in HI_MULT:
            m = EN_MULT.get(w) or HI_MULT[w]
            if m == 100:
                if not any_: cur = 1.0
                cur = (cur % 100 or cur) * 100 if cur < 100 else cur * 100
            else:
                total += (cur or 1.0) * m; cur = 0.0
            any_ = True; last_small = None; continue
        lang, v = (('en', EN[w]) if w in EN else ('hi', HI[w]) if w in HI else ('ml', ML[w]) if w in ML else (None, None))
        if lang is None: flush(); continue
        if lang == 'ml' and v >= 100:
            flush(); vals.add(float(v)); continue
        if any_ and last_small is not None:
            # English "twenty five": a tens word then a units word composes; every other adjacent pair is two separate numbers
            if not (lang == 'en' and last_small >= 20 and last_small % 10 == 0 and v < 10): flush()
        cur += v; any_ = True; last_small = v
    flush()
    return vals


def _ascii_digits(text):
    return ''.join(str(unicodedata.digit(c)) if c.isdigit() else c for c in (text or ''))  # Devanagari / Malayalam digits -> 0-9


def _numbers_in(text):
    out = set()
    for n in re.findall(r'\d[\d,]*(?:\.\d+)?', _ascii_digits(text)):
        try: out.add(float(n.replace(',', '')))
        except ValueError: pass
    return out | _spoken_numbers(text)


def validate_extraction(ex, transcript):
    """ex is model output. Returns (clean, problem). Numbers must appear in what the farmer said."""
    if not isinstance(ex, dict): return None, 'unclear'
    t = ex.get('type')
    if t not in ('sale', 'expense'): return None, 'type'
    item = (ex.get('item') or '').strip()
    if not item: return None, 'item'
    amt = ex.get('amount_inr')
    try: amt = float(amt)
    except (TypeError, ValueError): return None, 'amount'
    if amt <= 0: return None, 'amount'
    said = _numbers_in(transcript)
    if not any(abs(x - amt) < 1e-9 for x in said): return None, 'amount_not_said'
    q = ex.get('quantity')
    if q is not None:
        try: q = float(q)
        except (TypeError, ValueError): return None, 'quantity'
        if not any(abs(x - q) < 1e-9 for x in said): return None, 'quantity_not_said'
    d = ex.get('date') or None
    return {'type': t, 'item': item.lower()[:60], 'quantity': q, 'unit': ex.get('unit'), 'amount_paise': paise(amt), 'date': d}, None


def make_draft(db, farmer_id, call_id, ex, transcript, today):
    clean, problem = validate_extraction(ex, transcript)
    if problem: return {'ok': False, 'ask': {'amount': 'What was the amount in rupees?', 'amount_not_said': 'I did not catch the amount. Please say the amount again.',
                        'item': 'What item was it?', 'type': 'Was it a sale or an expense?'}.get(problem, 'Please say that again.'), 'problem': problem}
    d = clean['date'] or today.isoformat()
    tid = uid()
    db.execute('INSERT INTO transactions(id,farmer_id,type,item,quantity,unit,amount_paise,date,confirmed,call_id,created_at) VALUES(?,?,?,?,?,?,?,?,0,?,?)',
               (tid, farmer_id, clean['type'], clean['item'], clean['quantity'], clean['unit'], clean['amount_paise'], d, call_id, datetime.now().isoformat()))
    db.execute('INSERT OR REPLACE INTO dialog(call_id,farmer_id,kind,ref_id) VALUES(?,?,?,?)', (call_id, farmer_id, 'txn', tid)); db.commit()
    return {'ok': True, 'draft_id': tid, 'say': readback(clean, d)}


def readback_ml(ex):
    """Manglish sale readback built from the PRD's own sample line. UNVERIFIED Malayalam wording: not reviewed by a native speaker. Sales only; no PRD sample exists for expenses."""
    q = ex.get('quantity'); u = {'kg': 'kilo'}.get(ex.get('unit'), ex.get('unit') or '')
    qty = ('%g %s ' % (q, u)).replace('  ', ' ') if q else ''
    return 'Ningal %s%s, %g rupee-k vitthu. Itu save cheyyatte? Yes athava No parayoo.' % (qty, ex['item'], ex['amount_inr'])


_HI_ITEM = {'onion': 'प्याज', 'tomato': 'टमाटर', 'potato': 'आलू', 'fertilizer': 'खाद'}
def readback_hi(ex):
    """Hindi read-back for typed or spoken Hindi input. Plain wording, not reviewed by a native speaker. Item names without a mapped Hindi word are shown as stored."""
    item = _HI_ITEM.get(ex.get('item'), ex.get('item'))
    if ex.get('type') == 'expense': return 'आपने %g रुपये %s पर खर्च किए। क्या इसे सेव करूँ? हाँ या नहीं बोलिए, या सही रकम बोलिए।' % (ex['amount_inr'], item)
    q = ex.get('quantity'); u = {'kg': 'किलो'}.get(ex.get('unit'), ex.get('unit') or '')
    qty = ('%g %s ' % (q, u)).replace('  ', ' ') if q else ''
    return 'आपने %s%s %g रुपये में बेचा। क्या इसे सेव करूँ? हाँ या नहीं बोलिए, या सही रकम बोलिए।' % (qty, item, ex['amount_inr'])


_LOC = {
 'Okay, not saved.': {'hi': 'ठीक है, सेव नहीं किया।', 'ml': 'ശരി, സേവ് ചെയ്തില്ല.'},
 'Okay, reminder not saved.': {'hi': 'ठीक है, रिमाइंडर सेव नहीं किया।', 'ml': 'ശരി, റിമൈൻഡർ സേവ് ചെയ്തില്ല.'},
 'Please say yes to save, no to cancel, or say the correct amount.': {'hi': 'कृपया सेव के लिए हाँ, रद्द करने के लिए नहीं, या सही रकम बोलिए।', 'ml': 'സേവ് ചെയ്യാൻ അതെ, റദ്ദാക്കാൻ ഇല്ല, അല്ലെങ്കിൽ ശരിയായ തുക പറയൂ.'},
 'Please say only yes to save, no to cancel, or the correct amount.': {'hi': 'कृपया सिर्फ़ सेव के लिए हाँ, रद्द करने के लिए नहीं, या सही रकम बोलिए।', 'ml': 'സേവ് ചെയ്യാൻ അതെ, റദ്ദാക്കാൻ ഇല്ല, അല്ലെങ്കിൽ ശരിയായ തുക മാത്രം പറയൂ.'},
 'I heard more than one amount. Please say yes, or say the one correct amount.': {'hi': 'मैंने एक से ज़्यादा रकम सुनी। हाँ बोलिए, या एक सही रकम बोलिए।', 'ml': 'ഒന്നിലധികം തുക കേട്ടു. അതെ എന്ന് പറയൂ, അല്ലെങ്കിൽ ശരിയായ ഒരു തുക പറയൂ.'},
 'I did not understand. Say a sale, an expense, or ask for your balance.': {'hi': 'मैं समझ नहीं पाया। बिक्री या खर्च बोलिए, या बैलेंस पूछिए।', 'ml': 'മനസ്സിലായില്ല. വിൽപ്പനയോ ചെലവോ പറയൂ, അല്ലെങ്കിൽ ബാലൻസ് ചോദിക്കൂ.'},
 'There is nothing waiting to confirm.': {'hi': 'पुष्टि के लिए कुछ बाकी नहीं है।', 'ml': 'സ്ഥിരീകരിക്കാൻ ഒന്നുമില്ല.'},
 'Nothing is waiting to confirm.': {'hi': 'पुष्टि के लिए कुछ बाकी नहीं है।', 'ml': 'സ്ഥിരീകരിക്കാൻ ഒന്നുമില്ല.'},
}
_LINE = re.compile(r'For (\S+) to (\S+), sales (Rs [\d,.]+), expenses (Rs [\d,.]+), balance (Rs -?[\d,.]+) from (\d+) saved records\.')
def localize(say, lang):
    """Fixed-phrase translation of the keyless demo's replies into Hindi ('hi') or Malayalam ('ml'). Wording is not reviewed by a native speaker. Unknown text and English are returned unchanged."""
    if lang not in ('hi', 'ml') or not say: return say
    if say in _LOC: return _LOC[say][lang]
    m = re.fullmatch(r'You sold (?:([\d.]+) (\S+) )?(.+) for Rs ([\d,.]+) on [\d-]+\. Save this\? Say yes or no, or say the correct amount\.', say)
    if m and lang == 'hi':
        q, u, item, amt = m.groups(); return readback_hi({'type': 'sale', 'item': item, 'quantity': float(q) if q else None, 'unit': u, 'amount_inr': float(amt.replace(',', ''))})
    m = re.fullmatch(r'You spent Rs ([\d,.]+) on (?:([\d.]+) (\S+) )?(.+) on [\d-]+\. Save this\? Say yes or no, or say the correct amount\.', say)
    if m and lang == 'hi':
        amt, q, u, item = m.groups(); return readback_hi({'type': 'expense', 'item': item, 'amount_inr': float(amt.replace(',', ''))})
    m = _LINE.search(say)
    if m:
        a, b, s, e, bal, n = m.groups()
        t = ('%s से %s तक: बिक्री %s, खर्च %s, बैलेंस %s, %s सेव रिकॉर्ड से।' if lang == 'hi' else '%s മുതൽ %s വരെ: വിൽപ്പന %s, ചെലവ് %s, ബാലൻസ് %s, %s സേവ് ചെയ്ത രേഖകളിൽ നിന്ന്.') % (a, b, s, e, bal, n)
        return say[:m.start()].replace('Saved. ', 'सेव हो गया। ' if lang == 'hi' else 'സേവ് ചെയ്തു. ') + t + say[m.end():]
    return say


def readback(c, d):
    verb = 'sold' if c['type'] == 'sale' else 'spent on'
    qty = ('%g %s ' % (c['quantity'], c['unit'] or '')).replace('  ', ' ') if c['quantity'] else ''
    if c['type'] == 'sale': return 'You sold %s%s for %s on %s. Save this? Say yes or no, or say the correct amount.' % (qty, c['item'], fmt(c['amount_paise']), d)
    return 'You spent %s on %s%s on %s. Save this? Say yes or no, or say the correct amount.' % (fmt(c['amount_paise']), qty, c['item'], d)


def _pending(db, farmer_id, call_id):
    r = db.execute('SELECT * FROM dialog WHERE call_id=? AND farmer_id=?', (call_id, farmer_id)).fetchone()
    return r


def respond_to_confirmation(db, farmer_id, call_id, utterance):
    """Yes saves. No discards. A new amount corrects the draft and asks again. Anything else asks again."""
    p = _pending(db, farmer_id, call_id)
    if not p: return {'handled': False}
    import unicodedata
    utterance = unicodedata.normalize('NFC', utterance or '')
    words = re.findall(r'[\w\u0900-\u0D7F]+', utterance.lower())
    yes_w = any(w in YES for w in words); no_w = any(w in NO for w in words)
    nums = [n for n in re.findall(r'\d[\d,]*(?:\.\d+)?', _ascii_digits(utterance))]
    if not nums:
        _sp = _spoken_numbers(utterance)
        if len(_sp) > 1 and yes_w and not no_w: return {'handled': True, 'say': 'I heard more than one amount. Please say yes, or say the one correct amount.'}
        if len(_sp) == 1: nums = ['%g' % next(iter(_sp))]  # a correction spoken in words ("no, nine fifty"); two different numbers is ambiguous, so it is re-asked
    if p['kind'] == 'txn':
        row = db.execute('SELECT * FROM transactions WHERE id=? AND farmer_id=?', (p['ref_id'], farmer_id)).fetchone()
        if not row: return {'handled': False}
        if yes_w and no_w: return {'handled': True, 'say': 'Please say only yes to save, no to cancel, or the correct amount.'}  # "not ok", "no ok": never guess
        newp = paise(nums[0].replace(',', '')) if nums else None
        if nums and (not yes_w or newp != row['amount_paise']):  # a different amount, even with "yes" in front, is a correction and is read back again, never silently saved at the old amount
            db.execute('UPDATE transactions SET amount_paise=? WHERE id=? AND farmer_id=?', (newp, row['id'], farmer_id)); db.commit()
            c = {'type': row['type'], 'item': row['item'], 'quantity': row['quantity'], 'unit': row['unit'], 'amount_paise': newp}
            return {'handled': True, 'say': readback(c, row['date'])}
        if yes_w:
            db.execute('UPDATE transactions SET confirmed=1 WHERE id=? AND farmer_id=?', (row['id'], farmer_id)); db.execute('DELETE FROM dialog WHERE call_id=? AND farmer_id=?', (call_id, farmer_id)); db.commit()
            return {'handled': True, 'saved': row['id'], 'say': 'Saved. %s' % month_line(db, farmer_id, row['date'][:7])}
        if no_w:
            db.execute('DELETE FROM transactions WHERE id=? AND farmer_id=? AND confirmed=0', (row['id'], farmer_id)); db.execute('DELETE FROM dialog WHERE call_id=? AND farmer_id=?', (call_id, farmer_id)); db.commit()
            return {'handled': True, 'say': 'Okay, not saved.'}
        return {'handled': True, 'say': 'Please say yes to save, no to cancel, or say the correct amount.'}
    if p['kind'] == 'rem':
        row = db.execute('SELECT * FROM reminders WHERE id=? AND farmer_id=?', (p['ref_id'], farmer_id)).fetchone()
        if yes_w and no_w: return {'handled': True, 'say': 'Please say only yes to save the reminder or no to cancel.'}
        if yes_w:
            db.execute("UPDATE reminders SET status='pending' WHERE id=? AND farmer_id=?", (row['id'], farmer_id)); db.execute('DELETE FROM dialog WHERE call_id=? AND farmer_id=?', (call_id, farmer_id)); db.commit()
            return {'handled': True, 'say': 'Reminder saved as a note. If this page is open from 9:00 AM India time on that date, it shows a banner and reads it aloud if reading aloud is on. No call, SMS or push is sent.'}
        if no_w:
            db.execute("DELETE FROM reminders WHERE id=? AND farmer_id=? AND status='draft'", (row['id'], farmer_id)); db.execute('DELETE FROM dialog WHERE call_id=? AND farmer_id=?', (call_id, farmer_id)); db.commit()
            return {'handled': True, 'say': 'Okay, reminder not saved.'}
        return {'handled': True, 'say': 'Please say yes to save the reminder or no to cancel.'}
    return {'handled': False}


def summary(db, farmer_id, start, end):
    """Confirmed, undeleted records only. Dates inclusive, ISO strings. Pure SQL."""
    r = db.execute("""SELECT COALESCE(SUM(CASE WHEN type='sale' THEN amount_paise END),0) s, COALESCE(SUM(CASE WHEN type='expense' THEN amount_paise END),0) e, COUNT(*) n
                      FROM transactions WHERE farmer_id=? AND confirmed=1 AND deleted=0 AND date>=? AND date<=?""", (farmer_id, start, end)).fetchone()
    return {'sales': r['s'], 'expenses': r['e'], 'balance': r['s'] - r['e'], 'count': r['n'], 'start': start, 'end': end}


def month_range(ym):
    y, m = map(int, ym.split('-')); first = date(y, m, 1)
    nxt = date(y + (m == 12), (m % 12) + 1, 1)
    return first.isoformat(), (nxt - timedelta(days=1)).isoformat()


def month_line(db, farmer_id, ym):
    s, e = month_range(ym); x = summary(db, farmer_id, s, e)
    return 'For %s to %s, sales %s, expenses %s, balance %s from %d saved records.' % (s, e, fmt(x['sales']), fmt(x['expenses']), fmt(x['balance']), x['count'])


def query_balance(db, farmer_id, period, today):
    if period == 'month': return month_line(db, farmer_id, today.strftime('%Y-%m'))
    x = summary(db, farmer_id, '0000-01-01', '9999-12-31')
    return 'For all saved records, sales %s, expenses %s, balance %s from %d saved records.' % (fmt(x['sales']), fmt(x['expenses']), fmt(x['balance']), x['count'])


def list_records(db, farmer_id, limit=20):
    return [dict(r) for r in db.execute('SELECT id,type,item,quantity,unit,amount_paise,date,confirmed FROM transactions WHERE farmer_id=? AND deleted=0 ORDER BY date DESC, created_at DESC LIMIT ?', (farmer_id, limit))]


def delete_record(db, farmer_id, rid):
    """Soft delete of a confirmed record, only inside the owner's rows."""
    n = db.execute('UPDATE transactions SET deleted=1 WHERE id=? AND farmer_id=? AND deleted=0', (rid, farmer_id)).rowcount; db.commit(); return n == 1


def make_reminder(db, farmer_id, call_id, message, when_iso):
    try: datetime.fromisoformat(when_iso)
    except Exception: return {'ok': False, 'ask': 'Which date should I remind you?'}
    rid = uid()
    db.execute("INSERT INTO reminders(id,farmer_id,message,scheduled_at,status,call_id,created_at) VALUES(?,?,?,?,'draft',?,?)", (rid, farmer_id, message[:200], when_iso, call_id, datetime.now().isoformat()))
    db.execute('INSERT OR REPLACE INTO dialog(call_id,farmer_id,kind,ref_id) VALUES(?,?,?,?)', (call_id, farmer_id, 'rem', rid)); db.commit()
    return {'ok': True, 'say': 'Reminder for %s: %s. Is that right? Say yes or no.' % (when_iso[:10], message)}


def list_reminders(db, farmer_id, limit=50):
    return [dict(r) for r in db.execute("SELECT id,message,scheduled_at,status FROM reminders WHERE farmer_id=? AND status='pending' ORDER BY scheduled_at ASC LIMIT ?", (farmer_id, limit))]


def add_reminder_saved(db, farmer_id, message, when_iso):
    """Dashboard form: the user presses Save on a visible form, which is the confirmation. Stored as a note with a date. KisanSaathi itself sends nothing."""
    message = ' '.join(str(message or '').split())[:200]
    try: d = datetime.fromisoformat(str(when_iso or '')[:10]).date().isoformat()
    except Exception: return {'ok': False, 'error': 'Choose a date.'}
    if not message: return {'ok': False, 'error': 'Write what to remember.'}
    if db.execute("SELECT count(*) AS n FROM reminders WHERE farmer_id=? AND status='pending'", (farmer_id,)).fetchone()['n'] >= 50: return {'ok': False, 'error': 'Too many saved reminders. Delete one first.'}
    rid = uid()
    db.execute("INSERT INTO reminders(id,farmer_id,message,scheduled_at,status,call_id,created_at) VALUES(?,?,?,?,'pending','dash',?)", (rid, farmer_id, message, d, datetime.now().isoformat())); db.commit()
    return {'ok': True, 'id': rid}


def delete_reminder(db, farmer_id, rid):
    n = db.execute("DELETE FROM reminders WHERE id=? AND farmer_id=? AND status='pending'", (rid, farmer_id)).rowcount; db.commit(); return n == 1


# ---- authenticator-code (TOTP, RFC 6238) for the phone flow. Seeds are stored encrypted, never returned after enrollment. ----
TOTP_STEP = 30; TOTP_MAX_FAILS = 5; TOTP_LOCK_SECONDS = 900

class Ring:
    """Server-side key ring. Keys come only from the environment (never the DB). Each sealed value names the key that sealed it, so a key can be rotated by adding the new one and keeping the old one as previous."""
    def __init__(self, current, previous=()):
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives import hashes
        self.keys = {}
        for k in (current,) + tuple(previous):
            kid = hashlib.sha256(b'kid:' + k.encode()).hexdigest()[:8]
            self.keys[kid] = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b'kisansaathi-totp-seed-v1').derive(k.encode())
        self.cur = hashlib.sha256(b'kid:' + current.encode()).hexdigest()[:8]

def seal(ring, plain, aad):
    """AES-256-GCM (the maintained 'cryptography' library), random 96-bit nonce, versioned token 'v1.<keyid>.<hex nonce+ciphertext+tag>'. aad (the farmer phone) is authenticated, so a sealed seed cannot be moved to another farmer."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return 'v1.%s.%s' % (ring.cur, (nonce + AESGCM(ring.keys[ring.cur]).encrypt(nonce, plain, b'ks-totp-v1:' + aad.encode())).hex())

def unseal(ring, token, aad):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    v, kid, body = token.split('.'); raw = bytes.fromhex(body)
    if v != 'v1' or kid not in ring.keys: raise ValueError('seal')
    try: return AESGCM(ring.keys[kid]).decrypt(raw[:12], raw[12:], b'ks-totp-v1:' + aad.encode())
    except Exception: raise ValueError('seal') from None

def totp_code(secret, step):
    h = hmac.new(secret, struct.pack('>Q', step), hashlib.sha1).digest(); o = h[-1] & 15
    return '%06d' % ((struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 1000000)

def totp_enroll_start(db, key, phone):
    """Dashboard-authenticated. Creates a fresh PENDING seed (replaces an earlier pending or enrolled one only when called again with a valid dashboard key). Returns the base32 seed once, for the owner's screen."""
    secret = os.urandom(20)
    db.execute('INSERT OR REPLACE INTO farmer_totp(phone,secret_enc,enrolled,last_step,fails,locked_until,created_at) VALUES(?,?,0,0,0,0,?)', (phone, seal(key, secret, phone), datetime.now().isoformat())); db.commit()
    return base64.b32encode(secret).decode()

def totp_enrolled(db, phone):
    r = db.execute('SELECT enrolled FROM farmer_totp WHERE phone=?', (phone,)).fetchone(); return bool(r and r['enrolled'])

def totp_check(db, key, phone, code, now=None, want_enrolled=True):
    """True only for a correct code in a step not used before. The used-step marker is advanced atomically, so a code heard on the call cannot be replayed. Five wrong codes lock the phone for 15 minutes (stored in the DB, survives restarts)."""
    now = int(now if now is not None else time.time())
    r = db.execute('SELECT * FROM farmer_totp WHERE phone=?', (phone,)).fetchone()
    if not r or bool(r['enrolled']) != want_enrolled or r['locked_until'] > now: return False
    code = str(code or '').strip().replace(' ', '')
    secret = unseal(key, r['secret_enc'], phone); cur = now // TOTP_STEP; hit = None
    if re.fullmatch(r'\d{6}', code):
        for st in (cur - 1, cur, cur + 1):
            if st > r['last_step'] and hmac.compare_digest(totp_code(secret, st), code): hit = st
    if hit is None:
        n = r['fails'] + 1
        db.execute('UPDATE farmer_totp SET fails=?, locked_until=? WHERE phone=?', (0 if n >= TOTP_MAX_FAILS else n, now + TOTP_LOCK_SECONDS if n >= TOTP_MAX_FAILS else 0, phone)); db.commit(); return False
    n = db.execute('UPDATE farmer_totp SET last_step=?, fails=0, enrolled=1 WHERE phone=? AND last_step<?', (hit, phone, hit)).rowcount; db.commit()
    return n == 1


def seed_demo(db, farmer_id, today):
    """Resets only this demo farmer's data. Refuses real (non-demo) farmers."""
    if not db.execute('SELECT demo FROM farmers WHERE id=?', (farmer_id,)).fetchone()['demo']: raise PermissionError('not a demo farmer')
    for t in ('transactions', 'reminders', 'dialog'): db.execute('DELETE FROM %s WHERE farmer_id=?' % t, (farmer_id,))
    m = today.strftime('%Y-%m')
    for ty, it, q, u, a, d in (('sale', 'tomato', 200, 'kg', 4000, 3), ('expense', 'fertilizer', None, None, 500, 5), ('expense', 'labour', None, None, 700, 8)):
        db.execute('INSERT INTO transactions(id,farmer_id,type,item,quantity,unit,amount_paise,date,confirmed,call_id,created_at) VALUES(?,?,?,?,?,?,?,?,1,?,?)',
                   (uid(), farmer_id, ty, it, q, u, a * 100, '%s-%02d' % (m, d), 'seed', datetime.now().isoformat()))
    db.commit()


def short_scope(note, checked):
    """User-facing caveat only. The dataset's research notes (what was and was not verified, outdated figures) stay out of the product."""
    m = re.search(r'How to apply:\s*(.*?)\s*Checked \d{4}-\d{2}-\d{2}', note, re.S)
    how = (' How to apply: ' + m.group(1).strip()) if m else ''
    return ('Informational only: this does not decide your eligibility and cannot say whether an application will be approved.' + how
            + ' This is a saved summary, not a live lookup. Checked %s against the official source. Amounts, limits, deadlines and availability can change and are not confirmed here: check the official source or your bank or Krishi Bhavan.' % checked)


UNSERVED_SCHEMES = {'kerala-karshaka-kshemanidhi', 'soil-health-card', 'midh-kerala'}  # homepage-level or 25 Nov checks only: kept below for later verification, not served


def seed_schemes(db):
    """Source-linked, informational records only (prepared 2026-11-25 from official pages). No unconfirmed amounts. PM-KUSUM is deliberately absent (scheme period listed as ended, open status unconfirmed)."""
    rows = [
     [
      "pm-kisan",
      "PM-KISAN",
      "Rs 6,000 per year per eligible farmer family, paid directly to the bank account in installments.",
      "All landholding farmer families with cultivable land, subject to exclusions: institutional landholders; constitutional post holders, ministers, MPs/MLAs, mayors, district panchayat chairpersons; serving or retired government/PSU employees (except MTS/Class IV/Group D); pensioners with monthly pension Rs 10,000 or more; income-tax payers; registered professionals.",
      "https://www.pmkisan.gov.in/",
      "2026-11-29",
      "national",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: pmkisan.gov.in Farmer Corner, Common Service Centres, or Krishi Bhavan. Beneficiary status can be checked on the same site. Checked 2026-11-25 against the official source; the policy itself may have changed. Eligibility wording comes from the Revised Operational Guidelines. An older FAQ PDF on the same site still mentions a 2-hectare ceiling; that text is outdated and must not be used. Cite the guidelines, not the FAQ."
     ],
     [
      "pmfby",
      "PMFBY",
      "Crop insurance against yield loss from non-preventable natural risks, pre-sowing to post-harvest. Farmer premium is capped at low rates set in scheme guidelines; the balance premium is shared by Central and State governments.",
      "All farmers growing notified crops in notified areas, including sharecroppers and tenant farmers. Voluntary for farmers since Kharif 2020.",
      "https://pmfby.gov.in/faq",
      "2026-11-29",
      "national",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: Banks, Common Service Centres, insurance companies, or the PMFBY portal; Krishi Bhavan can guide. Checked 2026-11-25 against the official source; the policy itself may have changed. Notified crops, areas and enrollment deadlines are state and season specific; never quote a deadline from this record. Per the PMFBY FAQ page at pmfby.gov.in (an older page, not confirmed for the current season): farmer premium 2.0% of sum insured for Kharif foodgrain and oilseeds, 1.5% for Rabi, 5% for annual commercial or horticultural crops, or the actuarial rate if lower. Rates can change each season, so confirm with your bank or Krishi Bhavan."
     ],
     [
      "kcc",
      "Kisan Credit Card (KCC)",
      "Short-term credit for crop cultivation and allied activities (animal husbandry, dairy, fisheries, bee keeping) at concessional interest, with an incentive for timely repayment under the Modified Interest Subvention Scheme.",
      "Farmers including owner cultivators, tenant farmers, oral lessees, sharecroppers, and SHGs/JLGs; allied-activity farmers included. Aadhaar seeding and e-KYC required. Exact documents are set by the lending bank.",
      "https://www.pib.gov.in/PressReleasePage.aspx?PRID=2303716&lang=2&reg=48",
      "2026-11-29",
      "national",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: Bank branches, cooperative banks, PACS. Checked 2026-11-29 against official sources; the policy itself may have changed. Official pages describe several different limits (the overall card limit, the part of a loan that earns the interest subsidy, and the part that needs no collateral), and we could not confirm the exact current-year figures, so no limit, rate or other number is quoted here. Also, RBI issued new KCC Directions on 19 June 2026 that apply only to loans sanctioned from 1 January 2027 and differ by bank type. For current terms see the Press Information Bureau page linked here and RBI's KCC directions at https://www.rbi.org.in/scripts/BS_ViewMasDirections.aspx?id=13525, or ask your bank."
     ],
     [
      "kerala-karshaka-kshemanidhi",
      "Kerala Farmers' Welfare Fund (Kerala Karshaka Kshemanidhi)",
      "Pension and financial assistance for farmers engaged in agriculture and allied sectors in Kerala; a social security scheme.",
      "Farmers engaged in agriculture and allied sectors in Kerala; registration with the Board required.",
      "https://www.kfwfb.kerala.gov.in/",
      "2026-11-25",
      "kerala",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: Online registration on the Board portal; Krishi Bhavan and Akshaya centres assist. Checked 2026-11-25 against the official source; the policy itself may have changed. Established under the Kerala Farmers' Welfare Fund Act (in force 20 Dec 2019; Board formed Oct 2020). Exact pension amount was not verified on the site; leave it blank rather than quoting a figure. The older URL karshakakshemanidhi.kerala.gov.in did not resolve; the current official site is kfwfb.kerala.gov.in."
     ],
     [
      "soil-health-card",
      "Soil Health Card scheme",
      "Soil testing and a Soil Health Card with crop-wise nutrient and fertilizer recommendations, implemented under the RKVY Soil Health & Fertility component.",
      "All farmers; cards issued through state agriculture departments and soil testing laboratories.",
      "https://soilhealth.dac.gov.in/",
      "2026-11-25",
      "national",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: Local Krishi Bhavan or soil testing laboratory. Checked 2026-11-25 against the official source; the policy itself may have changed. Whether testing is free was not verified; charges, if any, are state-specific. Do not claim it is free."
     ],
     [
      "midh-kerala",
      "MIDH / State Horticulture Mission Kerala",
      "Horticulture development assistance for Kerala farmers: planting material, replanting of old plantations, integrated nutrient/pest management, organic farming, water resources, protected cultivation, mushroom cultivation, post-harvest support and training.",
      "Kerala horticulture farmers and farmer groups; some components target groups such as SHGs or women farmer groups.",
      "https://shm.kerala.gov.in/scheme-details/",
      "2026-11-25",
      "kerala",
      "Informational only: this does not decide your eligibility and cannot say whether an application will be approved. How to apply: State Horticulture Mission Kerala, Thiruvananthapuram (contact details on the site); via Krishi Bhavan. Checked 2026-11-25 against the official source; the policy itself may have changed. Specific subsidy rates published on the page may change by year; component availability is subject to current-year approval. Quote the source page rather than fixed numbers."
     ]
    ]
    rows = [r for r in rows if r[0] not in UNSERVED_SCHEMES]  # only entries re-verified from official pages on 2026-11-29 are served
    for r in rows:
        r[7] = short_scope(r[7], r[5]); db.execute('INSERT OR REPLACE INTO schemes VALUES(?,?,?,?,?,?,?,?)', r)
    db.execute("DELETE FROM schemes WHERE id NOT IN (%s)" % ",".join("'%s'" % r[0] for r in rows))
    db.commit()


# Hindi wording for the served schemes. Same facts as the English records, no added numbers or claims.
HI_SCHEMES = {
    'pm-kisan': ('पीएम-किसान', 'पात्र किसान परिवार को प्रति वर्ष 6,000 रुपये, किस्तों में सीधे बैंक खाते में।',
                 'pmkisan.gov.in का Farmer Corner, कॉमन सर्विस सेंटर या कृषि भवन। लाभार्थी की स्थिति उसी साइट पर देखी जा सकती है।'),
    'pmfby': ('पीएमएफबीवाई (फसल बीमा)', 'बुवाई से पहले से कटाई के बाद तक, रोकी न जा सकने वाली प्राकृतिक आपदाओं से उपज के नुकसान के विरुद्ध फसल बीमा। किसान का प्रीमियम योजना के दिशानिर्देशों में तय कम दरों तक सीमित है; बाकी प्रीमियम केंद्र और राज्य सरकारें मिलकर देती हैं।',
              'बैंक, कॉमन सर्विस सेंटर, बीमा कंपनियाँ या PMFBY पोर्टल; कृषि भवन मार्गदर्शन कर सकता है।'),
    'kcc': ('किसान क्रेडिट कार्ड (KCC)', 'फसल की खेती और संबद्ध गतिविधियों (पशुपालन, डेयरी, मत्स्यपालन, मधुमक्खी पालन) के लिए अल्पकालिक ऋण, रियायती ब्याज पर, संशोधित ब्याज सहायता योजना के तहत समय पर चुकाने पर प्रोत्साहन के साथ।',
            'बैंक शाखाएँ, सहकारी बैंक, PACS।'),
}


def scheme_answer(db, key, hi=False):
    r = db.execute('SELECT * FROM schemes WHERE id=?', (key,)).fetchone()
    if not r:
        names = ', '.join(x['name'] for x in db.execute('SELECT name FROM schemes ORDER BY id').fetchall())
        if hi: return 'मेरे पास इनके जाँचे हुए रिकॉर्ड हैं: %s। नाम लेकर पूछें, या अपने कृषि भवन से पूछें।' % names
        return 'I only have checked records for: %s. Ask by name, or ask your Krishi Bhavan.' % names
    if hi and key in HI_SCHEMES:
        name, benefit, how = HI_SCHEMES[key]
        return ('%s: %s स्रोत: %s (हमारी जाँच की तारीख़ %s; स्रोत पेज की अपनी प्रकाशन तिथि अलग हो सकती है)। केवल जानकारी: यह आपकी पात्रता तय नहीं करता और यह नहीं बता सकता कि आवेदन मंज़ूर होगा या नहीं। आवेदन कैसे करें: %s यह सहेजा हुआ सारांश है, लाइव खोज नहीं। आधिकारिक स्रोत से जाँच की तारीख़ %s। राशि, सीमा, अंतिम तारीख़ और उपलब्धता बदल सकती हैं और यहाँ पुष्ट नहीं हैं: आधिकारिक स्रोत, अपने बैंक या कृषि भवन से जाँचें।'
                % (name, benefit, r['source_url'], r['verified_date'], how, r['verified_date']))
    return '%s: %s Source: %s (our check date %s; the source page may carry its own publication date). %s' % (r['name'], r['benefit'], r['source_url'], r['verified_date'], r['scope_note'])


def _ch(token): return hashlib.sha256(('callclaim:' + (token or '')).encode()).hexdigest()
def bind_call_link(db, token, phone, now_iso):
    """Operator-minted link bound to one real farmer: that farmer's private ledger only, and only after the spoken authenticator code. Identity comes from this server-side record, never from the browser or the model."""
    db.execute('INSERT OR REPLACE INTO call_link_farmers(token_hash,phone,call_id,bound_at) VALUES(?,?,NULL,?)', (_ch(token), phone, now_iso)); db.commit()
def call_link_farmer(db, token):
    r = db.execute('SELECT phone FROM call_link_farmers WHERE token_hash=?', (_ch(token),)).fetchone()
    return r['phone'] if r else None
def set_link_call_id(db, token, call_id):
    db.execute('UPDATE call_link_farmers SET call_id=? WHERE token_hash=?', (call_id, _ch(token))); db.commit()
def farmer_for_call(db, call_id):
    r = db.execute('SELECT phone FROM call_link_farmers WHERE call_id=?', (call_id,)).fetchone()
    return r['phone'] if r else None
def call_claimed(db, token):
    return db.execute('SELECT 1 FROM call_claims WHERE token_hash=?', (_ch(token),)).fetchone() is not None
def pending_dialog(db, call_id):
    """Structured, language-neutral draft state for the call page: a dialog row exists only while a draft (txn or reminder) waits for the farmer's yes/no. Clarifying questions never write a row."""
    r = db.execute('SELECT kind, ref_id FROM dialog WHERE call_id=?', (call_id,)).fetchone()
    return {'awaiting': True, 'kind': r['kind']} if r else {'awaiting': False}
class ClaimUncertain(Exception): pass


def claim_call(db, token, max_total, now_iso):
    """Persistent single-use claim, serialised: the table is locked for the whole count+insert (Postgres LOCK TABLE ... EXCLUSIVE, SQLite BEGIN IMMEDIATE), so different tokens racing across connections or instances cannot pass the total cap together. True only for the first claim of a token; false after a restart and once max_total claims exist."""
    try:
        if hasattr(db, 'c'): db.execute('LOCK TABLE call_claims IN EXCLUSIVE MODE')
        else: db.execute('BEGIN IMMEDIATE')
        n = db.execute('INSERT OR IGNORE INTO call_claims(token_hash,claimed_at) SELECT ?,? WHERE (SELECT COUNT(*) FROM call_claims) < ?', (_ch(token), now_iso, max_total)).rowcount
        db.commit()
        return n == 1
    except Exception:
        try: db.rollback()
        except Exception: pass
        raise ClaimUncertain('claim outcome unknown') from None  # a failed write or a lost commit acknowledgment cannot prove the link is unused: the caller must reconcile durably

def log_call_mint(db, token, ttl, bound, now_iso):
    """Durable issuance audit: one row per link minted (hash only, never the token). Written before the link is returned; if this fails the mint is refused."""
    db.execute('INSERT INTO call_mints(token_hash,minted_at,ttl_seconds,bound) VALUES(?,?,?,?)', (_ch(token), now_iso, int(ttl), 1 if bound else 0)); db.commit()

def log_call_attempt(db, token, outcome, detail, now_iso):
    """Durable record of every provider-create attempt: released claims keep their evidence here, so unclaim_call never erases history."""
    db.execute('INSERT INTO call_attempts(token_hash,attempted_at,outcome,detail) VALUES(?,?,?,?)', (_ch(token), now_iso, outcome, (detail or '')[:300])); db.commit()

def unclaim_call(db, token):
    """Release a claim ONLY when the provider deterministically created nothing (a pre-create refusal or a 4xx rejection), so a provider hiccup does not burn the one approved call. Never use on unknown outcomes: a maybe-created call keeps the link burned."""
    db.execute('DELETE FROM call_claims WHERE token_hash=?', (_ch(token),)); db.commit()
