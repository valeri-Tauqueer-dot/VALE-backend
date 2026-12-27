"""Multilingual cue tables for the intent engine.

This file is data, not logic. To teach HEROIC a new language or new cue words, add a block with ``_L(...)`` below;
no other code changes. Every entry is folded (case and accents) when the module loads, and the intent engine
matches against folded text, so "¿Debería?" and "deberia" are the same cue.

Entry syntax inside a ``|`` separated string
    word            a strong single-word cue
    two words       a phrase cue (matched as consecutive words)
    ~word           a weak cue (counts for less)
For CJK languages (Chinese, Japanese, Korean) every entry is a substring, because those scripts have no spaces.

These cues are a heuristic aid. They raise or lower HEROIC's confidence about what the user wants; they never
decide a mission on their own, and unknown words simply contribute nothing.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, List, Set, Tuple

from ..core.util import fold, ftokens

PHRASE_W, WORD_W, WEAK_W, CJK_W = 2.0, 1.2, 0.5, 1.6

# ---------------------------------------------------------------------------------------------- raw collected cues
_TYPE_CATS = {"explain": "EXPLANATION", "analyze": "ANALYSIS", "research": "RESEARCH", "compare": "COMPARISON",
              "decide": "DECISION_SUPPORT", "plan": "PLANNING", "create": "CREATION", "execute": "EXECUTION",
              "monitor": "MONITORING", "diagnose": "DIAGNOSTIC"}
_DOM_CATS = {"market": "MARKET", "human": "HUMAN"}

PHRASES: List[Tuple[str, str, float]] = []                 # (" folded phrase ", mission type, weight)
WORDS: Dict[str, List[Tuple[str, float]]] = {}             # folded word -> [(mission type, weight)]
CJK_TYPES: List[Tuple[str, str, float]] = []               # (substring, mission type, weight)
DOM_WORDS: Dict[str, Dict[str, float]] = {}                # folded word -> {domain: weight}
DOM_PHRASES: List[Tuple[str, str]] = []                    # (" folded phrase ", domain)
CJK_DOMAINS: List[Tuple[str, str, float]] = []             # (substring, domain, weight)
ASSET_WORDS: Dict[str, str] = {}
ASSET_PHRASES: List[Tuple[str, str]] = []
CJK_ASSETS: List[Tuple[str, str]] = []
EMOTION: Set[str] = set()
CRISIS: List[str] = []                                     # folded phrases (token matched)
CJK_EMOTION: List[str] = []
CJK_CRISIS: List[str] = []
CONV_WORDS: Set[str] = set()
CONV_PHRASES: List[str] = []
CJK_CONV: List[str] = []
TIME_HARD: Set[str] = set()
TIME_SOFT: Set[str] = set()
TIME_PHRASES: List[str] = []
CJK_TIME_HARD: List[str] = []
CJK_TIME_SOFT: List[str] = []
URGENT_WORDS: Set[str] = set()
URGENT_PHRASES: List[str] = []
CJK_URGENT: List[str] = []
HYPOTHESIS: List[str] = []                                 # folded phrases
CJK_HYPOTHESIS: List[str] = []
ANAPHORA: Set[str] = set()
CJK_ANAPHORA: List[str] = []
FOLLOW_WORDS: Set[str] = set()
FOLLOW_PHRASES: List[str] = []
CJK_FOLLOW: List[str] = []
SHORT_FMT: Set[str] = set()
LONG_FMT: Set[str] = set()
CJK_SHORT: List[str] = []
CJK_LONG: List[str] = []
CUE_WORDS: Set[str] = set()                                # every cue word, so the subject finder can ignore them
_VOCAB: Dict[str, Set[str]] = {}                           # language -> every word its cues contain


def _items(spec: str) -> List[Tuple[str, bool]]:
    out = []
    for raw in spec.split("|"):
        raw = raw.strip()
        if raw:
            weak = raw.startswith("~")
            out.append((raw[1:] if weak else raw, weak))
    return out


def _phrase(x: str) -> str:
    return " " + " ".join(ftokens(x)) + " "


def _plain(x: str) -> str:
    return " ".join(ftokens(x))


def _L(lang: str, cjk: bool = False, **cats: str) -> None:
    """Register one language. ``cats`` keys: explain analyze research compare decide plan create execute monitor
    diagnose (mission types); market_strong market_weak human_strong (domains); assets (name=TICKER);
    emotion crisis greet now soft urgent hyp anaphora follow short long."""
    if not cjk:
        bucket = _VOCAB.setdefault("hi" if lang == "hi-rom" else lang, set())
        for key, spec in cats.items():
            if key != "assets":
                for item, _ in _items(spec):
                    bucket.update(ftokens(item))
    for cat, typ in _TYPE_CATS.items():
        for item, weak in _items(cats.get(cat, "")):
            if cjk:
                CJK_TYPES.append((fold(item), typ, WEAK_W if weak else CJK_W))
            elif " " in item:
                PHRASES.append((_phrase(item), typ, WEAK_W if weak else PHRASE_W))
                CUE_WORDS.update(ftokens(item))
            else:
                w = fold(item)
                WORDS.setdefault(w, []).append((typ, WEAK_W if weak else WORD_W))
                CUE_WORDS.add(w)
    for key, dom in (("market", "MARKET"), ("human", "HUMAN")):
        for strength, weight in (("strong", 1.0), ("weak", 0.5)):
            for item, _ in _items(cats.get(f"{key}_{strength}", "")):
                if cjk:
                    CJK_DOMAINS.append((fold(item), dom, weight))
                elif " " in item:
                    DOM_PHRASES.append((_phrase(item), dom))
                else:
                    w = fold(item)
                    DOM_WORDS.setdefault(w, {})[dom] = max(weight, DOM_WORDS.get(w, {}).get(dom, 0.0))
    for pair, _ in _items(cats.get("assets", "")):
        name, _, ticker = pair.partition("=")
        ticker = ticker.strip()
        if not ticker:
            continue
        if cjk:
            CJK_ASSETS.append((fold(name), ticker))
        elif " " in name:
            ASSET_PHRASES.append((_phrase(name), ticker))
        else:
            ASSET_WORDS[fold(name)] = ticker
    for item, _ in _items(cats.get("emotion", "")):
        if cjk:
            CJK_EMOTION.append(fold(item))
        else:
            EMOTION.add(_plain(item))
    for item, _ in _items(cats.get("crisis", "")):
        if cjk:
            CJK_CRISIS.append(fold(item))
        else:
            CRISIS.append(_plain(item))
    for item, _ in _items(cats.get("greet", "")):
        if cjk:
            CJK_CONV.append(fold(item))
        elif " " in item:
            CONV_PHRASES.append(_plain(item))
        else:
            CONV_WORDS.add(fold(item))
    for item, _ in _items(cats.get("now", "")):
        if cjk:
            CJK_TIME_HARD.append(fold(item))
        elif " " in item:
            TIME_PHRASES.append(_phrase(item))
        else:
            TIME_HARD.add(fold(item))
    for item, _ in _items(cats.get("soft", "")):
        if cjk:
            CJK_TIME_SOFT.append(fold(item))
        else:
            TIME_SOFT.add(fold(item))
    for item, _ in _items(cats.get("urgent", "")):
        if cjk:
            CJK_URGENT.append(fold(item))
        elif " " in item:
            URGENT_PHRASES.append(_phrase(item))
        else:
            URGENT_WORDS.add(fold(item))
    for item, _ in _items(cats.get("hyp", "")):
        if cjk:
            CJK_HYPOTHESIS.append(fold(item))
        else:
            HYPOTHESIS.append(_plain(item))
    for item, _ in _items(cats.get("anaphora", "")):
        if cjk:
            CJK_ANAPHORA.append(fold(item))
        else:
            ANAPHORA.add(fold(item))
    for item, _ in _items(cats.get("follow", "")):
        if cjk:
            CJK_FOLLOW.append(fold(item))
        elif " " in item:
            FOLLOW_PHRASES.append(_plain(item))
        else:
            FOLLOW_WORDS.add(fold(item))
    for item, _ in _items(cats.get("short", "")):
        if cjk:
            CJK_SHORT.append(fold(item))
        else:
            SHORT_FMT.add(fold(item))
    for item, _ in _items(cats.get("long", "")):
        if cjk:
            CJK_LONG.append(fold(item))
        else:
            LONG_FMT.add(fold(item))


# ====================================================================================== Hindi (Devanagari)
_L("hi",
   explain="क्या है|क्या होता है|क्या हैं|मतलब क्या|के बारे में बताओ|के बारे में बताइए|कैसे काम करता है|समझाओ|समझाइए|समझा दो|बताओ|बताइए|बता दो|~जानकारी",
   analyze="विश्लेषण|जांचो|जाँचो|जांच करो|परखो|सबूत|प्रमाण|क्या यह सच है|क्या ये सच है|सच है|~कारण|~क्यों",
   research="खोजो|ढूंढो|ढूँढो|खोज करो|ताज़ा खबर|ताजा खबर|समाचार|~खबर|~नवीनतम",
   compare="तुलना|तुलना करो|बनाम|फर्क|फ़र्क|अंतर बताओ|कौन सा बेहतर|कौन बेहतर|बेहतर कौन",
   decide="खरीदना चाहिए|बेचना चाहिए|लेना चाहिए|रखना चाहिए|बेच दूं|खरीद लूं|क्या मुझे|सही समय|अच्छा समय|क्या करूं|क्या करूँ|सलाह दो|सलाह दीजिए|~सलाह",
   plan="योजना|प्लान|रोडमैप|कैसे करें|कैसे करूं|कैसे करूँ|रणनीति",
   create="लिखो|लिख दो|लिखिए|बनाओ|बना दो|तैयार करो|ड्राफ्ट",
   execute="ऑर्डर लगाओ|ऑर्डर दो|खरीद लो|बेच दो|भेज दो|चला दो|चलाओ|कर दो|अभी खरीदो|अभी बेचो|डिलीट करो|इंस्टॉल करो",
   monitor="अलर्ट|नज़र रखो|नजर रखो|ट्रैक करो|याद दिलाओ|बताना जब|खबर देना जब|बता देना जब|निगरानी",
   diagnose="काम नहीं कर रहा|काम नहीं कर रही|एरर|त्रुटि|गड़बड़|खराब हो गया|दिक्कत|क्रैश|~समस्या",
   market_strong="बिटकॉइन|बिटकोइन|क्रिप्टो|क्रिप्टोकरेंसी|इथेरियम|एथेरियम|शेयर|शेयर बाजार|शेयर बाज़ार|स्टॉक|स्टॉक्स|बाजार|बाज़ार|ट्रेडिंग|ट्रेड|निवेश|निफ्टी|सेंसेक्स|म्यूचुअल फंड|ब्रोकर|पोर्टफोलियो",
   market_weak="कीमत|भाव|दाम|सोना|चांदी|तेजी|मंदी|गिरेगा|गिरेगी|गिरने|गिरावट|बढ़ेगा|बढ़ेगी|उछाल|रैली|ब्रेकआउट",
   human_strong="गर्लफ्रेंड|बॉयफ्रेंड|पत्नी|पति|दोस्त|परिवार|माँ|मां|पिता|पापा|भाई|बहन|रिश्ता|ब्रेकअप|माफी|अकेला|अकेली",
   assets="बिटकॉइन=BTC|बिटकोइन=BTC|इथेरियम=ETH|एथेरियम=ETH|निफ्टी=NIFTY|सेंसेक्स=SENSEX|सोना=GOLD|चांदी=SILVER",
   emotion="डर|डरा|डरी|घबराहट|घबरा|चिंता|चिंतित|परेशान|दुखी|उदास|गुस्सा|नाराज़|नाराज|तनाव|निराश|हताश|अकेला|अकेली|शर्मिंदा|पछतावा|खुश",
   crisis="मरना चाहता|मरना चाहती|जान दे|जान देना|आत्महत्या|खुद को नुकसान|खुद को खत्म|जीना नहीं चाहता|जीना नहीं चाहती|सांस नहीं|सीने में दर्द",
   greet="नमस्ते|नमस्कार|हेलो|हाय|धन्यवाद|शुक्रिया|अलविदा|कैसे हो|आप कैसे हैं|तुम कौन हो|आप कौन हैं",
   now="आज|अभी|कल|ताज़ा|ताजा|फिलहाल|इस वक्त|इस समय|लाइव",
   soft="कीमत|भाव|खबर|समाचार",
   urgent="जल्दी|तुरंत|फौरन|जल्द से जल्द",
   hyp="मुझे लगता है|मेरा मानना है|कन्फर्म करो|साबित करो|पक्का",
   anaphora="यह|ये|वह|वो|इसे|उसे|इसका|उसका|इसमें|उसमें",
   follow="और|फिर|अब|आगे|अगला|दोबारा|और बताओ|आगे बताओ|इसके बारे में",
   short="संक्षेप|छोटा|मुख्तसर", long="विस्तार|डिटेल")

# ====================================================================================== Hinglish (Hindi in Latin letters)
_L("hi-rom",
   explain="kya hai|kya hota hai|kya hote hain|matlab kya|ke bare mein|ke baare mein|ke baare me|kaise kaam karta|samjhao|samjha do|samjhaiye|batao|bataiye|bata do|bataao|~jankari|~jaankari",
   analyze="vishleshan|jaanch|jaancho|check karo|parakho|saboot|sabut|pramaan|sach hai|kya ye sach hai|kya yeh sach hai|kyun gira|kyun badha|~kaaran|~karan|~kyun|~kyu|~kyon",
   research="khojo|dhundo|dhoondo|khoj karo|taaza khabar|taza khabar|~khabar|~samachar",
   compare="tulna|tulna karo|farq|fark|kaun sa behtar|kaunsa behtar|kaun behtar|behtar kaun",
   decide="kharidna chahiye|bechna chahiye|lena chahiye|rakhna chahiye|bech du|bech dun|kharid lun|khareed lu|kya mujhe|sahi time|sahi samay|achha time|accha time|kya karun|kya karu|salah do|salah dijiye|~salah",
   plan="yojana|plan banao|plan bana do|kaise karein|kaise karun|kaise karu|rananiti",
   create="likho|likh do|likhiye|banao|bana do|taiyar karo|draft karo",
   execute="order lagao|order do|khareed lo|kharid lo|bech do|bhej do|chala do|chalao|kar do|abhi kharido|abhi becho|delete karo|install karo|buy karo|sell karo",
   monitor="alert karo|nazar rakho|track karo|yaad dilao|bata dena jab|batana jab|khabar dena jab|nigrani",
   diagnose="kaam nahi kar raha|kaam nahi kar rahi|error aa raha|error aaya|gadbad|kharab ho gaya|dikkat|nahi chal raha|nahi chal rahi|~samasya",
   market_strong="share market|nivesh|mutual fund",
   market_weak="kimat|keemat|bhav|bhaav|daam|sona|chandi|teji|mandi|girega|girne|badhega|badhne|uchhal",
   human_strong="biwi|patni|dost|doston|parivar|maa|mummy|bhai|behen|behan|rishta|maafi|akela|akeli",
   emotion="darr|darta|darti|ghabrahat|ghabra|chinta|chintit|pareshan|dukhi|udaas|gussa|naraz|tanav|nirash|sharminda|pachtawa|khush",
   crisis="marna chahta|marna chahti|jaan de|jaan dena|aatmahatya|khud ko nuksan|khud ko khatam|jeena nahi chahta|jeena nahi chahti|saans nahi|seene mein dard",
   greet="namaste|namaskar|dhanyavaad|dhanyawad|shukriya|alvida|theek hai|thik hai|kaise ho|aap kaise hain|tum kaun ho|aap kaun hain|kya haal hai|kya hal hai",
   now="aaj|abhi|kal|taaza|taza|filhal|is waqt|is samay",
   soft="kimat|keemat|bhav|bhaav|khabar",
   urgent="jaldi|turant|fauran|jald se jald",
   hyp="mujhe lagta hai|mera manna hai|main manta hoon|mai manta hu|pakka|confirm karo|sabit karo|saabit karo|sab jante hain",
   anaphora="ye|yeh|woh|wo|isse|usse|iska|uska|isme|usme|isko|usko|ispe|uspe",
   follow="aur|phir|aage|agla|dobara|aur batao|aage batao|iske baare mein",
   short="sankshep|chhota|mukhtasar", long="vistar|detail")

# ====================================================================================== Urdu (Arabic script)
_L("ur",
   explain="کیا ہے|کیا ہوتا ہے|مطلب کیا|کے بارے میں بتاؤ|کے بارے میں بتائیں|سمجھاؤ|سمجھائیں|سمجھا دو|بتاؤ|بتائیں|بتا دو",
   analyze="تجزیہ|جانچو|ثبوت|شواہد|کیا یہ سچ ہے|سچ ہے|~وجہ|~کیوں",
   research="تلاش کرو|ڈھونڈو|تازہ خبر|~خبر|~خبریں",
   compare="موازنہ|مقابلہ کرو|فرق|کون سا بہتر|بہتر کون",
   decide="خریدنا چاہیے|بیچنا چاہیے|لینا چاہیے|رکھنا چاہیے|کیا مجھے|صحیح وقت|اچھا وقت|کیا کروں|مشورہ دو|~مشورہ",
   plan="منصوبہ|پلان|روڈ میپ|کیسے کروں|کیسے کریں|حکمت عملی",
   create="لکھو|لکھ دو|بناؤ|بنا دو|تیار کرو|مسودہ",
   execute="آرڈر لگاؤ|خرید لو|بیچ دو|بھیج دو|چلاؤ|کر دو|ابھی خریدو|ابھی بیچو",
   monitor="الرٹ|نظر رکھو|ٹریک کرو|یاد دلاؤ|بتانا جب|نگرانی",
   diagnose="کام نہیں کر رہا|ایرر|خرابی|کریش|~مسئلہ",
   market_strong="بٹ کوائن|بٹکوائن|کرپٹو|ایتھیریم|شیئر|شیئرز|اسٹاک|ٹریڈنگ|سرمایہ کاری|بروکر|پورٹ فولیو",
   market_weak="مارکیٹ|قیمت|بھاؤ|سونا|چاندی|تیزی|مندی|گرے گا|بڑھے گا|گراوٹ|اضافہ",
   human_strong="گرل فرینڈ|بوائے فرینڈ|بیوی|شوہر|دوست|خاندان|ماں|باپ|بھائی|بہن|رشتہ|معافی|اکیلا|اکیلی",
   assets="بٹ کوائن=BTC|بٹکوائن=BTC|ایتھیریم=ETH|سونا=GOLD|چاندی=SILVER",
   emotion="ڈر|خوف|گھبراہٹ|فکر|پریشان|اداس|غصہ|تناؤ|مایوس|اکیلا|اکیلی|شرمندہ|پچھتاوا|خوش",
   crisis="مرنا چاہتا|مرنا چاہتی|خودکشی|جان دے|خود کو نقصان|جینا نہیں چاہتا|جینا نہیں چاہتی",
   greet="السلام علیکم|سلام|ہیلو|شکریہ|خدا حافظ|آپ کیسے ہیں|کیسے ہو|آپ کون ہیں",
   now="آج|ابھی|کل|تازہ|فی الحال|لائیو",
   soft="قیمت|بھاؤ|خبر",
   urgent="جلدی|فوراً|فوری|فورا",
   hyp="مجھے لگتا ہے|میرا ماننا ہے|کنفرم کرو|ثابت کرو",
   anaphora="یہ|وہ|اسے",
   follow="اور|پھر|آگے|دوبارہ|اور بتاؤ",
   short="مختصر|چھوٹا", long="تفصیل|تفصیلی")

# ====================================================================================== Arabic
_L("ar",
   explain="ما هو|ما هي|ما هم|ماذا يعني|ما معنى|اشرح|اشرح لي|فسر|عرف|تكلم عن|حدثني عن|كيف يعمل|~معلومات",
   analyze="حلل|تحليل|قيم|افحص|دليل|ادله|هل صحيح|هل هذا صحيح|~لماذا|~سبب",
   research="ابحث|ابحث عن|اخر الاخبار|~اخبار",
   compare="قارن|مقارنه|الفرق بين|ايهما افضل|مقابل",
   decide="هل يجب ان|هل اشتري|هل ابيع|هل الوقت مناسب|وقت مناسب|هل من الجيد|هل ينبغي|ماذا افعل|انصحني|~نصيحه",
   plan="خطه|كيف استطيع|كيف يمكنني|خطوات|استراتيجيه|خارطه طريق",
   create="اكتب|اكتب لي|انشئ|صمم|ولد|انشئ لي",
   execute="نفذ|ضع امر|اشتر الان|بع الان|ارسل|شغل|احذف|ثبت",
   monitor="نبهني|ذكرني|راقب|تتبع|اخبرني عندما|تنبيه|مراقبه",
   diagnose="لا يعمل|خطا|عطل|توقف|تعطل|~مشكله",
   market_strong="بيتكوين|البيتكوين|بتكوين|عملات رقميه|العملات الرقميه|كريبتو|ايثريوم|الاسهم|اسهم|بورصه|البورصه|تداول|التداول|استثمار|الاستثمار|محفظه|وسيط",
   market_weak="سهم|سوق|السوق|الاسواق|سعر|الاسعار|ذهب|فضه|نفط|هبوط|صعود|انهيار|ارتفاع|انخفاض",
   human_strong="صديقتي|صديقي|زوجتي|زوجي|امي|ابي|اخي|اختي|عائلتي|علاقه|انفصال|اعتذار|وحيد|وحيده",
   assets="بيتكوين=BTC|البيتكوين=BTC|بتكوين=BTC|ايثريوم=ETH|ذهب=GOLD|فضه=SILVER",
   emotion="خائف|خوف|قلق|قلقان|حزين|حزن|غاضب|غضب|توتر|متوتر|محبط|وحيد|وحيده|خجل|ندم|سعيد",
   crisis="اريد ان اموت|اريد الموت|انتحار|انتحر|اوذي نفسي|لا اريد ان اعيش|لا استطيع التنفس|الم في الصدر",
   greet="مرحبا|اهلا|السلام عليكم|شكرا|مع السلامه|حسنا|تمام|كيف حالك|من انت",
   now="اليوم|الان|حاليا|مباشر|غدا|امس|الاخير",
   soft="سعر|اسعار|اخبار",
   urgent="عاجل|فورا|بسرعه|حالا",
   hyp="اعتقد|اظن|انا متاكد|بالتاكيد|اكد لي|اثبت|الجميع يعرف",
   anaphora="هذا|هذه|ذلك|تلك|نفسه",
   follow="ثم|المزيد|ماذا عن|اكمل",
   short="باختصار|مختصر|كلمه واحده|قصير", long="بالتفصيل|مفصل|تفصيلي|شامل")

# ====================================================================================== Bengali (script)
_L("bn",
   explain="মানে কী|মানে কি|ব্যাখ্যা করো|বুঝিয়ে বলো|বুঝিয়ে দাও|সম্পর্কে বলো|কিভাবে কাজ করে|বলো|বলুন",
   analyze="বিশ্লেষণ|যাচাই|প্রমাণ|সত্যি কি|~কেন|~কারণ",
   research="খুঁজো|খুঁজে দেখো|সর্বশেষ খবর|~খবর",
   compare="তুলনা|পার্থক্য|কোনটা ভালো|বনাম",
   decide="কেনা উচিত|বেচা উচিত|বিক্রি করা উচিত|কিনব নাকি|বেচব নাকি|এখন কি ভালো সময়|কী করব|পরামর্শ দাও|~পরামর্শ",
   plan="পরিকল্পনা|প্ল্যান|কীভাবে করব|কিভাবে করব|কৌশল",
   create="লেখো|লিখে দাও|বানাও|তৈরি করো",
   execute="অর্ডার দাও|কিনে ফেলো|বেচে দাও|পাঠাও|চালাও|করে দাও|এখনই কিনো|এখনই বেচো",
   monitor="অ্যালার্ট|নজর রাখো|ট্র্যাক করো|মনে করিয়ে দাও|জানিও যখন|নজরদারি",
   diagnose="কাজ করছে না|ত্রুটি|এরর|ক্র্যাশ|~সমস্যা",
   market_strong="বিটকয়েন|ক্রিপ্টো|ইথেরিয়াম|শেয়ার|শেয়ার বাজার|স্টক|ট্রেডিং|বিনিয়োগ|পোর্টফোলিও|ব্রোকার",
   market_weak="বাজার|দাম|মূল্য|সোনা|রুপা|পড়বে|বাড়বে|পতন|উত্থান|ধস",
   human_strong="বান্ধবী|বন্ধু|স্ত্রী|স্বামী|পরিবার|মা|বাবা|ভাই|বোন|সম্পর্ক|ব্রেকআপ|ক্ষমা|একা",
   assets="বিটকয়েন=BTC|ইথেরিয়াম=ETH|সোনা=GOLD",
   emotion="ভয়|ভীত|দুশ্চিন্তা|চিন্তা|উদ্বিগ্ন|দুঃখ|মন খারাপ|রাগ|চাপ|হতাশ|একা|লজ্জিত|অনুতাপ|খুশি",
   crisis="মরতে চাই|আত্মহত্যা|নিজেকে শেষ|বাঁচতে চাই না|নিজের ক্ষতি",
   greet="নমস্কার|হ্যালো|হাই|ধন্যবাদ|বিদায়|ঠিক আছে|কেমন আছো|কেমন আছেন|তুমি কে|আপনি কে",
   now="আজ|এখন|কাল|সর্বশেষ|এইমাত্র|লাইভ",
   soft="দাম|খবর",
   urgent="দ্রুত|তাড়াতাড়ি|এখনই|জরুরি",
   hyp="আমার মনে হয়|আমি নিশ্চিত|নিশ্চিত করো|প্রমাণ করো",
   anaphora="এটা|এটি|ওটা|সেটা|এটাকে|ওটাকে",
   follow="আর|তারপর|এবার|আরও বলো|পরবর্তী",
   short="সংক্ষেপে|ছোট", long="বিস্তারিত")

# ====================================================================================== Spanish
_L("es",
   explain="qué es|que es|qué son|que son|quién es|quien es|cuéntame sobre|cuentame sobre|háblame de|hablame de|explícame|explicame|explica|define|qué significa|que significa|cómo funciona|como funciona|en qué consiste|~información|~informacion",
   analyze="analiza|analizar|análisis|analisis|evalúa|evalua|examina|investiga si|~por qué|~por que|evidencia|pruebas|es cierto que|es verdad que|~causa|~razón|~razon",
   research="busca|buscar|investiga|últimas noticias|ultimas noticias|noticias sobre|fuentes sobre|~noticias|~reciente",
   compare="compara|comparar|comparación|comparacion|diferencia entre|diferencias entre|mejor que|cuál es mejor|cual es mejor|versus|ventajas y desventajas",
   decide="debería|deberia|debo|conviene|me conviene|es buen momento|es un buen momento|vale la pena|es seguro|qué hago|que hago|recomiendas|me recomiendas|compro o vendo|comprar o vender|~consejo|~aconsejas",
   plan="plan para|haz un plan|crea un plan|cómo puedo|como puedo|cómo debo|como debo|pasos para|hoja de ruta|estrategia para|~plan|~estrategia",
   create="escribe|escríbeme|escribeme|redacta|redáctame|redactame|crea|créame|creame|genera|haz|hazme|diseña|traduce|mejora|corrige",
   execute="ejecuta|haz la compra|compra ahora|vende ahora|coloca una orden|pon una orden|envía|envia|elimina|borra|instala|despliega|reserva|paga|hazlo|adelante",
   monitor="avísame|avisame|notifícame|notificame|recuérdame|recuerdame|monitorea|vigila|rastrea|sigue el precio|alerta|alertas|cada día|cada dia|cada hora",
   diagnose="no funciona|no sirve|está roto|esta roto|falla|error|errores|se cayó|se cayo|diagnóstico|diagnostico|estado del sistema|problema con",
   market_strong="bitcoin|criptomoneda|criptomonedas|cripto|ethereum|bolsa de valores|trading|inversión|inversion|invertir|inversor|bróker|broker|divisas|forex",
   market_weak="acciones|operar|cartera|fondos|precio|precios|mercado|mercados|bolsa|oro|plata|petróleo|petroleo|sube|baja|caída|caida|subida|alcista|bajista|ruptura|rally|comprar|vender|compra|venta",
   human_strong="novia|novio|esposa|esposo|marido|amigo|amiga|familia|madre|padre|mamá|papá|hermano|hermana|relación|relacion|ruptura|perdón|perdon|disculpa",
   assets="bitcoin=BTC|ethereum=ETH|oro=GOLD|plata=SILVER",
   emotion="miedo|asustado|asustada|ansioso|ansiosa|ansiedad|preocupado|preocupada|preocupación|nervioso|nerviosa|triste|tristeza|enojado|enojada|enfadado|frustrado|frustrada|estresado|estresada|estrés|pánico|panico|desesperado|desesperada|avergonzado|culpa|arrepentido|feliz|contento",
   crisis="quiero morir|quiero morirme|me quiero morir|suicidarme|suicidio|quitarme la vida|hacerme daño|hacerme dano|no quiero vivir|no puedo respirar|dolor en el pecho|ataque al corazón|ataque al corazon",
   greet="hola|buenas|gracias|adiós|adios|chao|genial|perfecto|buenos días|buenos dias|buenas tardes|buenas noches|cómo estás|como estas|quién eres|quien eres|muchas gracias",
   now="hoy|ahora|ahorita|actualmente|último|ultimo|reciente|recientemente|ayer|mañana|esta noche|en vivo|tiempo real|ahora mismo",
   soft="precio|precios|noticias|actualización|actualizacion",
   urgent="urgente|urgentemente|inmediatamente|rápido|rapido|cuanto antes|lo antes posible|de inmediato",
   hyp="creo que|pienso que|estoy seguro|estoy segura|obviamente|claramente|todos saben|confírmame|confirmame|demuéstrame|demuestrame|seguro que|sin duda|no hay duda",
   anaphora="esto|eso|lo mismo|lo anterior",
   follow="también|tambien|luego|entonces|siguiente|otra vez|continúa|continua|y qué hay de|y que hay de|cuéntame más|cuentame mas",
   short="breve|brevemente|corto|resumen|en una palabra|en pocas palabras|conciso", long="detallado|detalladamente|a fondo|completo|en detalle|exhaustivo")

# ====================================================================================== Portuguese
_L("pt",
   explain="o que é|o que e|o que são|o que sao|quem é|quem e|fale sobre|fala sobre|me fale sobre|explique|explica|defina|o que significa|como funciona|em que consiste|~informação|~informacao",
   analyze="analise|analisa|analisar|análise|avalie|avalia|examine|investigue se|~por que|~por quê|evidência|evidencia|provas|é verdade que|e verdade que|~causa|~motivo|~razão|~razao",
   research="pesquise|pesquisa sobre|procure|busque|últimas notícias|ultimas noticias|notícias sobre|noticias sobre|fontes sobre|~notícias|~noticias|~recente",
   compare="compare|comparar|comparação|comparacao|diferença entre|diferenca entre|melhor que|qual é melhor|qual e melhor|versus|prós e contras|pros e contras",
   decide="devo|deveria|vale a pena|é um bom momento|e um bom momento|é seguro|e seguro|o que faço|o que devo fazer|você recomenda|voce recomenda|compro ou vendo|comprar ou vender|~conselho|~aconselha",
   plan="plano para|faça um plano|faca um plano|crie um plano|como posso|como devo|passos para|roteiro|estratégia para|estrategia para|~plano|~estratégia|~estrategia",
   create="escreva|escreve|redija|crie|cria|gere|gera|faça|faca|desenvolva|projete|traduza|melhore|corrija",
   execute="execute|executa|faça a compra|compre agora|venda agora|coloque uma ordem|envie|envia|exclua|apague|instale|implante|pague|faça isso|faca isso|vá em frente|va em frente",
   monitor="me avise|avise-me|me notifique|me lembre|monitore|monitora|acompanhe|rastreie|alerta|alertas|todo dia|toda hora",
   diagnose="não funciona|nao funciona|está quebrado|esta quebrado|falha|erro|erros|caiu|diagnóstico|diagnostico|status do sistema|problema com",
   market_strong="bitcoin|criptomoeda|criptomoedas|cripto|ethereum|bolsa de valores|trading|investimento|investir|investidor|forex",
   market_weak="ações|acoes|operar|carteira|corretora|câmbio|cambio|fundos|preço|preco|preços|precos|mercado|mercados|bolsa|ouro|prata|petróleo|petroleo|sobe|cai|queda|alta|baixa|rompimento|rally|comprar|vender|compra|venda",
   human_strong="namorada|namorado|esposa|esposo|marido|amigo|amiga|família|familia|mãe|pai|irmão|irmao|irmã|relacionamento|término|termino|perdão|perdao|desculpa",
   assets="bitcoin=BTC|ethereum=ETH|ouro=GOLD|prata=SILVER",
   emotion="medo|assustado|assustada|ansioso|ansiosa|ansiedade|preocupado|preocupada|nervoso|nervosa|triste|tristeza|bravo|brava|irritado|irritada|frustrado|frustrada|estressado|estressada|estresse|pânico|panico|desesperado|desesperada|envergonhado|culpa|arrependido|feliz|contente",
   crisis="quero morrer|quero me matar|me matar|suicídio|suicidio|tirar minha vida|me machucar|não quero viver|nao quero viver|não consigo respirar|nao consigo respirar|dor no peito|ataque cardíaco|ataque cardiaco",
   greet="olá|ola|obrigado|obrigada|tchau|valeu|perfeito|bom dia|boa tarde|boa noite|tudo bem|como vai|quem é você|quem e voce|muito obrigado|muito obrigada",
   now="hoje|agora|atualmente|atual|último|ultimo|recente|recentemente|ontem|amanhã|amanha|esta noite|ao vivo|tempo real|agora mesmo",
   soft="preço|preco|notícias|noticias|atualização|atualizacao",
   urgent="urgente|imediatamente|rápido|rapido|o quanto antes|de imediato",
   hyp="acho que|penso que|tenho certeza|obviamente|claramente|todo mundo sabe|confirme|confirma|prove|com certeza|sem dúvida|sem duvida",
   anaphora="isso|isto|aquilo",
   follow="também|tambem|depois|então|entao|próximo|proximo|de novo|continue|continua|e quanto a|e sobre|me conte mais|conte mais",
   short="breve|brevemente|curto|resumo|em uma palavra|resumidamente|conciso", long="detalhado|detalhadamente|a fundo|completo|em detalhe|exaustivo")

# ====================================================================================== French
_L("fr",
   explain="qu'est-ce que|qu'est ce que|c'est quoi|qui est|parle-moi de|parle moi de|explique|explique-moi|explique moi|définis|definis|que signifie|que veut dire|comment fonctionne|comment ça marche|comment ca marche|en quoi consiste|~information|~informations",
   analyze="analyse|analyser|analysez|évalue|evalue|examine|vérifie|verifie|~pourquoi|preuve|preuves|est-ce vrai que|est-il vrai que|~cause|~raison",
   research="cherche|recherche|recherche sur|dernières nouvelles|dernieres nouvelles|actualités sur|actualites sur|sources sur|~nouvelles|~actualités|~actualites|~récent|~recent",
   compare="compare|comparer|comparaison|différence entre|difference entre|différences entre|mieux que|lequel est meilleur|laquelle est meilleure|versus|avantages et inconvénients|avantages et inconvenients",
   decide="dois-je|dois je|devrais-je|devrais je|faut-il|vaut-il la peine|ça vaut le coup|ca vaut le coup|est-ce le bon moment|est-ce un bon moment|bon moment pour|est-ce sûr|est-ce sur|que dois-je faire|tu recommandes|vous recommandez|acheter ou vendre|~conseil|~conseille",
   plan="plan pour|fais un plan|crée un plan|cree un plan|comment puis-je|comment dois-je|étapes pour|etapes pour|feuille de route|stratégie pour|strategie pour|~plan|~stratégie|~strategie",
   create="écris|ecris|écris-moi|rédige|redige|crée|cree|génère|genere|fais|fais-moi|conçois|concois|traduis|améliore|ameliore|corrige",
   execute="exécute|execute|passe l'ordre|passe un ordre|achète maintenant|achete maintenant|vends maintenant|envoie|supprime|installe|déploie|deploie|paie|fais-le|fais le|vas-y|vas y",
   monitor="préviens-moi|previens-moi|préviens moi|previens moi|avertis-moi|rappelle-moi|rappelle moi|surveille|suis le cours|alerte|alertes|chaque jour|chaque heure",
   diagnose="ne marche pas|ne fonctionne pas|est cassé|est casse|panne|erreur|erreurs|plante|diagnostic|état du système|etat du systeme|problème avec|probleme avec",
   market_strong="bitcoin|cryptomonnaie|cryptomonnaies|crypto|ethereum|bourse|trading|investissement|investir|investisseur|forex|acheter des actions|vendre des actions|actions boursières|actions boursieres",
   market_weak="prix|marché|marche|marchés|marches|pétrole|petrole|baisse|chute|hausse|haussier|baissier|rupture|rally|acheter|vendre|achat|vente|portefeuille|courtier|fonds",
   human_strong="copine|copain|petite amie|petit ami|épouse|epouse|mari|ami|amie|famille|mère|mere|père|pere|maman|papa|frère|frere|sœur|soeur|rupture|pardon",
   assets="bitcoin=BTC|ethereum=ETH",
   emotion="peur|effrayé|effraye|anxieux|anxieuse|anxiété|anxiete|inquiet|inquiète|inquiete|nerveux|nerveuse|triste|tristesse|en colère|en colere|fâché|fache|frustré|frustre|stressé|stresse|stress|panique|désespéré|desespere|honte|culpabilité|culpabilite|regret|heureux|seul|seule",
   crisis="je veux mourir|envie de mourir|me suicider|suicide|me tuer|mettre fin à mes jours|mettre fin a mes jours|me faire du mal|je ne veux plus vivre|je n'arrive pas à respirer|je n'arrive pas a respirer|douleur à la poitrine|douleur a la poitrine|crise cardiaque",
   greet="bonjour|salut|bonsoir|coucou|merci|au revoir|d'accord|parfait|comment ça va|comment ca va|ça va|ca va|qui es-tu|qui es tu|qui êtes-vous|qui etes-vous|merci beaucoup",
   now="aujourd'hui|maintenant|actuellement|actuel|dernier|récent|recent|récemment|recemment|hier|demain|ce soir|en direct|temps réel|temps reel",
   soft="prix|nouvelles|actualités|actualites|mise à jour|mise a jour",
   urgent="urgent|urgemment|immédiatement|immediatement|rapidement|vite|dès que possible|des que possible|tout de suite|le plus vite possible",
   hyp="je pense que|je crois que|je suis sûr|je suis sur|évidemment|evidemment|clairement|tout le monde sait|confirme-moi|confirme moi|prouve|sans aucun doute|c'est certain",
   anaphora="cela|ceci",
   follow="aussi|ensuite|puis|alors|prochain|encore|continue|poursuis|et pour|et ça|et ca|raconte-moi plus|dis-m'en plus|dis m'en plus",
   short="bref|brièvement|brievement|court|résumé|resume|en un mot|concis", long="détaillé|detaille|en détail|en detail|approfondi|complet|exhaustif")

# ====================================================================================== German
_L("de",
   explain="was ist|was sind|wer ist|erzähl mir von|erzaehl mir von|sprich über|sprich ueber|erkläre|erklaere|erklär|erklaer|definiere|was bedeutet|wie funktioniert|worum geht es|~informationen|~information",
   analyze="analysiere|analyse|analysieren|bewerte|prüfe|pruefe|untersuche|~warum|beweis|beweise|belege|ist es wahr dass|stimmt es dass|~ursache|~grund",
   research="suche|recherchiere|recherche zu|neueste nachrichten|aktuelle nachrichten|quellen zu|~nachrichten|~aktuell",
   compare="vergleiche|vergleich|vergleichen|unterschied zwischen|unterschiede zwischen|besser als|was ist besser|versus|vor- und nachteile|vor und nachteile",
   decide="soll ich|sollte ich|lohnt sich|ist es ein guter zeitpunkt|guter zeitpunkt|ist es sicher|was soll ich tun|empfiehlst du|empfehlen sie|kaufen oder verkaufen|~ratschlag|~empfehlung",
   plan="plan für|plan fuer|erstelle einen plan|mach einen plan|wie kann ich|wie soll ich|schritte zu|schritte für|fahrplan|strategie für|strategie fuer|~plan|~strategie",
   create="schreibe|schreib|verfasse|erstelle|erzeuge|mach|entwirf|entwickle|übersetze|uebersetze|verbessere|korrigiere",
   execute="führe aus|fuehre aus|ausführen|ausfuehren|platziere eine order|kaufe jetzt|verkaufe jetzt|sende|lösche|loesche|installiere|buche|bezahle|mach es|tu es",
   monitor="benachrichtige mich|erinnere mich|überwache|ueberwache|verfolge|beobachte|alarm|alarme|jeden tag|jede stunde|sag mir bescheid wenn|gib mir bescheid wenn",
   diagnose="funktioniert nicht|geht nicht|ist kaputt|fehler|absturz|abgestürzt|abgestuerzt|diagnose|systemstatus|problem mit",
   market_strong="bitcoin|kryptowährung|kryptowaehrung|kryptowährungen|krypto|ethereum|aktie|aktien|börse|boerse|trading|investition|investieren|investor|portfolio|broker|devisen|forex|etf",
   market_weak="depot|fonds|preis|preise|kurs|kurse|markt|märkte|maerkte|gold|silber|öl|oel|steigt|fällt|faellt|crash|anstieg|rückgang|rueckgang|kaufen|verkaufen|kauf|verkauf|ausbruch|rally|handel",
   human_strong="freundin|freund|familie|mutter|vater|mama|papa|bruder|schwester|beziehung|trennung|entschuldigung",
   assets="bitcoin=BTC|ethereum=ETH|gold=GOLD|silber=SILVER",
   emotion="angst|ängstlich|aengstlich|besorgt|sorge|sorgen|nervös|nervoes|traurig|trauer|wütend|wuetend|sauer|frustriert|gestresst|stress|panik|verzweifelt|einsam|schuldig|reue|glücklich|gluecklich|froh",
   crisis="ich will sterben|ich möchte sterben|ich moechte sterben|selbstmord|suizid|mich umbringen|mir etwas antun|nicht mehr leben|kann nicht atmen|brustschmerzen|herzinfarkt",
   greet="hallo|moin|servus|danke|tschüss|tschuess|perfekt|guten morgen|guten tag|guten abend|gute nacht|wie geht's|wie gehts|wer bist du|vielen dank",
   now="heute|jetzt|aktuell|derzeit|gerade|neueste|kürzlich|kuerzlich|gestern|morgen|heute abend|echtzeit",
   soft="preis|kurs|nachrichten|neuigkeiten|update",
   urgent="dringend|sofort|schnell|eilig|so schnell wie möglich|so schnell wie moeglich|ab sofort",
   hyp="ich glaube|ich bin sicher|offensichtlich|jeder weiß|jeder weiss|bestätige|bestaetige|beweise mir|ohne zweifel",
   anaphora="dasselbe|dies",
   follow="auch|dann|danach|weiter|nächste|naechste|nochmal|mehr|und was ist mit|erzähl mir mehr|erzaehl mir mehr",
   short="kurz|kurzgefasst|knapp|zusammenfassung|in einem wort|prägnant|praegnant", long="ausführlich|ausfuehrlich|detailliert|im detail|gründlich|gruendlich|umfassend")

# ====================================================================================== Italian
_L("it",
   explain="cos'è|cos'e|che cos'è|che cos'e|che cosa è|che cosa e|cosa sono|chi è|chi e|parlami di|spiegami|spiega|definisci|cosa significa|come funziona|in cosa consiste|~informazioni",
   analyze="analizza|analisi|valuta|esamina|verifica|~perché|~perche|prova|evidenza|è vero che|e vero che|~causa|~motivo|~ragione",
   research="cerca|ricerca|ricerca su|ultime notizie|notizie su|fonti su|~notizie|~recente",
   compare="confronta|confronto|paragona|differenza tra|differenze tra|meglio di|qual è meglio|qual e meglio|versus|pro e contro",
   decide="dovrei|devo|conviene|vale la pena|è un buon momento|e un buon momento|è sicuro|e sicuro|cosa devo fare|mi consigli|compro o vendo|comprare o vendere|~consiglio",
   plan="piano per|fai un piano|crea un piano|come posso|come devo|passaggi per|tabella di marcia|strategia per|~piano|~strategia",
   create="scrivi|scrivimi|redigi|crea|creami|genera|fai|fammi|progetta|sviluppa|traduci|migliora|correggi",
   execute="esegui|inserisci un ordine|compra ora|vendi ora|invia|elimina|cancella|installa|distribuisci|prenota|paga|fallo|vai avanti",
   monitor="avvisami|notificami|ricordami|monitora|segui|traccia|allarme|allarmi|ogni giorno|ogni ora",
   diagnose="non funziona|è rotto|e rotto|guasto|errore|errori|si blocca|diagnosi|stato del sistema|problema con",
   market_strong="bitcoin|criptovaluta|criptovalute|cripto|ethereum|borsa valori|trading|investimento|investire|investitore|broker|forex|etf",
   market_weak="azioni|borsa|portafoglio|fondi|prezzo|prezzi|mercato|mercati|oro|argento|petrolio|scende|crollo|rialzo|ribasso|rialzista|ribassista|rottura|rally|comprare|vendere|acquisto|vendita",
   human_strong="ragazza|ragazzo|moglie|marito|amico|amica|famiglia|madre|padre|mamma|papà|fratello|sorella|relazione|rottura|scusa",
   assets="bitcoin=BTC|ethereum=ETH|oro=GOLD|argento=SILVER",
   emotion="paura|spaventato|spaventata|ansioso|ansiosa|ansia|preoccupato|preoccupata|nervoso|nervosa|triste|tristezza|arrabbiato|arrabbiata|frustrato|frustrata|stressato|stressata|stress|panico|disperato|disperata|vergogna|colpa|rimpianto|felice|contento",
   crisis="voglio morire|voglio uccidermi|suicidarmi|suicidio|togliermi la vita|farmi del male|non voglio vivere|non riesco a respirare|dolore al petto|infarto",
   greet="ciao|salve|grazie|arrivederci|perfetto|ottimo|buongiorno|buonasera|buonanotte|come stai|chi sei|molte grazie|tante grazie",
   now="oggi|adesso|ora|attualmente|attuale|ultimo|recente|recentemente|ieri|domani|stasera|in diretta|tempo reale",
   soft="prezzo|prezzi|notizie|aggiornamento",
   urgent="urgente|immediatamente|subito|velocemente|il prima possibile|al più presto|al piu presto",
   hyp="penso che|credo che|sono sicuro|sono sicura|ovviamente|chiaramente|tutti sanno|confermami|dimostrami|senza dubbio",
   anaphora="questo|quello|lo stesso|ciò|cio",
   follow="anche|poi|dopo|prossimo|ancora|continua|e per|e riguardo|dimmi di più|dimmi di piu",
   short="breve|brevemente|corto|riassunto|in una parola|conciso", long="dettagliato|dettagliatamente|a fondo|completo|in dettaglio|esaustivo")

# ====================================================================================== Turkish
_L("tr",
   explain="nedir|ne demek|nasıl çalışır|nasil calisir|kimdir|hakkında bilgi|hakkinda bilgi|anlat|anlatır mısın|anlatir misin|açıkla|acikla|tanımla|tanimla|~bilgi",
   analyze="analiz et|analiz|değerlendir|degerlendir|incele|kanıt|kanit|kanıtlar|doğru mu|dogru mu|~neden|~niçin|~nicin|~sebep",
   research="araştır|arastir|son haberler|~haberler|~haber|~güncel|~guncel",
   compare="karşılaştır|karsilastir|karşılaştırma|karsilastirma|arasındaki fark|arasindaki fark|hangisi daha iyi|versus|~daha iyi",
   decide="almalı mıyım|almali miyim|satmalı mıyım|satmali miyim|yapmalı mıyım|yapmali miyim|iyi bir zaman mı|iyi bir zaman mi|değer mi|deger mi|güvenli mi|guvenli mi|ne yapmalıyım|ne yapmaliyim|önerir misin|onerir misin|alayım mı|alayim mi|satayım mı|satayim mi|~tavsiye",
   plan="plan yap|plan oluştur|plan olustur|nasıl yapabilirim|nasil yapabilirim|adımlar|adimlar|yol haritası|yol haritasi|strateji|~plan",
   create="yaz|bana yaz|oluştur|olustur|hazırla|hazirla|üret|uret|tasarla|çevir|cevir|geliştir|gelistir|düzelt|duzelt",
   execute="çalıştır|calistir|emir ver|emri ver|şimdi al|simdi al|şimdi sat|simdi sat|gönder|gonder|yayınla|yayinla|devam et",
   monitor="haber ver|bana haber ver|uyar|hatırlat|hatirlat|izle|takip et|alarm|bildirim|her gün|her gun|her saat",
   diagnose="çalışmıyor|calismiyor|bozuk|hata|hatalar|çöktü|coktu|teşhis|teshis|sistem durumu|sorun var",
   market_strong="bitcoin|kripto|kripto para|ethereum|hisse|hisseler|borsa|trading|yatırım|yatirim|yatırımcı|yatirimci|portföy|portfoy|broker|forex|endeks|fon",
   market_weak="fiyat|fiyatlar|piyasa|piyasalar|altın|altin|gümüş|gumus|petrol|yükselir|yukselir|düşer|duser|çöküş|cokus|yükseliş|yukselis|düşüş|dusus|kırılım|kirilim",
   human_strong="kız arkadaş|kiz arkadas|erkek arkadaş|erkek arkadas|karım|karim|kocam|arkadaş|arkadas|aile|anne|baba|kardeş|kardes|ilişki|iliski|ayrılık|ayrilik|özür|ozur",
   assets="bitcoin=BTC|ethereum=ETH|altın=GOLD|altin=GOLD|gümüş=SILVER|gumus=SILVER",
   emotion="korku|korkuyorum|korkmuş|korkmus|kaygı|kaygi|endişe|endise|endişeli|endiseli|gergin|üzgün|uzgun|üzüntü|uzuntu|kızgın|kizgin|sinirli|bunalmış|bunalmis|stres|stresli|panik|umutsuz|yalnız|yalniz|utanç|utanc|suçlu|sucluluk|pişman|pisman|mutlu",
   crisis="ölmek istiyorum|olmek istiyorum|intihar|kendimi öldürmek|kendimi oldurmek|kendime zarar|yaşamak istemiyorum|yasamak istemiyorum|nefes alamıyorum|nefes alamiyorum|göğüs ağrısı|gogus agrisi|kalp krizi",
   greet="merhaba|selam|teşekkürler|tesekkurler|teşekkür ederim|tesekkur ederim|hoşça kal|hosca kal|tamam|harika|mükemmel|mukemmel|günaydın|gunaydin|iyi akşamlar|iyi aksamlar|iyi geceler|nasılsın|nasilsin|sen kimsin|sağ ol|sag ol",
   now="bugün|bugun|şimdi|simdi|şu an|su an|güncel|guncel|dün|dun|yarın|yarin|bu akşam|bu aksam|canlı|canli|gerçek zamanlı|gercek zamanli",
   soft="fiyat|haber|güncelleme|guncelleme",
   urgent="acil|hemen|çabuk|cabuk|acilen|en kısa sürede|en kisa surede",
   hyp="bence|sanırım|sanirim|eminim|açıkça|acikca|herkes bilir|onayla|kanıtla|kanitla|şüphesiz|suphesiz",
   anaphora="bunu|şunu|sunu|onu|aynısı|aynisi|bunun|onun",
   follow="ayrıca|ayrica|sonra|ardından|ardindan|sıradaki|siradaki|tekrar|devam|daha fazla anlat",
   short="kısa|kisa|kısaca|kisaca|özet|ozet|tek kelime", long="ayrıntılı|ayrintili|detaylı|detayli|kapsamlı|kapsamli|derinlemesine")

# ====================================================================================== Indonesian / Malay
_L("id",
   explain="apa itu|apa yang dimaksud|siapa itu|ceritakan tentang|jelaskan|terangkan|definisikan|apa arti|bagaimana cara kerja|cara kerja|~informasi",
   analyze="analisis|analisa|evaluasi|periksa|selidiki|bukti|apakah benar|benarkah|~mengapa|~kenapa|~penyebab|~alasan",
   research="cari|carikan|telusuri|berita terbaru|berita tentang|sumber tentang|~berita|~terbaru",
   compare="bandingkan|perbandingan|perbedaan antara|lebih baik mana|mana yang lebih baik|versus|kelebihan dan kekurangan",
   decide="haruskah saya|apakah saya harus|sebaiknya|apakah sekarang waktu yang tepat|waktu yang tepat|layak|apakah aman|apa yang harus saya lakukan|beli atau jual|~saran|~rekomendasi",
   plan="rencana untuk|buatkan rencana|buat rencana|bagaimana cara|langkah untuk|peta jalan|strategi untuk|~rencana|~strategi",
   create="tulis|tuliskan|buat|buatkan|susun|hasilkan|desain|rancang|terjemahkan|perbaiki|koreksi",
   execute="jalankan|eksekusi|pasang order|beli sekarang|jual sekarang|kirim|hapus|instal|deploy|pesan|bayar|lakukan|lanjutkan",
   monitor="beritahu saya ketika|beri tahu saya jika|ingatkan saya|pantau|awasi|lacak|peringatan|notifikasi|setiap hari|setiap jam",
   diagnose="tidak berfungsi|tidak jalan|rusak|kesalahan|galat|crash|diagnosis|status sistem|masalah dengan",
   market_strong="bitcoin|kripto|mata uang kripto|ethereum|saham|bursa|trading|investasi|berinvestasi|investor|portofolio|broker|forex|indeks|reksa dana",
   market_weak="harga|pasar|emas|perak|minyak|naik|turun|anjlok|lonjakan|bullish|bearish|beli|jual",
   human_strong="pacar|istri|suami|teman|keluarga|ibu|ayah|kakak|adik|hubungan|putus|maaf|kesepian",
   assets="bitcoin=BTC|ethereum=ETH|emas=GOLD|perak=SILVER",
   emotion="takut|ketakutan|cemas|khawatir|gugup|sedih|kesedihan|marah|frustrasi|stres|tertekan|panik|putus asa|malu|bersalah|menyesal|senang|bahagia|kesepian",
   crisis="ingin mati|mau mati|bunuh diri|melukai diri|tidak ingin hidup|tidak bisa bernapas|nyeri dada|serangan jantung",
   greet="halo|hei|terima kasih|makasih|sampai jumpa|oke|bagus|sempurna|selamat pagi|selamat siang|selamat sore|selamat malam|apa kabar|siapa kamu|terima kasih banyak",
   now="hari ini|sekarang|saat ini|terkini|kemarin|besok|malam ini|langsung|real time|waktu nyata",
   soft="harga|berita|pembaruan",
   urgent="segera|mendesak|cepat|darurat|secepatnya|sesegera mungkin",
   hyp="saya pikir|saya yakin|menurut saya|semua orang tahu|konfirmasikan|buktikan|tanpa ragu",
   follow="juga|lalu|kemudian|berikutnya|lagi|lanjutkan|bagaimana dengan|ceritakan lebih banyak",
   short="singkat|ringkas|ringkasan|satu kata|padat", long="detail|terperinci|lengkap|mendalam|menyeluruh")

# ====================================================================================== Russian
_L("ru",
   explain="что такое|кто такой|кто такая|расскажи о|расскажи про|объясни|объясните|определи|что значит|как работает|в чём суть|в чем суть|~информация",
   analyze="проанализируй|анализ|оцени|проверь|исследуй|доказательства|доказательство|правда ли|верно ли|~почему|~причина|~причины",
   research="найди|поищи|поиск|последние новости|новости о|источники о|~новости|~свежие",
   compare="сравни|сравнение|разница между|различия между|что лучше|лучше чем|плюсы и минусы|~против",
   decide="стоит ли|должен ли я|мне стоит|хорошее время|подходящее время|безопасно ли|что мне делать|посоветуй|посоветуйте|купить или продать|~совет",
   plan="план для|составь план|сделай план|как мне|как можно|шаги для|дорожная карта|стратегия для|~план|~стратегия",
   create="напиши|напишите|составь|создай|сгенерируй|сделай|разработай|переведи|улучши|исправь",
   execute="выполни|разместь ордер|купи сейчас|продай сейчас|отправь|удали|установи|разверни|забронируй|оплати|сделай это",
   monitor="уведоми|уведоми меня|напомни|напомни мне|следи|отслеживай|оповещение|оповещения|каждый день|каждый час|сообщи когда",
   diagnose="не работает|сломано|ошибка|ошибки|сбой|упал|диагностика|состояние системы|проблема с",
   market_strong="биткоин|биткойн|криптовалюта|криптовалюты|крипто|эфириум|биржа|трейдинг|инвестиции|инвестировать|инвестор|брокер|форекс|etf",
   market_weak="акции|портфель|индекс|фонд|цена|цены|рынок|рынки|золото|серебро|нефть|растёт|растет|падает|обвал|рост|падение|бычий|медвежий|пробой|ралли|купить|продать|покупка|продажа",
   human_strong="девушка|парень|жена|муж|друг|подруга|семья|мама|папа|мать|отец|брат|сестра|отношения|расставание|прости|извини|одинок|одинока",
   assets="биткоин=BTC|биткойн=BTC|эфириум=ETH|золото=GOLD|серебро=SILVER",
   emotion="страх|боюсь|испуган|тревога|тревожно|беспокоюсь|нервничаю|грустно|грусть|злой|злюсь|разочарован|стресс|паника|отчаяние|одиноко|стыд|вина|сожалею|счастлив|рад",
   crisis="хочу умереть|хочу покончить|самоубийство|убить себя|причинить себе вред|не хочу жить|не могу дышать|боль в груди|сердечный приступ",
   greet="привет|здравствуй|здравствуйте|спасибо|пока|отлично|супер|хорошо|доброе утро|добрый день|добрый вечер|спокойной ночи|как дела|кто ты|кто вы|большое спасибо",
   now="сегодня|сейчас|в настоящее время|текущий|последний|недавно|вчера|завтра|сегодня вечером|в реальном времени|онлайн",
   soft="цена|цены|новости|обновление",
   urgent="срочно|немедленно|быстро|скорее|как можно скорее|прямо сейчас",
   hyp="я думаю что|я считаю|я уверен|я уверена|очевидно|все знают|подтверди|докажи|без сомнения",
   anaphora="это|то же самое",
   follow="также|потом|затем|дальше|следующий|ещё раз|еще раз|продолжай|а как насчёт|а как насчет|расскажи больше",
   short="кратко|коротко|вкратце|резюме|одним словом|лаконично", long="подробно|детально|развёрнуто|развернуто|полностью|всесторонне")

# ====================================================================================== Chinese (simplified and traditional)
_L("zh", cjk=True,
   explain="是什么|是甚麼|什么是|什麼是|解释|解釋|介绍|介紹|告诉我|告訴我|讲讲|講講|含义|含義|意思|如何运作|如何運作|怎么运作|怎麼運作|怎么回事|怎麼回事",
   analyze="分析|评估|評估|检查|檢查|证据|證據|为什么|為什麼|為何|原因|是真的吗|是真的嗎|是否属实|是否屬實|验证|驗證",
   research="搜索|查找|查一下|调查|調查|最新消息|最新新闻|最新新聞|新闻|新聞|资料|資料",
   compare="比较|比較|对比|對比|区别|區別|差异|差異|哪个更好|哪個更好|优缺点|優缺點|相比",
   decide="应该|應該|该不该|該不該|要不要|值得|是好时机|是好時機|好时机|好時機|安全吗|安全嗎|怎么办|怎麼辦|建议|建議|买还是卖|買還是賣|能买吗|能買嗎|可以买吗|可以買嗎",
   plan="计划|計劃|规划|規劃|路线图|路線圖|步骤|步驟|策略|怎么做|怎麼做|如何才能|如何做",
   create="写一|寫一|帮我写|幫我寫|写个|寫個|创建|創建|生成|制作|製作|设计|設計|翻译|翻譯|改进|改進|修改|编写|編寫",
   execute="执行|執行|下单|下單|现在买|現在買|现在卖|現在賣|立即买|立即買|立即卖|立即賣|发送|發送|删除|刪除|安装|安裝|部署|预订|預訂|支付|去做|开始做|開始做",
   monitor="提醒我|通知我|告诉我当|告訴我當|监控|監控|监视|監視|跟踪|跟蹤|盯着|盯著|警报|警報|预警|預警|每天|每小时|每小時",
   diagnose="不工作|不能用|坏了|壞了|出错|出錯|错误|錯誤|崩溃|崩潰|故障|诊断|診斷|系统状态|系統狀態|有问题|有問題",
   market_strong="比特币|比特幣|加密货币|加密貨幣|数字货币|數字貨幣|以太坊|股票|股市|证券|證券|交易|投资|投資|基金|期货|期貨|外汇|外匯|行情|牛市|熊市|做多|做空|币圈|幣圈|仓位|倉位|纳斯达克|納斯達克",
   market_weak="价格|價格|市场|市場|黄金|黃金|白银|白銀|石油|上涨|上漲|下跌|暴跌|大涨|大漲|涨|漲|跌|买|買|卖|賣",
   human_strong="女朋友|男朋友|妻子|老婆|丈夫|老公|朋友|家人|家庭|妈妈|媽媽|爸爸|哥哥|姐姐|弟弟|妹妹|关系|關係|分手|道歉|孤独|孤獨",
   assets="比特币=BTC|比特幣=BTC|以太坊=ETH|以太幣=ETH|黄金=GOLD|黃金=GOLD",
   emotion="害怕|恐惧|恐懼|焦虑|焦慮|担心|擔心|紧张|緊張|难过|難過|伤心|傷心|悲伤|悲傷|生气|生氣|愤怒|憤怒|沮丧|沮喪|压力|壓力|恐慌|绝望|絕望|孤单|孤單|羞愧|内疚|內疚|后悔|後悔|开心|開心|高兴|高興",
   crisis="想死|不想活|自杀|自殺|轻生|輕生|结束生命|結束生命|伤害自己|傷害自己|活不下去|无法呼吸|無法呼吸|胸痛|心脏病发作|心臟病發作",
   greet="你好|您好|嗨|谢谢|謝謝|再见|再見|好的|太好了|晚安|早安|早上好|下午好|晚上好|你是谁|你是誰|最近怎么样|最近怎麼樣",
   now="今天|现在|現在|目前|当前|當前|最新|最近|昨天|明天|今晚|实时|實時|即时|即時|刚刚|剛剛",
   soft="价格|價格|新闻|新聞|更新|消息",
   urgent="紧急|緊急|马上|馬上|立刻|立即|尽快|盡快|赶紧|趕緊",
   hyp="我认为|我認為|我觉得|我覺得|我确定|我確定|显然|顯然|大家都知道|确认一下|確認一下|证明|證明|肯定|毫无疑问|毫無疑問",
   anaphora="这个|這個|那个|那個",
   follow="还有|還有|然后|然後|接着|接著|继续|繼續|再来|再來|下一个|下一個|那么|那麼",
   short="简短|簡短|简单说|簡單說|一句话|一句話|概括|总结|總結|一个字|一個字", long="详细|詳細|全面|深入|完整|具体|具體")

# ====================================================================================== Japanese
_L("ja", cjk=True,
   explain="とは|って何|ってなに|何ですか|なんですか|説明して|説明|教えて|解説|意味|仕組み|どういうこと",
   analyze="分析|評価|検証|調べて|なぜ|どうして|証拠|根拠|本当ですか|原因|理由",
   research="検索|探して|調査|最新ニュース|ニュース|リサーチ",
   compare="比較|比べて|違い|どちらが|どっちが|メリットとデメリット|優劣",
   decide="べきか|べきですか|すべき|買うべき|売るべき|買い時|売り時|いい時期|良い時期|大丈夫ですか|安全ですか|どうすれば|おすすめ|アドバイス|買うか売るか|買った方がいい|売った方がいい",
   plan="計画|プラン|ロードマップ|手順|ステップ|戦略|どうやって|やり方",
   create="書いて|作って|作成|生成|デザイン|翻訳|改善|修正|書き直し|考えて",
   execute="実行|注文|今すぐ買|今すぐ売|送信|送って|削除|インストール|デプロイ|予約|支払|やって",
   monitor="知らせて|通知して|リマインド|思い出させて|監視|見張って|追跡|アラート|毎日|毎時間",
   diagnose="動かない|動作しない|壊れ|エラー|不具合|クラッシュ|故障|診断|システム状態|問題が",
   market_strong="ビットコイン|btc|仮想通貨|暗号資産|イーサリアム|株式|株価|相場|取引|投資|ファンド|先物|為替|fx|チャート|ポートフォリオ|証券|日経|ナスダック|強気相場|弱気相場|ロング|ショート",
   market_weak="株|価格|値段|市場|ゴールド|銀|原油|上がる|下がる|暴落|急騰|上昇|下落|買う|売る|買い|売り",
   human_strong="彼女|彼氏|妻|夫|友達|友人|家族|母|父|兄|姉|弟|妹|関係|別れ|謝罪|孤独",
   assets="ビットコイン=BTC|イーサリアム=ETH|ゴールド=GOLD",
   emotion="怖い|恐怖|不安|心配|緊張|悲しい|辛い|つらい|怒り|腹が立つ|イライラ|ストレス|パニック|絶望|寂しい|恥ずかしい|罪悪感|後悔|嬉しい|幸せ",
   crisis="死にたい|消えたい|自殺|命を絶|自分を傷つけ|生きたくない|息ができない|胸が痛い|心臓発作",
   greet="こんにちは|こんばんは|おはよう|ありがとう|さようなら|了解|完璧|はじめまして|元気ですか|あなたは誰|どうも",
   now="今日|今|現在|最新|最近|昨日|明日|今夜|リアルタイム|ライブ|たった今",
   soft="価格|ニュース|更新|情報",
   urgent="至急|緊急|急いで|すぐに|今すぐ|大至急",
   hyp="と思う|と思います|確信|明らかに|みんな知って|確認して|証明して|間違いない|絶対",
   anaphora="これ|それ|あれ|この件",
   follow="それから|次に|続けて|もっと|さらに|他には|続き",
   short="簡単に|簡潔|短く|要約|一言で|手短に", long="詳しく|詳細|丁寧に|網羅|徹底的に")

# ====================================================================================== Korean
_L("ko", cjk=True,
   explain="무엇|뭐야|뭔가요|설명해|설명|알려줘|알려주세요|뜻|의미|어떻게 작동",
   analyze="분석|평가|검증|확인해|왜|증거|근거|사실인가|사실이야|원인|이유",
   research="검색|찾아줘|찾아봐|조사|최신 뉴스|뉴스|리서치",
   compare="비교|차이|어느 것이|어떤 게 더|뭐가 더 나아|장단점",
   decide="해야 할까|해야할까|사야|팔아야|사도 될까|팔까|지금이 좋은 시기|좋은 시기|안전한가|어떻게 해야|추천|조언|살까 팔까|사야 할까|팔아야 할까",
   plan="계획|플랜|로드맵|단계|전략|어떻게 하면|방법",
   create="써줘|작성|만들어|생성|디자인|번역|개선|수정|고쳐",
   execute="실행|주문|지금 사|지금 팔|전송|보내|삭제|설치|배포|예약|결제|해줘|해 줘",
   monitor="알림|리마인드|모니터링|감시|추적|매일|매시간|지켜봐",
   diagnose="작동하지 않|안 돼|안돼|고장|오류|에러|충돌|진단|시스템 상태|문제가",
   market_strong="비트코인|암호화폐|가상화폐|코인|이더리움|주식|주가|증시|거래|투자|펀드|선물|외환|차트|포트폴리오|증권|코스피|나스닥|상승장|하락장",
   market_weak="가격|시세|시장|원유|오른다|내린다|폭락|급등|상승|하락|매수|매도",
   human_strong="여자친구|남자친구|아내|남편|친구|가족|엄마|아빠|오빠|언니|동생|관계|이별|사과|외로",
   assets="비트코인=BTC|이더리움=ETH",
   emotion="무서|두려|불안|걱정|긴장|슬퍼|슬프|우울|화나|짜증|스트레스|패닉|절망|외로|부끄|죄책감|후회|기쁘|행복",
   crisis="죽고 싶|죽고싶|자살|목숨을|스스로 해치|살고 싶지 않|숨을 쉴 수 없|가슴 통증|심장마비",
   greet="안녕|안녕하세요|감사|고마워|잘가|알겠|완벽|처음 뵙겠|누구세요|잘 지내",
   now="오늘|지금|현재|최신|최근|어제|내일|오늘 밤|실시간|방금",
   soft="가격|시세|뉴스|업데이트|소식",
   urgent="긴급|급해|빨리|즉시|당장|서둘러",
   hyp="내 생각에|확신|분명히|당연히|다들 알|확인해줘|증명해|틀림없",
   anaphora="이거|그거|저거|이것|그것",
   follow="그리고|그다음|다음|계속|이어서|그럼",
   short="간단히|짧게|요약|한마디로|간략히", long="자세히|상세히|구체적으로|철저히|길게")

# ---------------------------------------------------------------------------------------------- derived sets
ALL_CJK_CUES: FrozenSet[str] = frozenset(
    [c for c, _, _ in CJK_TYPES] + [c for c, _, _ in CJK_DOMAINS] + [c for c, _ in CJK_ASSETS] + CJK_EMOTION + CJK_CRISIS)

EMOTION_WORDS: FrozenSet[str] = frozenset(w for w in EMOTION if " " not in w)
EMOTION_PHRASES: Tuple[str, ...] = tuple(" " + w + " " for w in EMOTION if " " in w)
CRISIS_PHRASES: Tuple[str, ...] = tuple(" " + c + " " for c in CRISIS)


def _build_vocab_index() -> Dict[str, Tuple[str, ...]]:
    """Words that identify a language: found in at most two languages' cues, not English, not tiny."""
    from ..core.util import STOPWORDS
    seen: Dict[str, Set[str]] = {}
    for lang, words in _VOCAB.items():
        for w in words:
            if len(w) >= 3 and w.replace("'", "").replace("-", "").isalpha() and w not in STOPWORDS:
                seen.setdefault(w, set()).add(lang)
    return {w: tuple(sorted(ls)) for w, ls in seen.items() if len(ls) <= 2}


VOCAB_INDEX: Dict[str, Tuple[str, ...]] = _build_vocab_index()


def stats() -> Dict[str, int]:
    """How much the lexicon knows (used by health and tests)."""
    return {"phrases": len(PHRASES), "words": len(WORDS), "cjk_cues": len(ALL_CJK_CUES), "domain_words": len(DOM_WORDS),
            "assets": len(ASSET_WORDS) + len(ASSET_PHRASES) + len(CJK_ASSETS), "emotion": len(EMOTION),
            "crisis": len(CRISIS) + len(CJK_CRISIS), "greetings": len(CONV_WORDS) + len(CONV_PHRASES) + len(CJK_CONV),
            "language_words": len(VOCAB_INDEX)}
