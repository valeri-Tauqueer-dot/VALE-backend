"""Small, fast helpers shared by every HEROIC engine.

Text handling is Unicode-aware: words in Devanagari, Arabic, Bengali, Cyrillic and other scripts stay whole
(combining marks are part of the word), accents are folded for matching, and every CJK character is its own token.
"""
from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from bisect import bisect_right
from typing import Dict, List, Optional, Set, Tuple

# Combining marks (Unicode Mn/Mc) and the zero-width joiners used by Indic and Persian scripts. Python's \w does not
# include them, so without this class a Hindi or Bengali word is cut into meaningless fragments.
_MARKS = "\u0300-\u036f\u0483-\u0487\u0591-\u05bd\u05bf\u05c1-\u05c2\u05c4-\u05c5\u05c7\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06dc\u06df-\u06e4\u06e7-\u06e8\u06ea-\u06ed\u0711\u0730-\u074a\u07a6-\u07b0\u07eb-\u07f3\u07fd\u0816-\u0819\u081b-\u0823\u0825-\u0827\u0829-\u082d\u0859-\u085b\u0898-\u089f\u08ca-\u08e1\u08e3-\u0903\u093a-\u093c\u093e-\u094f\u0951-\u0957\u0962-\u0963\u0981-\u0983\u09bc\u09be-\u09c4\u09c7-\u09c8\u09cb-\u09cd\u09d7\u09e2-\u09e3\u09fe\u0a01-\u0a03\u0a3c\u0a3e-\u0a42\u0a47-\u0a48\u0a4b-\u0a4d\u0a51\u0a70-\u0a71\u0a75\u0a81-\u0a83\u0abc\u0abe-\u0ac5\u0ac7-\u0ac9\u0acb-\u0acd\u0ae2-\u0ae3\u0afa-\u0aff\u0b01-\u0b03\u0b3c\u0b3e-\u0b44\u0b47-\u0b48\u0b4b-\u0b4d\u0b55-\u0b57\u0b62-\u0b63\u0b82\u0bbe-\u0bc2\u0bc6-\u0bc8\u0bca-\u0bcd\u0bd7\u0c00-\u0c04\u0c3c\u0c3e-\u0c44\u0c46-\u0c48\u0c4a-\u0c4d\u0c55-\u0c56\u0c62-\u0c63\u0c81-\u0c83\u0cbc\u0cbe-\u0cc4\u0cc6-\u0cc8\u0cca-\u0ccd\u0cd5-\u0cd6\u0ce2-\u0ce3\u0cf3\u0d00-\u0d03\u0d3b-\u0d3c\u0d3e-\u0d44\u0d46-\u0d48\u0d4a-\u0d4d\u0d57\u0d62-\u0d63\u0d81-\u0d83\u0dca\u0dcf-\u0dd4\u0dd6\u0dd8-\u0ddf\u0df2-\u0df3\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\u0eb1\u0eb4-\u0ebc\u0ec8-\u0ece\u0f18-\u0f19\u0f35\u0f37\u0f39\u0f3e-\u0f3f\u0f71-\u0f84\u0f86-\u0f87\u0f8d-\u0f97\u0f99-\u0fbc\u0fc6\u102b-\u103e\u1056-\u1059\u105e-\u1060\u1062-\u1064\u1067-\u106d\u1071-\u1074\u1082-\u108d\u108f\u109a-\u109d\u135d-\u135f\u1712-\u1715\u1732-\u1734\u1752-\u1753\u1772-\u1773\u17b4-\u17d3\u17dd\u180b-\u180d\u180f\u1885-\u1886\u18a9\u1920-\u192b\u1930-\u193b\u1a17-\u1a1b\u1a55-\u1a5e\u1a60-\u1a7c\u1a7f\u1ab0-\u1abd\u1abf-\u1ace\u1b00-\u1b04\u1b34-\u1b44\u1b6b-\u1b73\u1b80-\u1b82\u1ba1-\u1bad\u1be6-\u1bf3\u1c24-\u1c37\u1cd0-\u1cd2\u1cd4-\u1ce8\u1ced\u1cf4\u1cf7-\u1cf9\u1dc0-\u1dff\u200c-\u200d\u20d0-\u20dc\u20e1\u20e5-\u20f0\u2cef-\u2cf1\u2d7f\u2de0-\u2dff\u302a-\u302f\u3099-\u309a\ua66f\ua674-\ua67d\ua69e-\ua69f\ua6f0-\ua6f1\ua802\ua806\ua80b\ua823-\ua827\ua82c\ua880-\ua881\ua8b4-\ua8c5\ua8e0-\ua8f1\ua8ff\ua926-\ua92d\ua947-\ua953\ua980-\ua983\ua9b3-\ua9c0\ua9e5\uaa29-\uaa36\uaa43\uaa4c-\uaa4d\uaa7b-\uaa7d\uaab0\uaab2-\uaab4\uaab7-\uaab8\uaabe-\uaabf\uaac1\uaaeb-\uaaef\uaaf5-\uaaf6\uabe3-\uabea\uabec-\uabed\ufb1e\ufe00-\ufe0f\ufe20-\ufe2f"
_W = r"[\w" + _MARKS + r"]"
_TOKEN = re.compile(_W + r"+(?:['&.\-]" + _W + r"+)*")
_CJK_CH = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af"
_CJK = re.compile("[" + _CJK_CH + "]")
_CJK_SPLIT = re.compile("[" + _CJK_CH + "]|[^" + _CJK_CH + "]+")
_ACCENTS = re.compile("[\u0300-\u036f\u064b-\u065f\u0670\u0640]")
# One spelling for letters that Arabic, Persian and Urdu writers use interchangeably, and straight quotes for curly ones.
_NORM = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ی": "ي", "ې": "ي", "ے": "ي",
                       "ئ": "ي", "ک": "ك", "ہ": "ه", "ھ": "ه", "ۂ": "ه", "ە": "ه", "ں": "ن",
                       "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})

