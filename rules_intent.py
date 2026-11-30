"""MOCK STAND-IN for the Groq intent node, used only for the keyless demo. Regex rules: English, plus Manglish, Malayalam and Hindi ledger lines. This is NOT the Vapi/Groq model path."""
import re, unicodedata
import ledger_core as _L

def words_to_digits(utt):
    """Replace a run of spelled-out number words (English, Hindi, some Malayalam) with its digits, only when the run names exactly one value. The result is used for matching only. The original text is still what grounding checks, so an amount the farmer did not say is still refused."""
    toks = list(re.finditer(r"[\w\u0900-\u0D7F]+", utt or ''))
    known = lambda w: unicodedata.normalize('NFC', w).lower() in (set(_L.EN) | set(_L.HI) | set(_L.ML) | set(_L.EN_MULT) | set(_L.HI_MULT))
    out, i, last = [], 0, 0
    while i < len(toks):
        if known(toks[i].group()):
            j = i
            while j + 1 < len(toks) and (known(toks[j + 1].group()) or (toks[j + 1].group().lower() == 'and' and j + 2 < len(toks) and known(toks[j + 2].group()))): j += 1
            vals = _L._spoken_numbers(utt[toks[i].start():toks[j].end()])
            if len(vals) == 1:
                v = next(iter(vals)); out.append(utt[last:toks[i].start()] + (str(int(v)) if v == int(v) else str(v))); last = toks[j].end()
            i = j + 1
        else: i += 1
    return ''.join(out) + (utt or '')[last:]

_MLD = str.maketrans('൦൧൨൩൪൫൬൭൮൯', '0123456789')
_SOLD = r'(vittu|vitt|vikkunnu|vilpana|വിറ്റു|വിറ്റ്|വിൽപ്പന|बेचा|बेची|बेचे|bechaa|becha|bechi)'
_SPENT = r'(chelav|chilav|vangi|vaangi|ചെലവ്|ചെലവായി|വാങ്ങി|खर्च|खरीदा|खरीदी|kharch|kharcha|kharida)'
_UNIT = r'(kg|kilo|kilogram|quintal|ton|litre|ലിറ്റർ|കിലോ|किलो|dozen)'

_UNITMAP = {'kilos': 'kg', 'kilograms': 'kg', 'kilo': 'kg', 'kilogram': 'kg', 'കിലോ': 'kg', 'किलो': 'kg', 'ലിറ്റർ': 'litre'}
_ITEMMAP = {'ulli': 'onion', 'ഉള്ളി': 'onion', 'thakkali': 'tomato', 'tomato': 'tomato', 'തക്കാളി': 'tomato', 'urulakizhangu': 'potato', 'ഉരുളക്കിഴങ്ങ്': 'potato', 'प्याज': 'onion', 'टमाटर': 'tomato', 'आलू': 'potato', 'खाद': 'fertilizer', 'pyaaz': 'onion', 'pyaz': 'onion', 'tamatar': 'tomato', 'aloo': 'potato', 'khaad': 'fertilizer'}

def is_malayalam_input(utt):
    """True only for Malayalam script or Manglish sale verbs. Hindi (Devanagari or romanised) is not Malayalam, so it must not get the Malayalam read-back."""
    t = (utt or '').lower()
    return bool(re.search(r'[\u0d00-\u0d7f]|vittu|vitt\b|vikkunnu|vilpana', t))

def is_hindi_input(utt):
    """Devanagari script or romanised Hindi ledger verbs. Malayalam script wins over this, see the adapter."""
    t = (utt or '').lower()
    return bool(re.search(r'[\u0900-\u097f]|\b(becha|bechaa|bechi|kharch|kharcha|kharida)\b', t))

def input_lang(utt):
    """'ml' for Malayalam script or Manglish sale verbs, 'hi' for Hindi, else None (English or no marker)."""
    if is_malayalam_input(utt): return 'ml'
    if is_hindi_input(utt): return 'hi'
    return None

