"""HTTP adapter n8n calls. Stdlib only. Env: ADAPTER_TOKEN (required), DB_PATH (default ledger.db), DEMO_PHONE.
Farmer identity comes from the call's phone number or a demo id, never from model output."""
import os, json, hmac, hashlib, time, re, threading, base64
LOCK = threading.Lock()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import date, datetime, timezone, timedelta
import ledger_core as L, rules_intent as RI
DB = L.connect(os.environ.get('DB_PATH', 'ledger.db')); L.seed_schemes(DB)
TOKEN = os.environ.get('ADAPTER_TOKEN', '')
SCHEMES_ON = os.environ.get('SCHEMES_ON') == '1'  # default OFF: scheme answers stay disabled on hosted demo
SCHEMES_OFF_MSG = 'Scheme answers are switched off in this demo.'
DEMO = os.environ.get('DEMO_PHONE', '+910000000000')
MODE = os.environ.get('MODE', 'live')  # 'demo' = isolated demo farmer only; 'live' = real caller identity required; 'hybrid' = public labelled SAMPLE farmer (no key) plus real per-farmer keyed access
PHONE_RE = re.compile(r'^\+[1-9]\d{7,14}$')
SEEN = {}  # toolCallId -> (time, result): replay returns the cached result and never re-executes
def check_phone(p):
    if MODE == 'demo': return DEMO  # demo mode ignores any supplied identity, one isolated demo farmer
    if not isinstance(p, str) or not PHONE_RE.match(p) or p == DEMO: raise ValueError('identity')
    return p
DASH_SECRET = os.environ.get('DASH_SECRET', '')
def dash_key(phone): return hmac.new((DASH_SECRET or TOKEN).encode(), ('dash:' + phone).encode(), hashlib.sha256).hexdigest()[:32]
def today(): return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()  # India Standard Time: the server clock is UTC and would date records after midnight IST as yesterday
if MODE == 'demo':  # first start of a fresh demo (e.g. docker compose up): labelled sample rows so the main screen is not empty
    try:
        _df = L.get_or_create_farmer(DB, DEMO, demo=1)
        if not DB.execute('SELECT 1 FROM transactions WHERE farmer_id=? LIMIT 1', (_df,)).fetchone(): L.seed_demo(DB, _df, today())
    except Exception as _e: print('demo seed skipped:', type(_e).__name__, flush=True)
def route(path, b):
    with LOCK:
        try:
            r = _route(path, b)
            if path == '/say' and isinstance(r, dict):
                _f = L.get_or_create_farmer(DB, b['phone'], demo=1 if b['phone'] == DEMO else 0); r['awaiting'] = bool(L._pending(DB, _f, b.get('call_id') or 'nocall'))
            return r
        except Exception:
            try: DB.rollback()
            except Exception: pass
            raise

LLM_KEY = os.environ.get('SARVAM_API_KEY', ''); LLM_ON = os.environ.get('LLM_ON') == '1' and bool(LLM_KEY)
LLM_MODEL = os.environ.get('LLM_MODEL', 'glm5.3-flash'); LLM_LOG = []; LLM_HIST = {}
LLM_URL = (os.environ.get('KS_LLM_URL') if os.environ.get('KS_TEST_MODE') == '1' else None) or 'https://api.sarvam.ai/v2/chat/completions'
LLM_SYSTEM = ("You are KisanSaathi, a friendly voice helper for Indian farmers. You are an AI, not a person. Reply in the language the farmer used: English or Hindi (Malayalam only if they write Malayalam). Keep it to at most two short, plain sentences, because the answer is read aloud. "
    "You can chat politely. You must NOT give farming, crop, pest, plant-health, soil, fertiliser, medical, legal, weather, market-price or government-scheme advice or facts: say you cannot help with that and suggest the local Krishi Vigyan Kendra or Krishi Bhavan. "
    "You cannot save, change or delete anything yourself, so never say that something was saved, recorded or deleted. If the farmer wants to note a sale or expense, tell them to say it like: I sold 50 kg onion for 900 rupees.")