STOPWORDS = frozenset(
    "a an the and or but if then so of to in on at by for from with about as is are was were be been being am "
    "do does did can could should would will shall may might must i me my mine we us our you your he she it its "
    "they them their this that these those there here what which who whom whose when where why how please just "
    "also very really quite some any all more most much many".split()
)


def now_ns() -> int:
    return time.time_ns()


def mono_ns() -> int:
    return time.perf_counter_ns()


def norm(text: str) -> str:
    return " ".join(text.lower().split())


def fold(text: str) -> str:
    """Case- and accent-insensitive form used for matching. Indic and Arabic letters are kept; only diacritics go."""
    if text.isascii():
        return text.casefold()
    t = unicodedata.normalize("NFKD", text)
    t = _ACCENTS.sub("", t)
    return unicodedata.normalize("NFC", t).translate(_NORM).casefold()


def tokens(text: str) -> List[str]:
    t = text.lower()
    if "_" in t:
        t = t.replace("_", " ")
    out = _TOKEN.findall(t)
    if t.isascii() or not _CJK.search(t):
        return out
    res: List[str] = []
    for tok in out:
        if _CJK.search(tok):
            res.extend(_CJK_SPLIT.findall(tok))
        else:
            res.append(tok)
    return res


def ftokens(text: str) -> List[str]:
    """Tokens of the folded text (what the multilingual lexicon is matched against)."""
    return tokens(fold(text))


def content_tokens(text: str) -> List[str]:
    return [t for t in tokens(text) if t not in STOPWORDS]


def has_cjk(text: str) -> bool:
    return not text.isascii() and _CJK.search(text) is not None


# ------------------------------------------------------------------ script and language hints
_SCRIPT_TABLE = sorted([
    (0x0370, 0x03FF, "GREEK"), (0x0400, 0x052F, "CYRILLIC"), (0x0590, 0x05FF, "HEBREW"), (0x0600, 0x06FF, "ARABIC"),
    (0x0750, 0x077F, "ARABIC"), (0x08A0, 0x08FF, "ARABIC"), (0x0900, 0x097F, "DEVANAGARI"), (0x0980, 0x09FF, "BENGALI"),
    (0x0A00, 0x0A7F, "GURMUKHI"), (0x0A80, 0x0AFF, "GUJARATI"), (0x0B80, 0x0BFF, "TAMIL"), (0x0C00, 0x0C7F, "TELUGU"),
    (0x0C80, 0x0CFF, "KANNADA"), (0x0D00, 0x0D7F, "MALAYALAM"), (0x0E00, 0x0E7F, "THAI"), (0x3040, 0x30FF, "KANA"),
    (0x3400, 0x4DBF, "HAN"), (0x4E00, 0x9FFF, "HAN"), (0xAC00, 0xD7AF, "HANGUL"), (0xFB50, 0xFDFF, "ARABIC"),
    (0xFE70, 0xFEFF, "ARABIC"), (0xF900, 0xFAFF, "HAN"),
])
_SCRIPT_STARTS = [s for s, _, _ in _SCRIPT_TABLE]
_SCRIPT_LANG = {"DEVANAGARI": "hi", "BENGALI": "bn", "ARABIC": "ar", "CYRILLIC": "ru", "GREEK": "el", "HEBREW": "he",
                "THAI": "th", "HANGUL": "ko", "KANA": "ja", "HAN": "zh", "TAMIL": "ta", "TELUGU": "te",
                "GURMUKHI": "pa", "GUJARATI": "gu", "KANNADA": "kn", "MALAYALAM": "ml"}