def parse_ml(utt):
    """Fail closed: Manglish or Malayalam-script ledger line. Returns None unless exactly one digit amount and one clear verb."""
    t = re.sub(r'(rupees?|roopa|rs)-?k\b', r'\1', (utt or '').lower().translate(_MLD))
    sold, spent = re.search(_SOLD, t), re.search(_SPENT, t)
    if bool(sold) == bool(spent): return None
    nums = re.findall(r'\d[\d,]*(?:\.\d+)?', t)
    if not nums: return None
    q = u = None
    mq = re.search(r'(\d[\d,.]*)\s*' + _UNIT, t)
    if mq:
        q = float(mq.group(1).replace(',', '')); u = _UNITMAP.get(mq.group(2), mq.group(2))
        nums = [n for n in nums if n != mq.group(1)]
    if len(nums) != 1: return None
    amount = float(nums[0].replace(',', ''))
    if amount <= 0: return None
    words = [w for w in re.findall(r"[a-z\u0900-\u097f\u0d00-\u0d7f]+", t) if not re.match('(' + _SOLD + '|' + _SPENT + '|' + _UNIT + r'|rupee|roopa|rs$|ഉറുപ്പിക|രൂപ|रुपये|रुपया|रुपए|किए|किया|kiya|kiye|मैंने|ruppe|rupaye|maine|(?:में|पर|को|के|लिए|mein|par)$|njan|ഞാൻ|innu|ഇന്ന്|for$|of$|ente$|എന്റെ|k$|(?:rupa|roopa|rupay|roopay)kku$|(?:ka|ki|ke|का|की|aaj|kal|आज|कल|innale|ഇന്നലെ)$)', w)]  # currency dative (rupakku) and Hindi possessive particles (ka/ki/ke) are not part of the item name; anchored so item words that merely start with these letters are kept
    item = ' '.join(_ITEMMAP.get(w, w) for w in words[:3]) or None
    if not item: return None
    if sold: return {'intent': 'ledger_sale', 'extraction': {'type': 'sale', 'item': item, 'quantity': q, 'unit': u, 'amount_inr': amount}}
    return {'intent': 'ledger_expense', 'extraction': {'type': 'expense', 'item': item, 'amount_inr': amount}}


_ENUNIT = r'(kgs?|kilograms?|kilogrammes?|kilos?|quintals?|tons?|tonnes?|litres?|liters?|dozens?|bags?)'
_STOPW = {'for', 'at', 'today', 'yesterday', 'and', 'please', 'the', 'a', 'an', 'my', 'some', 'rupees', 'rs', 'in', 'to', 'now'}

def _norm_unit(u):
    u = (u or '').lower().strip()
    if re.fullmatch(r'kgs?|kilos?|kilograms?|kilogrammes?', u): return 'kg'
    if re.fullmatch(r'quintals?', u): return 'quintal'
    if re.fullmatch(r'tons?|tonnes?', u): return 'ton'
    if re.fullmatch(r'litres?|liters?', u): return 'litre'
    return _UNITMAP.get(u, u.rstrip('s') if u.endswith('s') and len(u) > 3 else u)

def _norm_item(item):
    """Plain item name: drop filler words, singular for a single word (tomatoes -> tomato)."""
    w = [x for x in re.findall(r"[a-z\u0900-\u097f\u0d00-\u0d7f]+", (item or '').lower()) if x not in _STOPW and not re.fullmatch(_SOLD + '|' + _SPENT + r'|se|ne|ko|hai|hain|है|हैं|था|थे|दिया|दिए|kiya|kiye|किया|किए', x)]
    w = [_ITEMMAP.get(x, x) for x in w[:2]]
    if len(w) == 1:
        x = w[0]
        if x.endswith('oes') and len(x) > 4: x = x[:-2]
        elif x.endswith('s') and not x.endswith('ss') and len(x) > 3 and x not in _ITEMMAP.values(): x = x[:-1]
        w = [x]
    return ' '.join(w)