# Grounded farming guidance: fixed text from named official/institutional pages, read on 28 Nov 2026. No model is involved, so nothing here is generated.
FARM_KB = [
 {'id': 'tomato_yellow', 'crop': r"tomato|[टत]मा(?:टर|टो|चर)|टमेटो", 'issue': r"yellow|पील", 'no': r"curl|मुड़|मरोड़",  # तमाचर (dental त) added 29 Nov: observed live Whisper mis-hearing of टमाटर
  'src': 'TNAU Agritech Portal, tomato deficiencies and disorders',
  'sources': [{'name': 'TNAU: tomato nitrogen', 'url': 'https://www.agritech.tnau.ac.in/horticulture/plant_nutri/tomato_nitro.html'}, {'name': 'TNAU: tomato sulphur', 'url': 'https://www.agritech.tnau.ac.in/horticulture/plant_nutri/tomato_sul.html'}, {'name': 'TNAU: tomato magnesium', 'url': 'https://www.agritech.tnau.ac.in/horticulture/plant_nutri/tomato_magnes.html'}, {'name': 'TNAU: tomato iron', 'url': 'https://www.agritech.tnau.ac.in/horticulture/plant_nutri/tomato_iro.html'}],
  'en': "TNAU's tomato pages list look-alike causes of yellow leaves: nitrogen, sulphur, magnesium or iron lack. To narrow it down: is the yellowing on the older lower leaves, or on the young top leaves? Please also show a leaf to your Krishi Vigyan Kendra or Krishi Bhavan before treating.",
  'hi': "टीएनएयू के टमाटर पन्नों में पीली पत्तियों के मिलते-जुलते कारण बताए गए हैं: नाइट्रोजन, सल्फर, मैग्नीशियम या लोहे की कमी। समझने के लिए बताइए: पीलापन नीचे की पुरानी पत्तियों पर है या ऊपर की नई पत्तियों पर? इलाज से पहले पत्ती कृषि विज्ञान केंद्र या कृषि भवन को भी दिखाएँ।",
  'ask': True,
  'details_en': "TNAU's tomato pages describe several look-alike causes of yellow leaves. Nitrogen lack: older leaves turn yellowish green first and the plant looks pale and thin. Sulphur lack looks somewhat similar, but the younger leaves are affected and become stiff and curled downward. Magnesium lack: yellow between the veins with green leaf margins, starting on older leaves and moving up from the base. Iron lack: the veins stay green and the area between them turns yellow, on small young leaves. Because these overlap, I cannot tell which one it is from words alone. Please show a fresh leaf to your Krishi Vigyan Kendra or Krishi Bhavan before treating.",
  'details_hi': "टीएनएयू के टमाटर पन्नों में पीली पत्तियों के कई मिलते-जुलते कारण बताए गए हैं। नाइट्रोजन की कमी: पुरानी पत्तियाँ पहले पीली-हरी होती हैं और पौधा फीका और पतला दिखता है। सल्फर की कमी कुछ-कुछ ऐसी ही दिखती है, पर उसमें नई पत्तियाँ प्रभावित होती हैं और अकड़कर नीचे की ओर मुड़ जाती हैं। मैग्नीशियम की कमी: नसों के बीच पीलापन और किनारे हरे, यह पुरानी पत्तियों से शुरू होकर नीचे से ऊपर बढ़ता है। लोहे की कमी: नसें हरी रहती हैं और उनके बीच का हिस्सा पीला होता है, छोटी नई पत्तियों पर। ये लक्षण आपस में मिलते हैं, इसलिए सिर्फ़ बताने से मैं पक्का नहीं कह सकता। इलाज से पहले ताज़ी पत्ती कृषि विज्ञान केंद्र या कृषि भवन को दिखाएँ।",
  'fu': {'old': {'en': "Yellow on the older, lower leaves fits TNAU's description of nitrogen lack (yellowish green leaves, pale plant) or magnesium lack (yellow between the veins with green edges, moving up from the base). I cannot tell which from words alone, so please show a leaf to your Krishi Vigyan Kendra or Krishi Bhavan.",
                 'hi': "नीचे की पुरानी पत्तियों का पीलापन टीएनएयू के बताए नाइट्रोजन की कमी (पीली-हरी पत्तियाँ, फीका पौधा) या मैग्नीशियम की कमी (नसों के बीच पीलापन, किनारे हरे, नीचे से ऊपर बढ़ता) से मिलता है। सिर्फ़ बताने से मैं पक्का नहीं कह सकता, इसलिए पत्ती कृषि विज्ञान केंद्र या कृषि भवन को दिखाएँ।"},
        'young': {'en': "Yellow on the young top leaves fits TNAU's description of sulphur lack (leaves stiff and curled downward) or iron lack (veins stay green, yellow between them, small leaves). The pages also say sulphur lack can look like nitrogen lack. I cannot tell which from words alone, so please show a leaf to your Krishi Vigyan Kendra or Krishi Bhavan.",
                  'hi': "ऊपर की नई पत्तियों का पीलापन टीएनएयू के बताए सल्फर की कमी (पत्तियाँ अकड़कर नीचे मुड़ना) या लोहे की कमी (नसें हरी, बीच में पीला, छोटी पत्तियाँ) से मिलता है। पन्नों में यह भी है कि सल्फर की कमी नाइट्रोजन जैसी दिख सकती है। सिर्फ़ बताने से मैं पक्का नहीं कह सकता, इसलिए पत्ती कृषि विज्ञान केंद्र या कृषि भवन को दिखाएँ।"}}},
 {'id': 'tomato_curl', 'crop': r"tomato|[टत]मा(?:टर|टो|चर)|टमेटो", 'issue': r"curl|मुड़|मरोड़",
  'src': 'Access Agriculture factsheet, produced by MSSRF', 'url': 'https://www.accessagriculture.org/managing-tomato-leaf-curl-virus', 'sources': [{'name': 'Access Agriculture / MSSRF: tomato leaf curl', 'url': 'https://www.accessagriculture.org/managing-tomato-leaf-curl-virus'}],
  'en': "Tomato leaf curl is a virus spread by whiteflies, and no product cures it, so prevention matters. A net house for the nursery and a border of cereal crops around the field help keep whiteflies out. I cannot confirm the disease from words alone, so please show a leaf to your Krishi Vigyan Kendra or Krishi Bhavan. Source: Access Agriculture factsheet by MSSRF.",
  'hi': "टमाटर का पत्ता मरोड़ (लीफ कर्ल) एक वायरस है जो सफ़ेद मक्खी से फैलता है, और कोई दवा इसे ठीक नहीं करती, इसलिए बचाव ज़रूरी है। नर्सरी के लिए नेट हाउस और खेत के चारों ओर अनाज की फ़सल की बॉर्डर सफ़ेद मक्खी को दूर रखने में मदद करती है। सिर्फ़ बताने से मैं बीमारी पक्की नहीं कर सकता, इसलिए पत्ती कृषि विज्ञान केंद्र या कृषि भवन को दिखाएँ। स्रोत: एक्सेस एग्रीकल्चर फैक्टशीट, एमएसएसआरएफ।"},
 {'id': 'rice_yellow', 'crop': r"rice|paddy|धान|चावल", 'issue': r"yellow|पील",
  'src': 'ICAR-CCARI Goa, rice crop guide', 'url': 'https://ccari.res.in/dss/rice.html', 'sources': [{'name': 'ICAR-CCARI Goa: rice nutrient deficiency', 'url': 'https://ccari.res.in/dss/rice.html'}],
  'en': "From the ICAR-CCARI rice guide: if the older leaves turn yellow first, in a V shape, and the whole plant looks yellowish green, it can be nitrogen deficiency. It often shows at tillering and panicle initiation. Sulphur deficiency looks similar but shows first on the younger leaves. A leaf colour chart reading helps decide when to top-dress nitrogen. I cannot be sure from words alone, so please ask your Krishi Vigyan Kendra or Krishi Bhavan before treating. Source: ICAR-CCARI.",
  'hi': "आईसीएआर-सीसीएआरआई की धान गाइड के अनुसार: अगर पुरानी पत्तियाँ पहले V आकार में पीली हों और पूरा पौधा पीला-हरा दिखे, तो यह नाइट्रोजन की कमी हो सकती है, जो अक्सर कल्ले फूटने और बाली बनने की अवस्था में दिखती है। सल्फर की कमी मिलती-जुलती दिखती है, पर वह पहले नई पत्तियों पर आती है। नाइट्रोजन कब डालनी है, यह तय करने में लीफ कलर चार्ट मदद करता है। सिर्फ़ बताने से मैं पक्का नहीं कह सकता, इसलिए इलाज से पहले कृषि विज्ञान केंद्र या कृषि भवन से पूछें। स्रोत: आईसीएआर-सीसीएआरआई।"},
 {'id': 'coconut_yellow', 'crop': r"coconut|नारियल", 'issue': r"yellow|पील",
  'src': 'Kerala Agricultural University, KAU Agri Infotech Portal, coconut root wilt', 'url': 'http://celkau.in/crops/plantation/coconut/rootwilt.php', 'sources': [{'name': 'KAU: coconut root wilt', 'url': 'http://celkau.in/crops/plantation/coconut/rootwilt.php'}],
  'en': "From the Kerala Agricultural University coconut guide: yellowing of the older fronds, together with limp leaflets that curve inward and shedding of buttons and young nuts, are signs of root wilt disease. Yellowing alone does not prove it. For suspected palms the guide advises controlling pests and diseases and good manuring and farm practice. Please have your Krishi Bhavan or Krishi Vigyan Kendra look at the palm. Source: KAU Agri Infotech Portal.",
  'hi': "केरल कृषि विश्वविद्यालय की नारियल गाइड के अनुसार: पुरानी पत्तियों का पीला पड़ना, ढीली पत्तियाँ जो अंदर की ओर मुड़ें, और बटन व कच्चे नारियल का झड़ना, रूट विल्ट रोग के लक्षण हैं। सिर्फ़ पीलापन इसका प्रमाण नहीं है। शक वाले पेड़ के लिए गाइड कीट-रोग नियंत्रण और सही खाद व खेती की सलाह देती है। कृपया पेड़ को कृषि भवन या कृषि विज्ञान केंद्र को दिखाएँ। स्रोत: केएयू एग्री इन्फोटेक पोर्टल।"},
]
_BRIEF = {
 'rice_yellow': {'en': "From the ICAR-CCARI rice guide: older leaves turning yellow first in a V shape, with the whole plant yellowish green, fits nitrogen lack. I cannot be sure from words alone, so please ask your Krishi Vigyan Kendra or Krishi Bhavan before treating.",
                 'hi': "आईसीएआर-सीसीएआरआई की धान गाइड के अनुसार: पुरानी पत्तियाँ पहले V आकार में पीली हों और पूरा पौधा पीला-हरा दिखे, तो यह नाइट्रोजन की कमी से मिलता है। सिर्फ़ बताने से मैं पक्का नहीं कह सकता, इसलिए इलाज से पहले कृषि विज्ञान केंद्र या कृषि भवन से पूछें।"},
 'coconut_yellow': {'en': "From the Kerala Agricultural University guide: older fronds turning yellow, with limp leaflets curving inward and shedding of buttons, are signs of root wilt, though yellowing alone does not prove it. Please have your Krishi Bhavan or Krishi Vigyan Kendra look at the palm.",
                    'hi': "केरल कृषि विश्वविद्यालय की गाइड के अनुसार: पुरानी पत्तियों का पीला पड़ना, अंदर मुड़ती ढीली पत्तियाँ और बटन झड़ना रूट विल्ट के लक्षण हैं, पर सिर्फ़ पीलापन इसका प्रमाण नहीं है। कृपया पेड़ को कृषि भवन या कृषि विज्ञान केंद्र को दिखाएँ।"},
 'tomato_curl': {'en': "Tomato leaf curl is a whitefly-spread virus that no product cures, so prevention matters: a net house for the nursery and a cereal border help. I cannot confirm it from words alone, so please show a leaf to your Krishi Vigyan Kendra or Krishi Bhavan.",
                 'hi': "टमाटर का पत्ता मरोड़ सफ़ेद मक्खी से फैलने वाला वायरस है जिसे कोई दवा ठीक नहीं करती, इसलिए बचाव ज़रूरी है: नर्सरी में नेट हाउस और खेत के चारों ओर अनाज की बॉर्डर मदद करती है। सिर्फ़ बताने से मैं पक्का नहीं कह सकता, इसलिए पत्ती कृषि विज्ञान केंद्र या कृषि भवन को दिखाएँ।"}}
for _e in FARM_KB:  # short spoken reply; the longer text stays as optional on-screen detail
    if _e['id'] in _BRIEF:
        _e['details_en'], _e['details_hi'] = _e['en'], _e['hi']; _e['en'], _e['hi'] = _BRIEF[_e['id']]['en'], _BRIEF[_e['id']]['hi']
FARM_ABSTAIN = {'en': "I only have checked official guidance for yellow leaves on tomato, rice and coconut, and for tomato leaf curl. I cannot answer this one, so please ask your Krishi Vigyan Kendra or Krishi Bhavan.",
                'hi': "मेरे पास सिर्फ़ टमाटर, धान और नारियल की पीली पत्तियों और टमाटर के पत्ता मरोड़ की जाँची हुई सरकारी जानकारी है। इस सवाल का जवाब मैं नहीं दे सकता, कृपया कृषि विज्ञान केंद्र या कृषि भवन से पूछें।"}
_FARMW = re.compile(r"\b(leaf|leaves|plants?|crops?|trees?|palms?|pests?|insects?|diseases?|fertili[sz]ers?|spray|soil|wilt|spots?|fruits?|seeds?)\b|पत्त|पौध|पेड़|फसल|कीड़|कीट|रोग|खाद|छिड़क|मिट्टी|मुरझा|दाग|फल|बीज", re.I)
_QW = re.compile(r"\?|\b(what|why|how|should|can|which|is it|help)\b|क्या|क्यों|कैसे|कौन|कब|कर|सकत|रहे", re.I)
FARM_PEND = {}  # (phone, call) -> entry waiting for the old/young leaf answer
_OLD = re.compile(r"\b(old|older|lower|bottom|below)\b|पुरान|नीचे|निचली", re.I)
_YOUNG = re.compile(r"\b(young|younger|new|newer|top|upper|tip)\b|नई|नया|नये|ऊपर|ऊपरी", re.I)
def farm_followup(key, text):
    e = FARM_PEND.get(key)
    if not e: return None
    FARM_PEND.pop(key, None)
    if time.time() - e.get('_t', 0) > 180: return None
    t = (text or '')[:200]; lg = e.get('_lg', 'en')  # the follow-up answers in the language of the original question
    o, y = bool(_OLD.search(t)), bool(_YOUNG.search(t))
    if o == y: return None
    return {'say': e['fu']['old' if o else 'young'][lg], 'sources': e['sources'], 'source': e['src']}
