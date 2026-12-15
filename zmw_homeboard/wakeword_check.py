"""Whether the transcription of a wake word's trigger audio says the wake word ("Hey Jarvis").

openWakeWord (on the device) fires a lot on things that aren't the wake word, so its trigger audio is transcribed and
checked here. Canary, with no context and 2 s of audio, often mishears the wake word badly ("Hey John Bus", "HRPs"),
so a transcription passes if any of:
- a word in it is spelled close enough to "jarvis" (eg "Harvis", "Jervis");
- a word, or a run of up to _MAX_RUN words joined (eg "Edge of this"), sounds close enough to "jarvis" or "hey
  jarvis", by comparing their _phonetic keys, and has its J sound. How close depends on the device's wake word score: openWakeWord
  scores up to 1 even for misfires (eg "Oh, nice." at 0.99), so a high score doesn't do on its own, but it does
  make a looser match believable;
- a word or run is a known mishearing (_MISHEARINGS), for what's too far off to match any other way.
Tuned on the trigger checks in wakeword_dir (see wakeword.html).
"""
import difflib
import re

_WAKEWORD = 'jarvis'
# Spelled at least this close to _WAKEWORD, as difflib rates it (0 to 1), so "Sharvis" or "Jervis" pass but
# "service" or "harvest" don't
_SPELLING_MIN_SIMILARITY = 0.7

# The phrases a transcription is compared by sound with
_WAKEWORD_PHRASES = ('jarvis', 'heyjarvis')
# Sounds at least this close to one of _WAKEWORD_PHRASES. From history: real wake words misheard score 0.75 to 0.86,
# misfires up to 0.73. Only for what has _WAKEWORD_SOUND: with vowels and h all alike, plenty of words sound close
# enough otherwise ("harvest", "nervous", "how is"); when Canary loses it, it's usually a known mishearing
_WAKEWORD_SOUND = 'j'
_SOUND_MIN_SIMILARITY = 0.8
# A device wake word score at least _CONFIDENT_WW_SCORE makes a looser match by sound pass
_CONFIDENT_WW_SCORE = 0.8
_SOUND_MIN_SIMILARITY_CONFIDENT = 0.75

# Runs of up to this many words are also checked joined, for wake words split up (eg "Jar vis", "John Bus")
_MAX_RUN = 3

# Seen as transcriptions of real wake words, too far off to match otherwise. Words, or runs of words joined, without
# spaces nor punctuation
_MISHEARINGS = frozenset((
    'edgeofthis',
    'harris',
    'harry',
    'harrys',
    'hrps',
    'jobby',
    'joffe',
    'johnbus',
    'paydownplease',
    'travis',
))

# Letters (or groups) that sound alike, to one: tried in this order on a lowercase word
_SOUND_GROUPS = (('tch', 'j'), ('dge', 'j'), ('dg', 'j'), ('ch', 'j'), ('sh', 'j'), ('ph', 'f'), ('th', 't'),
                 ('ck', 'k'), ('qu', 'kw'), ('x', 'ks'))
# Then each letter to its class: lips (b, p, f, v, w), tongue on teeth (d, t), back of the throat (k, g, q, c), hiss
# (s, z), liquids (l, r), nasals (m, n). Vowels are all 'a'; h and y are dropped, as Canary often adds or drops them
_SOUND_CLASSES = {
    'b': 'b', 'p': 'b', 'f': 'b', 'v': 'b', 'w': 'b',
    'd': 't', 't': 't',
    'k': 'k', 'g': 'k', 'q': 'k', 'c': 'k',
    's': 's', 'z': 's',
    'j': 'j',
    'l': 'r', 'r': 'r',
    'm': 'n', 'n': 'n',
    'a': 'a', 'e': 'a', 'i': 'a', 'o': 'a', 'u': 'a',
    'h': '', 'y': '',
}


def _phonetic(word):
    """A rough key of how a lowercase word sounds: alike sounds to one letter, repeats collapsed. Eg "jarvis" is
    "jarbas", "harris" is "aras"."""
    for group, sound in _SOUND_GROUPS:
        word = word.replace(group, sound)
    # Soft g and c
    word = re.sub(r'g(?=[eiy])', 'j', word)
    word = re.sub(r'c(?=[eiy])', 's', word)
    key = []
    for c in word:
        c = _SOUND_CLASSES.get(c, c)
        if c and (not key or key[-1] != c):
            key.append(c)
    return ''.join(key)


_WAKEWORD_PHRASE_KEYS = tuple(_phonetic(p) for p in _WAKEWORD_PHRASES)


def _similarity(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def _sound_similarity(word):
    """How close word sounds to the closest of _WAKEWORD_PHRASES (0 to 1); 0 without _WAKEWORD_SOUND."""
    key = _phonetic(word)
    if _WAKEWORD_SOUND not in key:
        return 0
    return max(_similarity(key, k) for k in _WAKEWORD_PHRASE_KEYS)


def _candidates(text):
    """What's compared with the wake word: each word in text, and each run of up to _MAX_RUN of them joined."""
    words = re.findall(r'[a-z]+', text.lower())
    return [''.join(words[i:i + n]) for n in range(1, _MAX_RUN + 1) for i in range(len(words) - n + 1)]


def heard_wakeword(text, ww_score):
    """Whether a transcription of a wake word's trigger audio says it: (accept, reason), reason being what matched,
    or what came closest. ww_score is the device's wake word score (None if unknown)."""
    candidates = _candidates(text)
    if not candidates:
        return False, 'nothing understood'

    for c in candidates:
        if c in _MISHEARINGS:
            return True, f"'{c}' is a known mishearing"

    spelled, spelled_sim = max(((c, _similarity(c, _WAKEWORD)) for c in candidates), key=lambda cs: cs[1])
    if spelled_sim >= _SPELLING_MIN_SIMILARITY:
        return True, f"'{spelled}' spelled like '{_WAKEWORD}' ({spelled_sim:.2f})"

    confident = ww_score is not None and ww_score >= _CONFIDENT_WW_SCORE
    min_sim = _SOUND_MIN_SIMILARITY_CONFIDENT if confident else _SOUND_MIN_SIMILARITY
    sounded, sound_sim = max(((c, _sound_similarity(c)) for c in candidates), key=lambda cs: cs[1])
    if sound_sim >= min_sim:
        return True, f"'{sounded}' sounds like 'hey {_WAKEWORD}' ({sound_sim:.2f}, needs {min_sim})"
    if sound_sim == 0:
        return False, f"no '{_WAKEWORD_SOUND}' sound, closest spelling is '{spelled}' ({spelled_sim:.2f})"
    return False, f"closest is '{sounded}' ({sound_sim:.2f} by sound, needs {min_sim})"