def parse_partial(utt):
    """A sale or expense that names item and quantity but no price, or a quantity line with no sale/expense word. Never invents an amount or a type: returns what was said and what is missing ('amount' or 'type'). The adapter asks for it and the normal confirm step still follows."""
    t = re.sub(r'\s+', ' ', (utt or '').lower().translate(_MLD)).strip()
    if not t or re.search(r'\bfor\s+(?:rs\.?|₹)?\s*\d', t): return None
    typ = None
    if re.search(_SOLD, t) or re.search(r'\b(?:sold|sole|sould|sell|sale)\b', t): typ = 'sale'
    elif re.search(_SPENT, t) or re.search(r'\b(?:spent|bought|buy|purchased|purchase|buying)\b', t): typ = 'expense'
    mq = re.search(r'(\d[\d,.]*)\s*(' + _ENUNIT[1:-1] + '|' + _UNIT[1:-1] + r')(?![a-z])', t)
    if not mq: return None
    nums = [n for n in re.findall(r'\d[\d,]*(?:\.\d+)?', t) if n != mq.group(1)]
    if nums: return None
    try: q = float(mq.group(1).replace(',', ''))
    except ValueError: return None
    if q <= 0: return None
    u = _norm_unit(mq.group(2))
    rest = t[mq.end():]
    m = re.match(r'\s*(?:(?:of|over|off|ov|on|from)\s+)?([a-z\u0900-\u097f\u0d00-\u0d7f]+(?:\s[a-z\u0900-\u097f\u0d00-\u0d7f]+)?)', rest)
    item = _norm_item(m.group(1)) if m else ''
    if not item:
        words = [w for w in re.findall(r"[a-z\u0900-\u097f\u0d00-\u0d7f]+", t) if not re.match('(' + _SOLD + '|' + _SPENT + '|' + _UNIT + r'|by|buy|bought|sold|spent|i|maine|मैंने|किया|किए|ne|ka|ki|ke|का|की|के|में|को|न|नहीं)$', w) and w not in _STOPW]
        item = _norm_item(' '.join(words[:2]))
    if not item or item.isdigit(): return None
    ex = {'type': typ, 'item': item, 'quantity': q, 'unit': u}
    return {'intent': 'ledger_partial', 'extraction': ex, 'missing': 'type' if not typ else 'amount'}

def type_from_reply(utt):
    t = (utt or '').lower()
    if re.search(_SOLD + r'|\b(?:sold|sale|sell|selling)\b', t): return 'sale'
    if re.search(_SPENT + r'|\b(?:spent|expense|expenses|bought|buy|purchased|purchase|cost)\b', t): return 'expense'
    return None

def ask_text(ex, missing, utt=''):
    hi = is_hindi_input(utt) and not is_malayalam_input(utt)
    q = ('%g %s ' % (ex['quantity'], ('किलो' if hi and ex.get('unit') == 'kg' else ex.get('unit')) or '')).replace('  ', ' ') if ex.get('quantity') else ''
    if missing == 'type':
        return ('यह बिक्री थी या खर्च? बोलिए: बिक्री, या खर्च।' if hi else 'Was it a sale or an expense? Say sale or expense.')
    if ex.get('type') == 'expense':
        return ('%s%s पर कुल कितने रुपये खर्च हुए? रकम बोलिए।' % (q, ex['item']) if hi else 'How much did you spend in total, in rupees, on %s%s?' % (q, ex['item']))
    return ('%s%s कितने रुपये में बेचा? कुल रकम बोलिए।' % (q, ex['item']) if hi else 'What was the total amount in rupees you got for %s%s? Say the amount.' % (q, ex['item']))

_MON = {m: i + 1 for i, m in enumerate('january february march april may june july august september october november december'.split())}
_MON.update({m[:3]: i for m, i in list(_MON.items())}); _MON['sept'] = 9
def parse_when(t, today):
    """Date words to an ISO date, or None. Never guesses: a missing or odd date returns None so the farmer is asked."""
    import datetime as _d
    t = (t or '').lower()
    m = re.search(r'\b(20\d\d)-(\d\d)-(\d\d)\b', t)
    try:
        if m: return _d.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        if re.search(r'\bday after tomorrow\b', t): return (today + _d.timedelta(days=2)).isoformat()
        if re.search(r'\btomorrow\b', t): return (today + _d.timedelta(days=1)).isoformat()
        if re.search(r'\btoday\b', t): return today.isoformat()
        mo = '|'.join(sorted(_MON, key=len, reverse=True))
        yr = r'(?:,?\s+(20\d\d)\b)?'
        m = re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(' + mo + r')\b' + yr, t) or None
        if m: d, mon, ey = int(m.group(1)), _MON[m.group(2)], m.group(3)
        else:
            m = re.search(r'\b(' + mo + r')\s+(\d{1,2})(?:st|nd|rd|th)?\b' + yr, t)
            if not m: return None
            mon, d, ey = _MON[m.group(1)], int(m.group(2)), m.group(3)
        if ey:  # explicit year: use exactly that year; a past date or an impossible one (29 Feb in a common year) is asked again, never moved
            c = _d.date(int(ey), mon, d)
            return c.isoformat() if c >= today else None
        y = today.year; c = _d.date(y, mon, d)  # ValueError (29 Feb in a common year) means ask, never guess a leap year
        if c < today: c = _d.date(y + 1, mon, d)
        return c.isoformat()
    except ValueError: return None