def script_of(text: str) -> str:
    """The dominant script among the first letters of the text (LATIN when it is plain Latin text)."""
    if text.isascii():
        return "LATIN"
    counts: Dict[str, int] = {}
    seen = 0
    for ch in text[:400]:
        if not ch.isalpha():
            continue
        seen += 1
        cp = ord(ch)
        i = bisect_right(_SCRIPT_STARTS, cp) - 1
        name = "LATIN"
        if i >= 0 and _SCRIPT_TABLE[i][0] <= cp <= _SCRIPT_TABLE[i][1]:
            name = _SCRIPT_TABLE[i][2]
        counts[name] = counts.get(name, 0) + 1
    if not counts:
        return "LATIN"
    if counts.get("KANA") and counts.get("HAN"):
        return "KANA"                                    # Japanese mixes kana and kanji
    return max(counts.items(), key=lambda kv: kv[1])[0]


_FUNCTION_WORDS = {
    "en": "the is are what how why and to of in it you can should do does for with this that me my".split(),
    "es": "el la los las de que es un una por para con como esta debería mi mis y en no se lo del hoy ahora".split(),
    "pt": "o os as de que um uma por para com como está devo meu minha e em não se do da hoje agora".split(),
    "fr": "le les des que qu est un une pour avec comment pourquoi je mon ma et en ne pas du dois aujourd".split(),
    "de": "der die das den und ist was wie warum ich mein nicht für mit zu ein eine soll kann heute jetzt".split(),
    "it": "il lo gli di che è un una per con come perché io mio mia e in non del dovrei oggi adesso".split(),
    "tr": "bu bir ve ne nasıl neden ben benim için ile mi mı mu değil çok bugün şimdi".split(),
    "id": "yang dan di ke dari apa bagaimana mengapa saya tidak untuk dengan ini itu harus bisa hari sekarang".split(),
    "hi": "hai kya ka ki ke ko mujhe nahi nahin aur se mein main hoon kar karna chahiye batao kaise kyun aaj abhi ye yeh".split(),
}
_FW_INDEX: Dict[str, List[str]] = {}
for _lang, _ws in _FUNCTION_WORDS.items():
    for _w in _ws:
        _FW_INDEX.setdefault(fold(_w), []).append(_lang)


def language_of(text: str, toks: List[str], vocab: Optional[Dict[str, Tuple[str, ...]]] = None) -> str:
    """A cheap language hint (informational only). Scripts decide first; Latin text is voted by function words and,
    when given, by a vocabulary of words that belong to few languages."""
    sc = script_of(text)
    if sc != "LATIN":
        return _SCRIPT_LANG.get(sc, "und")
    votes: Dict[str, float] = {}
    for t in toks[:60]:
        f = fold(t)
        for lang in _FW_INDEX.get(f, ()):
            votes[lang] = votes.get(lang, 0.0) + 1.0
        if vocab:
            for lang in vocab.get(f, ()):
                votes[lang] = votes.get(lang, 0.0) + 1.5
    if not votes:
        return "en"
    order = ("es", "pt", "fr", "de", "it", "tr", "id", "hi", "en")
    best = max(votes.items(), key=lambda kv: (kv[1], -order.index(kv[0]) if kv[0] in order else -99))
    return best[0] if best[1] >= 1.5 and best[1] > votes.get("en", 0.0) else "en"


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def fingerprint(*parts: str) -> str:
    return hashlib.blake2b("\x1f".join(parts).encode("utf-8", "ignore"), digest_size=6).hexdigest()


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"