def farm_answer(text):
    """Grounded farming reply for a few checked crop+issue pairs; an explicit abstain for any other farming question; None if it is not a farming question."""
    t = (text or '').strip()
    if not t or len(t) > 300: return None
    low = t.lower(); hi = bool(re.search(r"[\u0900-\u097F]", t)); lg = 'hi' if hi else 'en'
    for e in FARM_KB:
        if re.search(e['crop'], low) and re.search(e['issue'], low) and not (e.get('no') and re.search(e['no'], low)): return {'id': e['id'], 'say': e[lg], 'source': e['src'], 'url': e['sources'][0]['url'], 'sources': e['sources'], 'ask': e.get('ask'), 'fu': e.get('fu'), 'details': e.get('details_'+lg)}
    if _FARMW.search(low) and _QW.search(low): return {'id': 'abstain', 'say': FARM_ABSTAIN[lg], 'source': None, 'url': None, 'sources': [], 'ask': None, 'fu': None, 'details': None}
    return None
_LLM_BAD = re.compile(r"\b(saved|recorded|stored|deleted|removed|updated|added to your ledger)\b", re.I)
def llm_chat(key, text):
    """Chat reply (Sarvam, paid from free signup credits only; a 402 just falls back) for non-ledger talk in the public sample only. It returns text only and can never save anything: ledger writes stay with the deterministic parser and the farmer's own yes. None means: use the fixed fallback."""
    import urllib.request
    if not LLM_ON or not text or len(text) > 400: return None
    now = time.time(); LLM_LOG[:] = [t for t in LLM_LOG if now - t < 86400]
    if len(LLM_LOG) >= 300 or sum(1 for t in LLM_LOG if now - t < 60) >= 10: return None
    hist = LLM_HIST.setdefault(key, [])
    msgs = [{'role': 'system', 'content': LLM_SYSTEM}] + hist[-6:] + [{'role': 'user', 'content': text}]
    body = json.dumps({'model': LLM_MODEL, 'messages': msgs, 'max_tokens': 900, 'temperature': 0.5, 'reasoning_effort': 'low'}).encode()
    req = urllib.request.Request(LLM_URL, body, {'Content-Type': 'application/json', 'api-subscription-key': LLM_KEY, 'User-Agent': 'kisansaathi/1'})
    LLM_LOG.append(now)
    try:  # one attempt, no retry: a failed, throttled or out-of-credits (402) call falls back to the fixed reply
        j = json.loads(urllib.request.urlopen(req, timeout=12).read()); out = ' '.join((j['choices'][0]['message'].get('content') or '').split())[:320]
    except Exception: return None
    if not out or _LLM_BAD.search(out): return None
    hist += [{'role': 'user', 'content': text}, {'role': 'assistant', 'content': out}]
    del hist[:-12]
    if len(LLM_HIST) > 200: LLM_HIST.clear()
    return out