_DEV = str.maketrans('०१२३४५६७८९', '0123456789')
_REMV = ['റിമൈൻഡർ', 'ഓർമ്മിപ്പിക്കൂ', 'ഓർമ്മിപ്പിക്കുക', 'ഓർമ്മപ്പെടുത്തൂ', 'ഓർമ്മപ്പെടുത്തുക', 'ഓർമിപ്പിക്കൂ', 'ormippikkuka', 'ormippikku', 'ormippikkanam', 'ormapeduthu',
         'याद दिला दो', 'याद दिलाओ', 'याद दिलाना', 'रिमाइंडर', 'yaad dila do', 'yaad dilao', 'yaad dilana']
_MLMON = {'ജനുവരി': 'january', 'ഫെബ്രുവരി': 'february', 'മാർച്ച്': 'march', 'ഏപ്രിൽ': 'april', 'മേയ്': 'may', 'മെയ്': 'may', 'ജൂൺ': 'june', 'ജൂലൈ': 'july', 'ഓഗസ്റ്റ്': 'august',
          'സെപ്റ്റംബർ': 'september', 'ഒക്ടോബർ': 'october', 'നവംബർ': 'november', 'ഡിസംബർ': 'december',
          'जनवरी': 'january', 'फरवरी': 'february', 'मार्च': 'march', 'अप्रैल': 'april', 'मई': 'may', 'जून': 'june', 'जुलाई': 'july', 'अगस्त': 'august',
          'सितंबर': 'september', 'अक्टूबर': 'october', 'नवंबर': 'november', 'दिसंबर': 'december'}
# "kal"/"कल" and "parso" mean both yesterday and tomorrow, so they are never turned into a date: the farmer is asked.
_RELW = [('മറ്റന്നാൾ', ' day after tomorrow '), ('mattannal', ' day after tomorrow '), ('നാളെ', ' tomorrow '), ('naale', ' tomorrow '), ('ഇന്ന്', ' today '), ('आज', ' today '), ('aaj', ' today ')]
def canon(t):
    t = (t or '').lower().translate(_MLD).translate(_DEV)
    for k, v in _MLMON.items(): t = t.replace(k, ' ' + v + ' ')
    for k, v in _RELW: t = t.replace(k, v)
    return t
def has_remind_word(utt):
    t = (utt or '').lower()
    return any(v in t for v in _REMV)
def reminder_parts(txt, today):
    """(message, ISO date or None) from English, Malayalam, Manglish or Hindi text. Fail closed on the date."""
    t = re.sub(r'\bremind(?:er)?\b(?:\s+me)?(?:\s+(?:to|about|of))?', ' ', canon(txt))
    when = parse_when(t, today)
    for v in _REMV: t = t.replace(v, ' ')
    mo = '|'.join(sorted(_MON, key=len, reverse=True))
    t = re.sub(r'\b(on|by|for)?\s*(\d{1,2}(st|nd|rd|th)?\s+(of\s+)?(' + mo + r')(,?\s+20\d\d)?|(' + mo + r')\s+\d{1,2}(st|nd|rd|th)?(,?\s+20\d\d)?|20\d\d-\d\d-\d\d|day after tomorrow|tomorrow|today)\b', ' ', t)
    t = re.sub(r'(?<![\w])-?nu(?![\w])|വെക്കൂ|വെക്കുക|വെക്കു|\bvekku(?:ka)?\b', ' ', t)
    t = re.sub(r'\s*\b(on|by|for)\b\s*$', '', ' '.join(t.split()))
    t = ' '.join(t.split()).strip(' ,.')
    for p in ('को ', 'ko '): t = t[len(p):] if t.startswith(p) else t
    for p in (' की', ' का', ' के लिए', ' ki', ' ko'): t = t[:-len(p)] if t.endswith(p) else t
    return t.strip(' ,.'), when