GEMINI_KEY = os.environ.get('GEMINI_API_KEY', '')  # server-only: never sent to the browser, never logged
GEN_CHAT_MODEL = os.environ.get('GEN_CHAT_MODEL', 'gemini-3.5-flash')  # 3.8/3.7 flash returned 503 high-demand on the free tier on 29 Nov; 3.5-flash answered in ~2 s
CHAT_PROVIDER = os.environ.get('CHAT_PROVIDER') or ('gemini' if GEMINI_KEY else 'sarvam')  # Gemini first when its key is set; Sarvam stays as the fallback
GEM_LOG = []
def gemini_chat(key, text):
    """Chat reply (Gemini free tier) for non-ledger talk in the public sample only. Same guards as llm_chat: text out only, never a save, one attempt with no retry, fixed fallback on any error."""
    import urllib.request
    if not GEMINI_KEY or not text or len(text) > 400: return None
    now = time.time(); GEM_LOG[:] = [t for t in GEM_LOG if now - t < 86400]
    if len(GEM_LOG) >= 300 or sum(1 for t in GEM_LOG if now - t < 60) >= 10: return None
    hist = LLM_HIST.setdefault(key, [])
    url = (os.environ.get('KS_GEMINI_URL') if os.environ.get('KS_TEST_MODE') == '1' else None) or ('https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % GEN_CHAT_MODEL)
    msgs = [{'role': 'model' if m['role'] == 'assistant' else 'user', 'parts': [{'text': m['content']}]} for m in hist[-6:]] + [{'role': 'user', 'parts': [{'text': text}]}]
    body = json.dumps({'systemInstruction': {'parts': [{'text': LLM_SYSTEM}]}, 'contents': msgs, 'generationConfig': {'maxOutputTokens': 1024, 'temperature': 0.5}}).encode()
    req = urllib.request.Request(url, body, {'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_KEY, 'User-Agent': 'kisansaathi/1'})
    GEM_LOG.append(now)
    try:
        j = json.loads(urllib.request.urlopen(req, timeout=12).read())
        out = ' '.join(''.join(p.get('text', '') for p in (j['candidates'][0]['content'].get('parts') or [])).split())[:320]
    except Exception: return None
    if not out or _LLM_BAD.search(out): return None
    hist += [{'role': 'user', 'content': text}, {'role': 'assistant', 'content': out}]
    del hist[:-12]
    if len(LLM_HIST) > 200: LLM_HIST.clear()
    return out
def chat_reply(key, text):
    """Provider chain for the public sample's chat: Gemini when its key is set, Sarvam as the fallback, else the fixed reply (None)."""
    if CHAT_PROVIDER == 'gemini':
        out = gemini_chat(key, text)
        if out: return out
    return llm_chat(key, text)
GEN_TTS_MODEL = os.environ.get('GEN_TTS_MODEL', 'gemini-3.8-flash-lite-tts')
TTS_PROVIDER = os.environ.get('TTS_PROVIDER') or ('gemini' if GEMINI_KEY else 'client')
TTS_ON = TTS_PROVIDER == 'gemini' and bool(GEMINI_KEY)
TTS_LOG = []
TTS_CACHE = {}  # (exact reply text, tts model, tts voice, provider chain, piper endpoint) -> (mime, audio bytes, voice that served): the grounded answers and greetings are fixed strings, so an identical repeat reply is re-spoken from memory instead of re-synthesizing on the slow free-tier voice host (measured 29 Nov: a 267-char Hindi answer took 15.9 s through Piper there). A hit also spends no provider quota. Every output-affecting parameter is in the key: text, GEN_TTS_MODEL, GEN_TTS_VOICE, TTS_PROVIDER and the piper endpoint; spoken language derives from the text itself. The entry records which voice served, so a repeated reply keeps the same voice through the call instead of flipping between providers.
TTS_CACHE_BYTES = [0]
TTS_CACHE_MAX_BYTES = int(os.environ.get('TTS_CACHE_MAX_BYTES', str(24 * 1024 * 1024)))  # memory bound in bytes, not entry count; oldest entries evict first
def _tts_key(t):
    return (t, GEN_TTS_MODEL, os.environ.get('GEN_TTS_VOICE', 'Kore'), TTS_PROVIDER, TR_URL.rsplit('/api/', 1)[0])
def _tts_cache_put(k, v):
    if len(v[1]) > TTS_CACHE_MAX_BYTES: return
    while TTS_CACHE and TTS_CACHE_BYTES[0] + len(v[1]) > TTS_CACHE_MAX_BYTES:
        TTS_CACHE_BYTES[0] -= len(TTS_CACHE.pop(next(iter(TTS_CACHE)))[1])
    TTS_CACHE[k] = v
    TTS_CACHE_BYTES[0] += len(v[1])
def gemini_tts(text):
    """Server voice (Gemini free tier) for the public sample's replies: it reads the same reply text the chat already shows. Returns (mime, bytes) or None; the client falls back to its device voice. One attempt, no retry, strict caps."""
    import urllib.request, base64 as _b64
    if not TTS_ON or not text or len(text) > 600: return None
    now = time.time(); TTS_LOG[:] = [t for t in TTS_LOG if now - t < 86400]
    if len(TTS_LOG) >= 40 or sum(1 for t in TTS_LOG if now - t < 60) >= 4: return None
    url = (os.environ.get('KS_TTS_URL') if os.environ.get('KS_TEST_MODE') == '1' else None) or ('https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % GEN_TTS_MODEL)
    body = json.dumps({'contents': [{'parts': [{'text': text}]}], 'generationConfig': {'responseModalities': ['AUDIO'], 'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': os.environ.get('GEN_TTS_VOICE', 'Kore')}}}}}).encode()
    req = urllib.request.Request(url, body, {'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_KEY, 'User-Agent': 'kisansaathi/1'})
    TTS_LOG.append(now)
    try:
        j = json.loads(urllib.request.urlopen(req, timeout=30).read())
        for p in (j['candidates'][0]['content'].get('parts') or []):
            d = p.get('inlineData') or p.get('inline_data')
            if d and d.get('data'): return (d.get('mimeType') or d.get('mime_type') or 'audio/wav'), _b64.b64decode(d['data'])
    except Exception: return None
    return None
def piper_tts(text):
    """Fallback server voice through the free voice host's Piper endpoint (WAV, no key needed there). Only the public sample's reply text goes there, and only when Gemini TTS is off, busy or capped. Upstream caps: 400 chars, its own per-day and per-IP limits; longer replies or any failure fall through to the device voice."""
    import urllib.request, urllib.parse
    text = (text or '').strip()
    if not TTS_ON or not text or len(text) > 380: return None  # no server voice at all unless the server voice is configured
    if re.search(r'[\u0D00-\u0D7F]', text): lang = 'ml'
    elif re.search(r'[\u0900-\u097F]', text): lang = 'hi'
    else: lang = 'en'
    url = (os.environ.get('KS_PIPER_URL') if os.environ.get('KS_TEST_MODE') == '1' else None) or (TR_URL.rsplit('/api/', 1)[0] + '/api/speak')
    try:
        with urllib.request.urlopen(urllib.request.Request(url, urllib.parse.urlencode({'text': text, 'lang': lang}).encode()), timeout=40) as r:
            data = r.read(4 * 1024 * 1024)
        return data if data[:4] == b'RIFF' else None
    except Exception: return None
CALL_LANG = {}  # (phone, call) -> 'hi' / 'ml': a bare "yes" or "no" is answered in the language of the draft it confirms
PRICE_PEND = {}  # (phone, call) -> {'ex','missing','u','t','tries'}: a quantity line that still needs its total amount or its type
def _complete_partial(f, call, key, pp, u):
    import re as _r
    ex = dict(pp['ex']); t = (u or '').lower().strip()
    if _r.search(r"\b(no|cancel|nope|stop|never ?mind)\b|नहीं|रद्द", t) and not _r.search(r'\d', t):
        PRICE_PEND.pop(key, None); return {'intent': 'ledger_ask', 'say': 'Okay, not saved.'}
    if pp['missing'] == 'type':
        ty = RI.type_from_reply(u)
        if ty:
            ex['type'] = ty; pp['ex'] = ex; pp['missing'] = 'amount'; pp['u'] = (pp['u'] + ' ' + u).strip(); pp['tries'] = 0; pp['t'] = time.time()
            return {'intent': 'ledger_ask', 'say': RI.ask_text(ex, 'amount', pp['u']), 'awaiting': True}
    else:
        w = RI.words_to_digits(u); nums = L._numbers_in(w) | L._numbers_in(u)
        unitnum = _r.search(r'\d[\d,.]*\s*' + RI._ENUNIT + r'\b|\d[\d,.]*\s*(?:किलो|കിലോ)', t)
        if _r.search(r'\b(?:per|each|every|a)\s*(?:kg|kilo|kilos|kilogram|quintal|litre|liter|dozen|bag)\b|/\s*(?:kg|kilo)|प्रति|पर\s*किलो|ഒരു\s*കിലോ', t) and nums:
            pp['tries'] += 1; return {'intent': 'ledger_ask', 'say': ('Please say the total amount in rupees, not the rate per unit.' if not RI.is_hindi_input(pp['u']) else 'कृपया कुल रकम रुपये में बोलिए, प्रति इकाई भाव नहीं।')}
        if len(nums) == 1 and not unitnum:
            ex['amount_inr'] = next(iter(nums)); PRICE_PEND.pop(key, None)
            r = L.make_draft(DB, f, call, ex, pp['u'] + ' ' + u, today()); s = r.get('say') or r.get('ask')
            if r.get('draft_id') and RI.is_hindi_input(pp['u'] + ' ' + u) and not RI.is_malayalam_input(pp['u'] + ' ' + u): s = L.readback_hi(ex)
            return {'intent': 'ledger_' + ex['type'], 'say': s}
    pp['tries'] += 1
    if pp['tries'] >= 2: PRICE_PEND.pop(key, None); return None
    return {'intent': 'ledger_ask', 'say': RI.ask_text(ex, pp['missing'], pp['u']), 'awaiting': True}
def _route(path, b):
    r = _route0(path, b)
    if path == '/say' and isinstance(r, dict) and r.get('say'):
        key = (b.get('phone'), b.get('call_id') or 'nocall'); lg = RI.input_lang(b.get('utterance', ''))
        if lg: CALL_LANG[key] = lg
        elif r.get('intent') == 'confirm_reply': lg = CALL_LANG.get(key)
        else: CALL_LANG.pop(key, None)
        if len(CALL_LANG) > 500: CALL_LANG.clear()
        r['say'] = L.localize(r['say'], lg)
    return r
def _route0(path, b):
    f = L.get_or_create_farmer(DB, b['phone'], demo=1 if b['phone'] == DEMO else 0); call = b.get('call_id') or 'nocall'
    if path == '/draft': return L.make_draft(DB, f, call, b.get('extraction'), b.get('utterance', ''), today())
    if path == '/respond':
        r = L.respond_to_confirmation(DB, f, call, b.get('utterance', '')); return r if r['handled'] else {'handled': False, 'say': 'There is nothing waiting to confirm.'}
    if path == '/balance': return {'say': L.query_balance(DB, f, b.get('period', 'month'), today())}
    if path == '/records': return {'records': L.list_records(DB, f)}
    if path == '/delete': return {'deleted': L.delete_record(DB, f, b.get('record_id', ''))}
    if path == '/scheme': return {'say': (L.scheme_answer(DB, b.get('scheme', '')) if SCHEMES_ON else SCHEMES_OFF_MSG)}
    if path == '/reminders': return {'reminders': L.list_reminders(DB, f)}
    if path == '/reminders/add': return L.add_reminder_saved(DB, f, b.get('message', ''), b.get('when', ''))
    if path == '/reminders/delete': return {'deleted': L.delete_reminder(DB, f, b.get('reminder_id', ''))}
    if path == '/reminder': return L.make_reminder(DB, f, call, b.get('message', ''), b.get('when', ''))
    if path == '/say':  # MOCK intent (rules), then the same tested core
        waiting = bool(L._pending(DB, f, call)); p = RI.parse(b.get('utterance', ''), waiting); i = p['intent']; u = b.get('utterance', '')
        _pk = (b.get('phone'), call); _pp = PRICE_PEND.get(_pk)
        if _pp and (time.time() - _pp['t'] > 180 or waiting): PRICE_PEND.pop(_pk, None); _pp = None
        if _pp and i == 'other':  # an earlier sale/expense line lacked its price or its type: this reply may supply it. Only a number the farmer says now is used, and the normal read-back and yes/no still follow.
            _res = _complete_partial(f, call, _pk, _pp, u)
            if _res: return _res
        elif _pp: PRICE_PEND.pop(_pk, None)
        if i == 'other' and not waiting:
            _pt = RI.parse_partial(RI.words_to_digits(u))
            if _pt:
                PRICE_PEND[_pk] = {'ex': _pt['extraction'], 'missing': _pt['missing'], 'u': u, 't': time.time(), 'tries': 0}; len(PRICE_PEND) > 500 and PRICE_PEND.clear()
                return {'intent': 'ledger_ask', 'say': RI.ask_text(_pt['extraction'], _pt['missing'], u), 'awaiting': True}
        if i != 'other': FARM_PEND.pop((b.get('phone'), call), None)  # a ledger turn ends any open farming follow-up
        if i == 'confirm_reply': r = L.respond_to_confirmation(DB, f, call, u); return {'intent': i, 'say': r.get('say', 'Nothing is waiting to confirm.')}
        if i in ('ledger_sale', 'ledger_expense'):
            r = L.make_draft(DB, f, call, p['extraction'], u, today()); s = r.get('say') or r.get('ask')
            if r.get('draft_id') and RI.is_hindi_input(u) and not RI.is_malayalam_input(u): s = L.readback_hi(p['extraction'])  # read-back follows the language the farmer used: Hindi, else Malayalam/Manglish (sales only), else English
            elif i == 'ledger_sale' and r.get('draft_id') and RI.parse_ml(u) and RI.is_malayalam_input(u): s = L.readback_ml(p['extraction'])  # Manglish/Malayalam input: PRD sample wording (unverified Malayalam)
            return {'intent': i, 'say': s}
        if i == 'query_balance': return {'intent': i, 'say': L.query_balance(DB, f, p['period'], today())}
        if i == 'scheme_query': return {'intent': i, 'say': (L.scheme_answer(DB, p['scheme'], RI.is_hindi_input(u) and not RI.is_malayalam_input(u)) if SCHEMES_ON else SCHEMES_OFF_MSG)}
        if i == 'set_reminder':
            msg, when = RI.reminder_parts(p.get('text', ''), today())
            if not msg: return {'intent': i, 'say': 'What should I remind you about?'}
            if not when: return {'intent': i, 'say': 'Which date should I remind you? Say it with the date, for example: remind me to ' + msg + ' on 30 November.'}
            r = L.make_reminder(DB, f, call, msg, when); return {'intent': i, 'say': r.get('say') or r.get('ask'), 'awaiting': True}
        if not waiting:
            _fk = (b.get('phone'), call); _ff = farm_followup(_fk, u)
            if _ff: return {'intent': 'farm_guidance', 'say': _ff['say'], 'source': _ff['source'], 'sources': _ff['sources'], 'grounded': True}
            _fa = farm_answer(u)
            if _fa and _fa.get('ask'): FARM_PEND[_fk] = dict(next(x for x in FARM_KB if x['sources'] == _fa['sources']), _t=time.time(), _lg='hi' if re.search(r'[\u0900-\u097F]', u) else 'en'); len(FARM_PEND) > 500 and FARM_PEND.clear()
            if _fa: return {'intent': 'farm_guidance', 'say': _fa['say'], 'source': _fa['source'], 'source_url': _fa['url'], 'sources': _fa['sources'], 'grounded': _fa['id'] != 'abstain', 'details': _fa.get('details')}
        if not waiting and b.get('_llm'):
            try: DB.commit()  # end the open transaction first: the model call can take seconds and the shared database closes sessions left idle in a transaction
            except Exception: pass
            _lr = chat_reply((b.get('phone'), call), u)
            if _lr: return {'intent': 'chat', 'say': _lr}
        if not waiting:
            _st = RI.smalltalk(u)
            if _st: return {'intent': 'smalltalk', 'say': _st}
        return {'intent': 'other', 'say': 'I did not understand. Say a sale, an expense, or ask for your balance.'}
    if path == '/summary': return L.summary(DB, f, b.get('start', '0000-01-01'), b.get('end', '9999-12-31'))
    if path == '/demo/reset':
        if MODE not in ('demo', 'hybrid') or b['phone'] != DEMO: return {'error': 'demo only'}
        L.seed_demo(DB, f, today()); return {'say': 'Demo data reset.'}
    return {'error': 'unknown'}
def _ring():
    try: return L.Ring(os.environ['TOTP_KEY'], tuple(x for x in [os.environ.get('TOTP_KEY_PREVIOUS', '')] if x)) if os.environ.get('TOTP_KEY') else None
    except Exception: return None  # library missing or bad key: authenticator codes stay off
TOTP_KEY = _ring()  # server-side key ring for sealing seeds with AES-GCM; seeds are never stored in clear
VERIFIED = {}  # (phone, call_id) -> expiry: a call is verified only after a valid code, bound to the caller number and that one call, cleared when the call ends
VERIFY_SECONDS = 120  # a spoken code verifies one call for at most 2 minutes, then a new code is needed
def vapi_tool(name, a, phone, call):
    """Direct Vapi tool-call route (replaces n8n). The model extracts fields; the tested core does confirm/write/sums."""
    f = L.get_or_create_farmer(DB, phone, demo=1 if phone == DEMO else 0)
    if not isinstance(a, dict): raise ValueError('args')
    for k, v in a.items():
        if k in ('amount_inr', 'quantity') and v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 or v > 1e9): raise ValueError('args')
        if k not in ('amount_inr', 'quantity') and v is not None and (not isinstance(v, str) or len(v) > 500): raise ValueError('args')
    if name == 'record_entry':
        if a.get('type') not in ('sale', 'expense'): raise ValueError('args')
        r = L.make_draft(DB, f, call, {k: a.get(k) for k in ('type', 'item', 'quantity', 'unit', 'amount_inr')}, a.get('utterance', ''), today()); return r.get('say') or r.get('ask') or 'Please repeat.'
    if name == 'confirm_reply':
        r = L.respond_to_confirmation(DB, f, call, a.get('utterance', '')); return r.get('say') if r.get('handled') else 'There is nothing waiting to confirm.'
    if name == 'get_balance': return L.query_balance(DB, f, a.get('period', 'month'), today())
    if name == 'scheme_info': return (L.scheme_answer(DB, a.get('scheme', '')) if SCHEMES_ON else SCHEMES_OFF_MSG)
    if name == 'set_reminder': return L.make_reminder(DB, f, call, a.get('message', ''), a.get('when', '')).get('say', 'Reminder saved.')
    if name == 'delete_record': return 'Deleted.' if L.delete_record(DB, f, a.get('record_id', '')) else 'No such record.'
    return 'Unknown action.'
def locked_tool(name, a, phone, call):
    with LOCK:
        try: return vapi_tool(name, a, phone, call)
        except Exception:
            try: DB.rollback()
            except Exception: pass
            raise
def vapi_route(body):
    m = body.get('message', {})
    if m.get('type') == 'end-of-call-report':  # clear the verification when the call ends
        cid = (m.get('call') or {}).get('id')
        for k in [k for k in VERIFIED if k[1] == cid]: del VERIFIED[k]
        return {}
    if m.get('type') != 'tool-calls': return {}
    ts = m.get('timestamp')
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and abs(time.time() * 1000 - ts) > 600000: return {'error': 'stale'}  # Vapi docs show ms epoch; absent or other formats fall back to the replay cache
    c = m.get('call', {}); call = c.get('id') or 'nocall'
    num = (c.get('customer') or {}).get('number')
    if MODE == 'hybrid' and not num and c.get('type') == 'webCall' and call != 'nocall':  # an operator-minted link can be bound to one real farmer: identity comes from the server-side claim record, never from the browser or the model
        with LOCK:
            try: num = L.farmer_for_call(DB, call)
            except Exception: num = None
    web = MODE == 'hybrid' and not num and c.get('type') == 'webCall'  # browser web call has no caller number: public SAMPLE farmer only, never a real ledger
    gated = False
    if MODE == 'hybrid' and num and not os.environ.get('ALLOW_CALLERID_ONLY_UNSAFE'):  # caller ID alone is spoofable: a real caller needs an enrolled authenticator code, spoken on this call
        try:
            with LOCK: enrolled = TOTP_KEY is not None and L.totp_enrolled(DB, check_phone(num))
        except Exception: enrolled = False
        if enrolled: gated = True
        else: num = None; web = False
    try: phone = DEMO if web else check_phone(num or (DEMO if MODE == 'demo' else None))
    except ValueError: return {'results': [{'toolCallId': t.get('id'), 'error': 'identity'} for t in m.get('toolCallList', [])]}
    now = time.time()
    for k in [k for k, v in SEEN.items() if now - v[0] > 900]: del SEEN[k]
    while len(SEEN) > 2000: del SEEN[min(SEEN, key=lambda k: SEEN[k][0])]
    out = []
    for t in m.get('toolCallList', []):
        fn = t.get('function', {}); tid = t.get('id'); key = (phone, call, tid)
        if key in SEEN: out.append({'toolCallId': tid, 'result': SEEN[key][1]}); continue
        if gated:
            for k in [k for k, v in VERIFIED.items() if v <= now]: del VERIFIED[k]
            if call == 'nocall': out.append({'toolCallId': tid, 'error': 'identity'}); continue
            if fn.get('name') == 'verify_code':
                try:
                    args = fn.get('arguments') or {}
                    if isinstance(args, str): args = json.loads(args or '{}')
                    with LOCK: good = L.totp_check(DB, TOTP_KEY, phone, (args or {}).get('code'), now)
                except Exception: good = False
                if good: VERIFIED[(phone, call)] = now + VERIFY_SECONDS
                out.append({'toolCallId': tid, 'result': 'Verified.' if good else 'That code did not work. Please say the current 6 digit code.'}); continue
            if fn.get('name') != 'scheme_info' and VERIFIED.get((phone, call), 0) <= now:
                out.append({'toolCallId': tid, 'result': 'Please say the 6 digit code from your authenticator app first.'}); continue
        try:
            args = fn.get('arguments') or {}
            if isinstance(args, str): args = json.loads(args or '{}')
            r = ' '.join(str(locked_tool(fn.get('name'), args, phone, call)).split()); SEEN[key] = (now, r); out.append({'toolCallId': tid, 'result': r})
        except Exception as e: out.append({'toolCallId': tid, 'error': type(e).__name__})
    return {'results': out}
DASH_OPS = {'/totp/status', '/totp/enroll', '/totp/confirm', '/schemes', '/reminders', '/reminders/add', '/reminders/delete', '/summary', '/records', '/delete', '/say', '/demo/reset', '/transcribe', '/voicewarm', '/tts'}
TR_URL = os.environ.get('TRANSCRIBE_URL', 'https://kisansaathi-voice-stt.onrender.com/api/transcribe'); TR_LOG = []; TR_STATE = {}
UA_HDR = {'User-Agent': 'Mozilla/5.0 (compatible; KisanSaathi/1.0)', 'Accept': '*/*'}
TR_SHORT_OK = {'yes', 'yeah', 'yep', 'no', 'nope', 'haan', 'han', 'ha', 'haa', 'na', 'nahi', 'nahin', 'sari', 'athe', 'alla', 'अरे नहीं', 'हाँ', 'हां', 'हा', 'नहीं', 'नही', 'सही', 'ना', 'ശരി', 'അതെ', 'അല്ല', 'ഇല്ല', 'വേണ്ട'}
TR_JUNK = {'you', 'thank you', 'thanks', 'thanks for watching', 'thank you for watching', 'bye', 'okay', 'ok', 'uh', 'um', 'hmm', 'mm', 'subscribe', 'please subscribe'}
def gemini_transcribe(data, mime, lang):
    """Speech to text (Gemini free tier) for the public sample only: the audio is a draft for the user to check, never saved, one attempt, no retry. Returns the transcript, 'NOSPEECH', or None on any error (the caller then tries the Whisper host)."""
    import urllib.request, base64 as _b64
    if not GEMINI_KEY or not data: return None
    url = (os.environ.get('KS_GEMINI_URL') if os.environ.get('KS_TEST_MODE') == '1' else None) or ('https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % GEN_CHAT_MODEL)
    ln = {'en': 'English', 'hi': 'Hindi', 'ml': 'Malayalam'}.get(lang, 'Malayalam')
    prompt = ('Transcribe this short voice recording. The speaker is a farmer speaking %s. '
              'Reply with ONLY the exact words spoken, in the original language and script. '
              'No translation, no commentary, no quotes. If there is no clear speech, reply with exactly: NOSPEECH') % ln
    body = json.dumps({'contents': [{'parts': [{'text': prompt}, {'inline_data': {'mime_type': mime, 'data': _b64.b64encode(data).decode()}}]}], 'generationConfig': {'maxOutputTokens': 300, 'temperature': 0}}).encode()
    req = urllib.request.Request(url, body, {'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_KEY, 'User-Agent': 'kisansaathi/1'})
    try:
        j = json.loads(urllib.request.urlopen(req, timeout=30).read())
        return ' '.join(''.join(p.get('text', '') for p in (j['candidates'][0]['content'].get('parts') or [])).split())[:300]
    except Exception: return None
def transcribe(b, sample):
    """Speech to text DRAFT only. Forwards short audio to the free voice service, returns text for the user to check. Never saves anything. Public sample scope: the user's Gemini key transcribes first, the Groq-backed Whisper host is the fallback. Private farmer scope: Whisper host only, Gemini never hears it."""

    import base64, urllib.request, urllib.error
    now = time.time(); TR_LOG[:] = [t for t in TR_LOG if now - t < 86400]
    if len(TR_LOG) >= 60 or sum(1 for t in TR_LOG if now - t < 60) >= 6: return 429, {'error': 'Voice limit reached for now. Please type instead.'}
    try: data = base64.b64decode(b.get('audio', ''), validate=True)
    except Exception: return 400, {'error': 'Bad audio.'}
    if len(data) < 1000 or len(data) > 1200000: return 400, {'error': 'No clear audio. Please try again.'}
    lang = b.get('lang') if b.get('lang') in ('ml', 'en', 'hi') else 'ml'
    bd = '----ks' + os.urandom(8).hex(); mime = str(b.get('mime', 'audio/webm'))[:40]
    pre = ('--%s\r\nContent-Disposition: form-data; name="lang"\r\n\r\n%s\r\n--%s\r\nContent-Disposition: form-data; name="audio"; filename="a.webm"\r\nContent-Type: %s\r\n\r\n' % (bd, lang, bd, mime)).encode()
    req = urllib.request.Request(TR_URL, pre + data + ('\r\n--%s--\r\n' % bd).encode(), dict(UA_HDR, **{'Content-Type': 'multipart/form-data; boundary=' + bd}))
    TR_LOG.append(now)
    j = None; stt = 'whisper'
    if sample and GEMINI_KEY:  # the user's Gemini key hears the public sample only; a signed-in private farmer's speech stays on the Whisper host below
        g = gemini_transcribe(data, mime, lang)
        if g and g.strip(' .,!?').upper() == 'NOSPEECH': return 200, {'error': 'No clear speech heard. Please try again or type.'}
        if g: j = {'text': g}; stt = 'gemini'
    wait = float(os.environ.get('TR_RETRY_WAIT', '5'))
    t_end = now + float(os.environ.get('TR_BUDGET', '60'))  # whole Whisper stage must finish before the host proxy's ~100 s limit, so the browser gets a clean message, not a gateway error
    for attempt in range(40 if j is None else 0):  # time-boxed, not 3 tries: the free voice host sleeps and a Render gateway answers 502/503/504 within a second until it is awake (about 40 to 50 s), so keep trying inside the budget. A reply from the speech app itself (it names the Speech service) is final and is never retried, so a real Groq error cannot multiply upstream calls
        try: j = json.loads(urllib.request.urlopen(req, timeout=max(5, min(50, t_end - time.time()))).read()); TR_STATE['ok'] = time.time(); break
        except urllib.error.HTTPError as e:
            if e.code == 429: return 429, {'error': 'Voice service is busy. Please wait a minute, or type.'}
            try: eb = e.read(2000).decode('utf-8', 'ignore')
            except Exception: eb = ''
            if e.code in (502, 503, 504) and 'Speech service' not in eb and time.time() + wait < t_end - 5: time.sleep(wait); continue
            return 502, {'error': 'Speech service failed (%s). Please try again in a few seconds, or type.' % e.code}
        except Exception:
            if time.time() + wait < t_end - 5: time.sleep(wait); continue
            return 502, {'error': 'Speech service did not answer. Please try again in a few seconds, or type.'}
    if j is None: return 502, {'error': 'Speech service did not answer. Please try again in a few seconds, or type.'}
    t = ' '.join((j.get('text') or '').split())[:300]
    core = re.sub(r'[^\w]+', ' ', t.lower(), flags=re.U).strip()
    ms = int((time.time() - now) * 1000)  # measured server-side turn stage, surfaced so real use can be timed without extra calls
    if t.lower().strip(' .,!?।\u0964') in TR_SHORT_OK: return 200, {'text': t, 'draft_only': True, 'stt': stt, 'ms': ms}  # a spoken yes or no is the whole confirmation step; the length filter must not eat it
    if len(core) <= 3 or core in TR_JUNK: return 200, {'error': 'No clear speech heard. Please try again or type.', 'ms': ms}
    return 200, {'text': t, 'draft_only': True, 'stt': stt, 'ms': ms}
try: FARMER_KEYS = json.loads(os.environ.get('FARMER_KEY_HASHES', '') or '{}')  # {phone: sha256(key)}; hashes only, the key itself is held by the farmer
except Exception: FARMER_KEYS = {}
def key_ok(phone, hdr):
    hdr = hdr or ''
    if hmac.compare_digest(hdr, dash_key(phone)): return True
    h = FARMER_KEYS.get(phone)
    return bool(h) and hmac.compare_digest(hashlib.sha256(hdr.encode()).hexdigest(), str(h))
def dash_route(op, b, hdr):
    """Browser route. No backend secret in the client: demo mode pins to the demo farmer, live mode needs the per-farmer key."""
    if op not in DASH_OPS: return 404, {'error': 'not found'}
    if op == '/schemes':  # public reference data, no farmer identity, no ledger access
        if not SCHEMES_ON: return 200, {'schemes': [], 'note': 'Scheme answers are switched off.'}
        rows = DB.execute('SELECT id,name,benefit,eligibility,source_url,verified_date,scope_note FROM schemes ORDER BY id').fetchall()
        return 200, {'schemes': [dict(r) for r in rows]}
    sample = MODE == 'demo' or (MODE == 'hybrid' and not hdr)  # sample farmer only: no key means public sample data, never a real farmer
    phone = DEMO if sample else check_phone(b.get('phone'))
    if not sample and not key_ok(phone, hdr): return 401, {'error': 'unauthorized'}
    if op.startswith('/totp/'):
        if sample: return 403, {'error': 'Sign in with your farmer key first.'}
        if TOTP_KEY is None: return 503, {'error': 'Authenticator codes are not configured on this server.'}
        with LOCK:
            try:
                if op == '/totp/status': return 200, {'enrolled': L.totp_enrolled(DB, phone)}
                if op == '/totp/enroll':
                    seed = L.totp_enroll_start(DB, TOTP_KEY, phone)
                    return 200, {'seed': seed, 'uri': 'otpauth://totp/KisanSaathi:%s?secret=%s&issuer=KisanSaathi&digits=6&period=30' % (phone, seed), 'note': 'Shown once. Add it to an authenticator app, then confirm with a code.'}
                if op == '/totp/confirm': return 200, {'enrolled': L.totp_check(DB, TOTP_KEY, phone, b.get('code'), want_enrolled=False)}
            except Exception:
                try: DB.rollback()
                except Exception: pass
                return 500, {'error': 'failed'}
    if op == '/demo/reset' and not sample: return 403, {'error': 'demo only'}
    if op == '/voicewarm':  # wake the free voice host while the user is still speaking; GET only, no audio, no side effects
        import urllib.request
        if time.time() - TR_STATE.get('warm', 0) < 120: return 200, {'warm': 'recent'}
        TR_STATE['warm'] = time.time()
        threading.Thread(target=lambda: (lambda: urllib.request.urlopen(urllib.request.Request(TR_URL.rsplit('/api/', 1)[0] + '/', headers=UA_HDR), timeout=90).read(1))(), daemon=True).start()  # a browser-like User-Agent: the front proxy answered the default Python-urllib one with a quick 502 and did not wake the sleeping host
        return 200, {'warm': 'started'}
    if op == '/transcribe': return transcribe(b, sample)
    if op == '/tts':
        if not sample: return 403, {'error': 'Server voice replies are on the public sample only. Signed-in replies use your device voice.'}  # a private farmer's reply text never goes to the voice model
        t0 = time.time(); txt = str(b.get('text') or '')
        hit = TTS_CACHE.get(_tts_key(txt))
        if hit:
            import base64 as _b64
            return 200, {'audio': _b64.b64encode(hit[1]).decode(), 'mime': hit[0], 'voice': hit[2], 'cached': True, 'ms': int((time.time() - t0) * 1000)}  # identical fixed reply re-spoken without re-synthesizing
        w = gemini_tts(txt)
        if not w:
            p = piper_tts(txt)
            if p:
                import base64 as _b64
                _tts_cache_put(_tts_key(txt), ('audio/wav', p, 'piper'))
                return 200, {'audio': _b64.b64encode(p).decode(), 'mime': 'audio/wav', 'voice': 'piper', 'ms': int((time.time() - t0) * 1000)}
            return 200, {'audio': None, 'ms': int((time.time() - t0) * 1000)}  # off, busy or capped: the client falls back to its device voice
        import base64 as _b64
        _tts_cache_put(_tts_key(txt), (w[0], w[1], 'gemini'))
        return 200, {'audio': _b64.b64encode(w[1]).decode(), 'mime': w[0], 'voice': 'gemini', 'ms': int((time.time() - t0) * 1000)}
    b = dict(b); b['phone'] = phone; b['call_id'] = ('dash-' + str(b.get('call_id', '')))[:80]
    b['_llm'] = bool(sample)  # server-set: only the public sample talks to the chat model, never a signed-in private farmer
    res = route(op, b)
    if isinstance(res, dict): res = dict(res, scope='sample' if sample else 'private')  # server-verified scope: the UI shows signed in only from this, never from a non-empty key
    return 200, res
CALL_SECRET = os.environ.get('CALL_SECRET', ''); VAPI_PRIVATE_KEY = os.environ.get('VAPI_PRIVATE_KEY', '')  # server-only: never sent to the browser, never logged. The unrestricted public-key route is removed.
def _claim_state_fresh(t):  # durable read on a brand-new connection (the shared one may be the broken one); raises if the database is unreachable
    c = L.connect(os.environ.get('DB_PATH', 'ledger.db'))
    try: return L.call_claimed(c, t)
    finally:
        try: (c.c if hasattr(c, 'c') else c).close()
        except Exception: pass
def _fault(name):  # test-only fault injection: inert unless KS_TEST_MODE=1 and KS_FAULT_FILE names this fault
    if os.environ.get('KS_TEST_MODE') != '1' or not os.environ.get('KS_FAULT_FILE'): return False
    try: return open(os.environ['KS_FAULT_FILE']).read().strip() == name or name in open(os.environ['KS_FAULT_FILE']).read().split(',')
    except Exception: return False
VAPI_BASE = os.environ.get('KS_VAPI_BASE') if os.environ.get('KS_TEST_MODE') == '1' else None; VAPI_BASE = VAPI_BASE or 'https://api.vapi.ai'  # base override works in test mode only
CALL_ASSISTANT = os.environ.get('CALL_ASSISTANT', 'c36937f5-e771-49f7-853b-65acca5f351e')
CALL_MAX = max(1, min(4, int(os.environ.get('CALL_MAX', '1') or 1)))  # default 1: ONE claim in total unless the operator sets CALL_MAX (1 to 4). Hard ceiling 4 lifetime claims = the 3 already recorded on 26 Nov + the one remaining slot; claim history is never reset. Was 3; # persistent in the database: each signed link works once across restarts, and at most 3 claims in total
CALL_PAGE = open(os.path.join(os.path.dirname(__file__), 'call_page.html')).read()
ERR_PAGE = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>KisanSaathi voice test</title><style>body{font-family:system-ui,sans-serif;background:#0f1a14;color:#e9f3ec;margin:0;padding:20px;max-width:560px;margin:auto}h1{font-size:20px}p{font-size:15px;line-height:1.5}</style></head><body><h1>KisanSaathi voice test</h1><p>This link has expired or is no longer available.</p><p>Each link works once. If you already started a call with this link, that call still counts, so do not retry it. Not sure whether your call went through? Check with the person who shared the link before starting another one.</p></body></html>'
def call_link_ok(t):
    """Signed single-use link: 'expiry.nonce.signature'. Not the adapter token. Expires on its own. The nonce makes two links minted in the same second distinct."""
    try:
        exp, nonce, sig = (t or '').split('.')
        good = hmac.new(CALL_SECRET.encode(), ('call:' + exp + '.' + nonce).encode(), hashlib.sha256).hexdigest()[:32]
        return bool(CALL_SECRET) and hmac.compare_digest(sig, good) and int(exp) > time.time()
    except Exception: return False
VAPI_ORG_ID = os.environ.get('VAPI_ORG_ID', '').strip()
def vapi_web_bearer():
    """Credential for POST /call/web. Vapi documents a short-lived PUBLIC JWT (HS256, signed with the private key, claims orgId/exp/token.tag=public/restrictions.allowedAssistantIds) for starting web calls; the raw private key is documented for other endpoints. Signed here on the server per call, 5-minute expiry, limited to the one assistant; it never reaches the browser and is never logged. Without VAPI_ORG_ID (a non-secret UUID) the private key is used as before."""
    if not (VAPI_ORG_ID and VAPI_PRIVATE_KEY and re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', VAPI_ORG_ID)): return VAPI_PRIVATE_KEY
    b = lambda d: base64.urlsafe_b64encode(d).rstrip(b'=')
    h = b(json.dumps({'alg': 'HS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    p = b(json.dumps({'orgId': VAPI_ORG_ID, 'exp': int(time.time()) + 300, 'token': {'tag': 'public', 'restrictions': {'allowedAssistantIds': [CALL_ASSISTANT]}}}, separators=(',', ':')).encode())
    return (h + b'.' + p + b'.' + b(hmac.new(VAPI_PRIVATE_KEY.encode(), h + b'.' + p, hashlib.sha256).digest())).decode()
def vapi_create_web_call():
    """Server-created web call: fixed assistant, no overrides, no transient assistant. Returns (ok, payload, no_call_certain): the third value is True only when it is certain the provider created nothing (pre-create refusal or a 4xx rejection), so the caller may release the claim for a retry. Fails closed on any unexpected response; the private key never leaves this function."""
    import urllib.request, urllib.error
    try:  # fail closed unless the saved assistant still carries the 120 s call cap and 20 s silence timeout (read-only GET, no call is created)
        with urllib.request.urlopen(urllib.request.Request(VAPI_BASE + '/assistant/' + CALL_ASSISTANT, headers={'Authorization': 'Bearer ' + VAPI_PRIVATE_KEY, 'User-Agent': 'KisanSaathi/1.0'}), timeout=15) as x: asst = json.loads(x.read(2000000))
        if asst.get('maxDurationSeconds') != 120 or asst.get('silenceTimeoutSeconds') != 20: return False, 'assistant call limits are not 120 s / 20 s; call refused', True
    except Exception: return False, 'could not verify assistant call limits; call refused', True
    body = json.dumps({'assistantId': CALL_ASSISTANT}).encode()  # POST /call/web: the dedicated web-call endpoint the current Vapi web SDK and dashboard use. POST /call with transport {provider:'daily'} matched the documented CreateCallDto but the live API classified it as outboundPhoneCall and 400-rejected it ("Need Either phoneNumberId Or phoneNumber") on both 2026-11-26 attempts; {type:'web'} was rejected too. /call/web is the proven path (a real Malayalam webCall succeeded through the SDK/dashboard flow on 2026-11-25).
    req = urllib.request.Request(VAPI_BASE + '/call/web', body, {'Authorization': 'Bearer ' + vapi_web_bearer(), 'Content-Type': 'application/json', 'User-Agent': 'KisanSaathi/1.0'})
    UNKNOWN = 'outcome unknown: the provider may have created a call. Do not retry; check the Vapi call list first.'
    try:
        with urllib.request.urlopen(req, timeout=15) as x: raw = x.read(200000)
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500:
            try: detail = e.read(2000).decode('utf-8', 'replace')[:300]
            except Exception: detail = ''
            print('provider rejected web-call create: HTTP %d %s' % (e.code, detail), flush=True)  # server log: exact code, no secrets
            certain = e.code in (400, 401, 403, 404)  # deterministic validation/auth/not-found rejections only: Vapi creates nothing for these. 408/409/429 and other 4xx stay ambiguous.
            if certain: return False, 'provider rejected the request (HTTP %d); no call was created' % e.code, True
            return False, 'provider returned HTTP %d; ' % e.code + UNKNOWN, False
        print('web-call create failed with HTTP %d after sending; outcome unknown' % e.code, flush=True)
        return False, UNKNOWN, False  # 5xx: the provider may have acted before failing
    except Exception as e:
        print('web-call create send failed (%s); outcome unknown' % type(e).__name__, flush=True)
        return False, UNKNOWN, False  # timeout or network error after sending: unknown
    try: j = json.loads(raw)
    except Exception: return False, UNKNOWN, False
    if not isinstance(j, dict): return False, UNKNOWN, False
    url = j.get('webCallUrl') or ((j.get('transport') or {}).get('callUrl')); cid = j.get('id')
    if not isinstance(url, str) or not isinstance(cid, str): return False, UNKNOWN + ' (response had no call URL or id)', False
    try:
        from urllib.parse import urlparse
        u = urlparse(url); host_ok = u.scheme == 'https' and (u.hostname or '').endswith('.daily.co') and not u.username
    except Exception: host_ok = False
    if not host_ok: return False, UNKNOWN + ' (unexpected call URL; call id %s)' % cid[:64], False
    if j.get('assistantId') not in (None, CALL_ASSISTANT): return False, UNKNOWN + ' (different assistant; call id %s)' % cid[:64], False
    return True, {'webCallUrl': url, 'id': cid, 'assistant': CALL_ASSISTANT}, False
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/call/ping': return self._send(200, {'ok': True})  # no auth, no state: lets the call page wake a cold free-tier instance and confirm it answers BEFORE the one-use claim is posted
        if self.path.split('?')[0] == '/call/draft-state':  # read-only structured draft state for the call page: does a draft await confirmation on this Vapi call? Language-neutral (the dialog row only exists for a yes/no draft, never for clarifying questions)
            qs = (self.path.split('?', 1) + [''])[1]
            t = (qs.split('t=', 1) + [''])[1].split('&')[0]; cid = (qs.split('call=', 1) + [''])[1].split('&')[0]
            if not call_link_ok(t) or not cid: return self._send(404, {'error': 'not found'})
            with LOCK:
                try: return self._send(200, L.pending_dialog(DB, cid))
                except Exception: return self._send(200, {'awaiting': False})
        if self.path in ('/vendor/react.production.min.js', '/vendor/react-dom.production.min.js'):  # React is bundled in the repo so the first screen works offline; if the file is absent (older deploys) fall back to the pinned CDN copy
            fn = self.path.rsplit('/', 1)[1]; fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vendor', fn)
            if os.path.exists(fp):
                d = open(fp, 'rb').read(); self.send_response(200); self.send_header('Content-Type', 'application/javascript; charset=utf-8'); self.send_header('Cache-Control', 'public, max-age=86400'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d); return
            self.send_response(302); self.send_header('Location', 'https://unpkg.com/' + ('react-dom' if 'dom' in fn else 'react') + '@18.3.1/umd/' + fn); self.end_headers(); return
        if self.path.split('?')[0] in ('/', '/dashboard'):
            d = open(os.path.join(os.path.dirname(__file__), 'dashboard.html'), 'rb').read(); self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
        elif self.path.split('?')[0] == '/call':
            t = (self.path.split('t=', 1) + [''])[1].split('&')[0]
            try:
                if _fault('page_down'): raise RuntimeError('injected')
                with LOCK:
                    used = L.call_claimed(DB, t) if call_link_ok(t) else True
            except Exception:
                print('call page: database unavailable', flush=True)
                d = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>KisanSaathi voice</title></head><body style="font-family:sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem"><h1>Temporary server problem</h1><p>The server could not check this link just now. Wait about 20 seconds and reload this page. Nothing was started.</p></body></html>').encode()
                self.send_response(503); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d); return
            if used or not VAPI_PRIVATE_KEY:
                d = ERR_PAGE.encode(); self.send_response(404); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d); return
            d = CALL_PAGE.encode(); self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
        elif self.path == '/dash/config': self._send(200, {'mode': MODE, 'tts': 'server' if TTS_ON else 'client', 'sample_note': 'Public SAMPLE data only unless a farmer key is entered.' if MODE == 'hybrid' else ''})
        else: self._send(404, {'error': 'not found'})
    def do_POST(self):
        if self.path == '/call/claim':
            stage = 'pre'  # 'pre' = nothing committed yet; 'post' = the claim row exists, outcome of any later step is uncertain
            try:
                t = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length', 0)), 2000)) or b'{}').get('t', '')
                with LOCK:
                    if not call_link_ok(t) or not VAPI_PRIVATE_KEY: return self._send(403, {'error': 'expired or used'})
                    try:
                        if _fault('before_claim'): raise L.ClaimUncertain('injected')
                        got = L.claim_call(DB, t, CALL_MAX, datetime.now().isoformat())
                        if _fault('lost_commit'): raise L.ClaimUncertain('injected')
                    except L.ClaimUncertain:
                        # outcome unknown: a failed read/write cannot prove the link unused. Reconcile durably on a fresh connection; never call the provider from here.
                        try:
                            if _fault('recon_down'): raise RuntimeError('injected')
                            state = _claim_state_fresh(t)
                        except Exception: state = None
                        print('call claim uncertain; durable check: %s; no provider request made' % {True: 'claimed', False: 'not claimed', None: 'unknown'}[state], flush=True)
                        if state is False: return self._send(503, {'error': 'server problem, link not used', 'used': False})
                        if state is True: return self._send(403, {'error': 'expired or used'})
                        return self._send(502, {'error': 'server problem; could not confirm whether the link was used. No call was started.', 'retry': False})
                    if not got: return self._send(403, {'error': 'expired or used'})
                    stage = 'post'
                    if _fault('after_claim'): raise RuntimeError('injected')
                    ph = L.call_link_farmer(DB, t)
                if ph:
                    with LOCK:
                        try: enr = TOTP_KEY is not None and L.totp_enrolled(DB, ph)
                        except Exception: enr = False
                    if not enr: return self._send(409, {'error': 'no authenticator enrolled for this farmer; enroll first, then mint a new link. No call was created.'})  # reject BEFORE any provider create: no billed unusable call
                ok_, res, no_call = vapi_create_web_call()
                if not ok_:
                    with LOCK:
                        try: L.log_call_attempt(DB, t, 'rejected' if no_call else 'unknown', res, datetime.now().isoformat())  # durable attempt evidence, always kept
                        except Exception: pass
                    # one-attempt scope (operator instruction 2026-11-26): the claim is never released, whatever the provider outcome; the user is never told to retry
                    print('call start failed; link stays used (one-attempt flow, attempt logged): %s' % res, flush=True)
                    return self._send(502, {'error': res, 'retry': False})
                with LOCK:
                    try: L.log_call_attempt(DB, t, 'created', res['id'], datetime.now().isoformat())
                    except Exception: pass
                print('web call created: id %s, scope %s' % (res['id'][:64], 'private' if ph else 'sample'), flush=True)
                with LOCK:
                    if ph: L.set_link_call_id(DB, t, res['id'])
                res['scope'] = 'private' if ph else 'sample'  # tells the page which note to show; access itself is enforced server-side in vapi_route
                return self._send(200, res)
            except Exception as e:
                print('call claim internal error (stage=%s): %s' % (stage, type(e).__name__), flush=True)
                if stage == 'pre': return self._send(503, {'error': 'server problem, link not used', 'used': False})
                return self._send(502, {'error': 'server error after the link was used; the call could not be confirmed', 'retry': False})
        if self.path.startswith('/dash/'):
            try:
                if int(self.headers.get('Content-Length', 0)) > 2000000: return self._send(413, {'error': 'too large'})
                b = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}'); c, o = dash_route(self.path[5:], b, self.headers.get('X-Dashboard-Key', '')); return self._send(c, o)
            except ValueError: return self._send(400, {'error': 'Check the phone number (+91 and 10 digits) and the key, then try again.'})
            except Exception as e: return self._send(400, {'error': type(e).__name__})
        h = self.headers; auth = h.get('X-Adapter-Token', '') or h.get('X-Vapi-Secret', '') or (h.get('Authorization', '')[7:] if h.get('Authorization', '').startswith('Bearer ') else '')
        if not TOKEN or not hmac.compare_digest(auth, TOKEN): return self._send(401, {'error': 'unauthorized'})
        if self.path == '/call/check':  # operator only, read-only: validates the server-held Vapi key and the assistant's 120 s / 20 s limits. Creates no call and no claim.
            if not VAPI_PRIVATE_KEY: return self._send(404, {'error': 'not found'})
            import urllib.request, urllib.error
            try:
                with urllib.request.urlopen(urllib.request.Request(VAPI_BASE + '/assistant/' + CALL_ASSISTANT, headers={'Authorization': 'Bearer ' + VAPI_PRIVATE_KEY, 'User-Agent': 'KisanSaathi/1.0'}), timeout=15) as x: asst = json.loads(x.read(2000000))
            except urllib.error.HTTPError as e: return self._send(200, {'key_accepted': e.code not in (401, 403), 'http_status': e.code, 'limits_ok': False})
            except Exception: return self._send(200, {'key_accepted': None, 'limits_ok': False, 'note': 'provider unreachable'})
            mx, sl = asst.get('maxDurationSeconds'), asst.get('silenceTimeoutSeconds')
            return self._send(200, {'key_accepted': True, 'http_status': 200, 'maxDurationSeconds': mx, 'silenceTimeoutSeconds': sl, 'limits_ok': mx == 120 and sl == 20})
        if self.path == '/call/mint':  # operator only (adapter token already checked above); off unless CALL_MINT=1 and the call route is fully configured
            if os.environ.get('CALL_MINT') != '1' or not CALL_SECRET or not VAPI_PRIVATE_KEY: return self._send(404, {'error': 'not found'})
            try:
                mb = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length', 0)), 500)) or b'{}'); ttl = int(mb.get('ttl_seconds', 600))
            except Exception: return self._send(400, {'error': 'bad request'})
            ttl = max(60, min(ttl, 900)); exp = str(int(time.time()) + ttl)
            nonce = os.urandom(4).hex()
            sig = hmac.new(CALL_SECRET.encode(), ('call:' + exp + '.' + nonce).encode(), hashlib.sha256).hexdigest()[:32]
            phone = mb.get('phone')
            if phone is not None:  # bind this one link to a real farmer's private ledger (hybrid mode); the spoken authenticator code still gates every private tool call
                if MODE != 'hybrid': return self._send(400, {'error': 'bound links need hybrid mode'})
                try: phone = check_phone(phone)
                except ValueError: return self._send(400, {'error': 'bad phone'})
                with LOCK:
                    try: enr = TOTP_KEY is not None and L.totp_enrolled(DB, phone)
                    except Exception: enr = False
                    if not enr: return self._send(409, {'error': 'no authenticator enrolled for this farmer; enroll first'})
                    L.bind_call_link(DB, exp + '.' + nonce + '.' + sig, phone, datetime.now().isoformat())
            tok_ = exp + '.' + nonce + '.' + sig
            try:
                with LOCK: L.log_call_mint(DB, tok_, ttl, phone is not None, datetime.now().isoformat())
            except Exception:
                print('mint refused: audit row could not be written', flush=True); return self._send(503, {'error': 'audit unavailable; no link issued'})
            r = {'path': '/call?t=' + exp + '.' + nonce + '.' + sig, 'expires_in': ttl, 'note': 'one use; at most %d claims in total' % CALL_MAX}
            if phone: r['farmer'] = phone; r['note'] += '; private ledger after the spoken authenticator code'
            return self._send(200, r)
        try:
            if self.path == '/vapi': return self._send(200, vapi_route(json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')))
            b = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            b['phone'] = check_phone(b.get('phone'))
            self._send(200, route(self.path, b))
        except Exception as e: self._send(400, {'error': type(e).__name__})
    def _send(self, c, o):
        d = json.dumps(o, ensure_ascii=False).encode(); self.send_response(c); self.send_header('Content-Type', 'application/json; charset=utf-8'); self.send_header('Content-Length', str(len(d))); self.end_headers(); self.wfile.write(d)
    def log_message(self, *a): pass
if __name__ == '__main__': ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', 8090))), H).serve_forever()