def parse(utt, waiting):
    utt = words_to_digits(utt)
    if not waiting and has_remind_word(utt): return {'intent': 'set_reminder', 'text': utt}
    r = parse_ml(utt)
    if r and not waiting: return r
    t = (utt or '').lower().strip()
    if waiting and (any(w in set(_L._sn_tok(t)) for w in (*_L.YES, *_L.NO)) or re.search(r'\b(yes|yeah|ok|okay|correct|no|cancel|nope)\b', t) or re.fullmatch(r'\D*\d[\d,.]*\D*', t)):
        return {'intent': 'confirm_reply'}
    m = re.search(r'\bremind(?:er)?\b(?:\s+me)?(?:\s+(?:to|about|of))?\s*(.*)', t)
    if m and not waiting: return {'intent': 'set_reminder', 'text': t}
    m = re.search(r'\b(?:sold|sole|sould|sell)\s+(?:(\d[\d,.]*)\s*(kg|kgs|kilo|kilos|kilogram|kilograms|kilogramme|kilogrammes|quintals?|tons?|tonnes?|litres?|liters?|l|dozens?|bags?)\s+)?(?:(?:of|over|off|ov|on)\s+)?([a-z ]+?)\s+(?:for)\s+(?:rs\.?|₹)?\s*(\d[\d,.]*)', t)
    if m:
        q, u, item, a = m.groups(); u = _norm_unit(u); item = _norm_item(item); return {'intent': 'ledger_sale', 'extraction': {'type': 'sale', 'item': item.strip(), 'quantity': float(q.replace(',', '')) if q else None, 'unit': u, 'amount_inr': float(a.replace(',', ''))}}
    m = re.search(r'spent\s+(?:rs\.?|₹)?\s*(\d[\d,.]*)\s*(?:rupees?|rs)?\s+on\s+([a-z ]+)', t)
    if m:
        a, item = m.groups(); return {'intent': 'ledger_expense', 'extraction': {'type': 'expense', 'item': item.strip(), 'amount_inr': float(a.replace(',', ''))}}
    if re.search(r'balance|total sales|earn|how much.*(spend|spent)|ethra\s+(kitt?h?i|labham|undu|chelav|chilav)|ബാലൻസ്|എത്ര\s*(കിട്ടി|ചെലവ്|ലാഭം)', t): return {'intent': 'query_balance', 'period': 'all' if re.search(r'total|all\b|aake|ആകെ', t) else 'month'}
    if re.search(r'pm.?kisan|പിഎം\s*കിസാൻ|പി\.?\s*എം\.?\s*കിസാൻ|पी\.?\s*एम\.?\s*किसान|प्रधानमंत्री\s*किसान', t): return {'intent': 'scheme_query', 'scheme': 'pm-kisan'}
    if re.search(r'pmfby|crop insurance|വിള\s*ഇൻഷുറൻസ്|फसल\s*बीमा|फ़सल\s*बीमा|पी\.?\s*एम\.?\s*एफ\.?\s*बी\.?\s*वाई', t): return {'intent': 'scheme_query', 'scheme': 'pmfby'}
    if re.search(r'kshemanidhi', t): return {'intent': 'scheme_query', 'scheme': 'kerala-karshaka-kshemanidhi'}
    if re.search(r'kisan credit|\bkcc\b|കിസാൻ\s*ക്രെഡിറ്റ്|किसान\s*क्रेडिट|केसीसी', t): return {'intent': 'scheme_query', 'scheme': 'kcc'}
    if re.search(r'\bloans?\b|\bborrow(?:ing)?\b|कर्ज़?|ऋण|ലോൺ|വായ്പ', t): return {'intent': 'scheme_query', 'scheme': 'kcc'}
    if re.search(r'soil health', t): return {'intent': 'scheme_query', 'scheme': 'soil-health-card'}
    if re.search(r'horticulture mission|\bmidh\b', t): return {'intent': 'scheme_query', 'scheme': 'midh-kerala'}
    if re.search(r'\bschemes?\b|kusum|\byojana\b|പദ്ധതി|paddhathi', t): return {'intent': 'scheme_query', 'scheme': ''}
    # Hindi 'योजना' also means a personal plan: list schemes only when it is an inquiry, never for 'I made a plan' style sentences
    if 'योजना' in t and not re.search(r'योजना\s*(?:बना|बन\s|बनाई|बनाया|बनाऊँ|बनाऊं|बनाना|बनाने|बनाते|बनी)', t) and (re.search(r'कौन|कोई|क्या|कितन|बता|जानकारी|लाभ|आवेदन|सरकारी|सूची|के बारे|मिलत|मिलेग', t) or len(t.split()) <= 2): return {'intent': 'scheme_query', 'scheme': ''}
    return {'intent': 'other'}


# ---- small talk (rule based, NOT a language model) ----
_CAN = 'I can note your sales and expenses, tell you your balance, and explain government schemes. What would you like to do?'
_NAME = re.compile(r"(?:my name is|i am called|i'm called|this is|i am|i'm|mera naam|मेरा नाम|ente peru|എന്റെ പേര്)\s+([A-Za-z\u0900-\u097F\u0D00-\u0D7F]{2,24})(?:\s+(?:hai|है|aanu|ആണ്))?", re.I)
_NOTNAME = {'a', 'an', 'the', 'fine', 'good', 'ok', 'okay', 'well', 'here', 'sorry', 'happy', 'not', 'doing', 'farmer', 'from', 'going', 'looking', 'trying', 'want', 'new', 'very', 'so', 'back', 'ready'}
_GREET = re.compile(r"\b(hi|hii+|hello|hey|namaste|namaskar|namaskaram|good\s+(?:morning|afternoon|evening|night))\b|नमस्ते|नमस्कार|हेलो|हैलो|നമസ്കാരം|ഹലോ|ഹായ്", re.I)
def smalltalk(utt):
    """Short, fixed replies for greetings, a stated name, thanks, goodbye, 'who are you' and 'what can you do'. Returns None for anything else. Rules only: it does not understand free conversation."""
    t = (utt or '').strip()
    if not t or len(t) > 160: return None
    low = t.lower()
    m = _NAME.search(t)
    if m and m.group(1).lower() not in _NOTNAME:
        n = m.group(1); n = n[:1].upper() + n[1:] if n.isascii() else n
        return 'Nice to meet you, %s. %s' % (n, _CAN)
    if re.search(r"\bhow are you\b|\bhow r u\b|\bkaise ho\b|\bsukham\b|\bsughamano\b|कैसे हो|സുഖമാണോ", low): return "I am doing well, thank you. How can I help with your farm money today?"
    if re.search(r"\bthank(s| you)?\b|\bdhanyavad\b|धन्यवाद|നന്ദി|\bnanni\b", low): return "You are welcome."
    if re.search(r"\b(bye|goodbye|good bye|see you|alvida)\b|अलविदा|ബൈ", low): return "Goodbye. Tap Open call whenever you need me."
    if re.search(r"who are you|what are you|your name|aap kaun|नाम क्या|what can you do|what do you do|can you help|\bhelp\b|how do(es)? (this|it) work|कैसे काम", low): return "I am KisanSaathi, a farm helper. " + _CAN
    if _GREET.search(t) and len(t.split()) <= 6:
        if is_hindi_input(t) and not is_malayalam_input(t): return "नमस्ते! मैं किसानसाथी हूँ। बिक्री या खर्च बताइए, या बैलेंस पूछिए।"
        if re.search(r'[\u0D00-\u0D7F]', t): return "നമസ്കാരം! ഞാൻ കിസാൻസാഥി. വിൽപ്പനയോ ചെലവോ പറയൂ, അല്ലെങ്കിൽ ബാലൻസ് ചോദിക്കൂ."
        return "Hello! I am KisanSaathi. " + _CAN
    if re.search(r"\b(weather|rain|forecast|monsoon|crop (?:guide|advice)|which crop|pest|disease|fertili[sz]er (?:to use|advice)|market price|mandi price)\b", low):
        return "I cannot answer weather, crop advice or market prices yet. " + _CAN
    return None
