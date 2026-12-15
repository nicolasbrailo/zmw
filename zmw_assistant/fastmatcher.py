""" Fast matcher: maps a natural language request to a service command, without an LLM.

The commands a service offers are built from its description (get_mqtt_description reply):

- A service's transcription_keywords name its domain ('heating', 'boiler'). A command's transcription_keywords
  name its action ('on', 'warm up'); a command without them is matched by the words in its name.
- Params with "values" (a list, or a dotted path into the description such as "runtime_state.<key>") get the
  spoken forms of those values: 'TVRoomSnoopy' is also 'tv room snoopy', and 'snoopy' if no other value has it.
- Commands marked assistant_ignore are left out.

A request matches the command that explains all of its words, preferring commands whose service the request
names (by a service keyword, or by a param value, eg 'cocina' is a light): 'turn on the heating' picks
zmw_heating, then its 'on' command. Requests often come from speech-to-text, so words are fuzzy matched against
the (small, closed) vocabulary: by spelling and by sound. Anything the matcher can't explain, or a tie between
commands, is no match instead of a guess.
"""
import difflib
import functools
import re

# Words in a command name that don't need to be said
_NAME_NOISE = {'all', 'get', 'set', 'do'}

_CAMEL_SPLIT_RE = re.compile(r'(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-zA-Z])(?=[0-9])|_')


def _spoken_forms(value):
    """ Ways to say a value: 'TVRoomSnoopy' -> 'tvroomsnoopy', 'tv room snoopy' """
    return {value.lower(), ' '.join(p.lower() for p in _CAMEL_SPLIT_RE.split(value) if p)}


def _build_slot_forms(values):
    """ {spoken form: (value, is the whole name)} for a param's values. Besides the whole name, a value can be said
    by any run of words from it ('dinner time' for 'KitchenDinnerTime'), if no other value has that run. """
    forms = {f: (v, True) for v in values for f in _spoken_forms(v)}
    owners = {}
    for v in values:
        words = ' '.join(p.lower() for p in _CAMEL_SPLIT_RE.split(v) if p).split()
        for n in range(1, len(words)):
            for i in range(len(words) - n + 1):
                owners.setdefault(' '.join(words[i:i + n]), set()).add(v)
    for part, vs in owners.items():
        if len(vs) == 1 and part not in forms:
            forms[part] = (next(iter(vs)), False)
    return forms


def _phrases(keywords):
    """ Keywords as word tuples: ['on', 'warm up'] -> {('on',), ('warm', 'up')} """
    return {tuple(k.lower().split()) for k in keywords}


def _resolve_values(desc, where, values):
    """ The list a param's values point to. Raises ValueError if a path doesn't resolve to a list of strings. """
    if isinstance(values, str):
        resolved = desc
        for key in values.split('.'):
            if not isinstance(resolved, dict) or key not in resolved:
                raise ValueError(f"{where}: values '{values}' don't resolve: no '{key}'")
            resolved = resolved[key]
        values = resolved
    if not (isinstance(values, list) and values and all(isinstance(v, str) for v in values)):
        raise ValueError(f"{where}: values must be a non-empty list of strings, got {values!r}")
    return values


class Command:
    def __init__(self, desc, name, cmd):
        self.service = desc['meta']['name']
        self.topic = desc['meta']['mqtt_topic']
        self.name = name
        self.svc_keywords = _phrases(desc.get('transcription_keywords', []))
        if 'transcription_keywords' in cmd:
            self.keywords = _phrases(cmd['transcription_keywords'])
        else:
            self.keywords = {(t,) for t in name.split('_') if t not in _NAME_NOISE}
        self.required = {p for p in cmd['params'] if not p.endswith('?')}
        self.slots = {}  # param -> {spoken form: (value, is the whole name)}
        for pname, param in cmd['params'].items():
            if 'values' in param:
                values = _resolve_values(desc, f"{self.topic}/{name}.{pname}", param['values'])
                self.slots[pname] = _build_slot_forms(values)

    def __str__(self):
        return f"{self.topic}/{self.name}"

    @property
    def mqtt_topic(self):
        return f"{self.topic}/{self.name}"

    def mqtt_payload(self, args):
        """ The message to publish for matched args. A '<name>' param is a placeholder for a key: its value becomes
        the key, eg sonos' spotify_hijack {'<speaker_name>': 'TVRoom'} is sent as {'TVRoom': {}}. """
        payload = {}
        for pname, value in args.items():
            if pname.startswith('<') and pname.endswith('>'):
                payload[value] = {}
            else:
                payload[pname] = value
        return payload

    def describe(self):
        """ What this command matches on, for debugging """
        return {
            'service_keywords': sorted(' '.join(p) for p in self.svc_keywords),
            'keywords': sorted(' '.join(p) for p in self.keywords),
            'required': sorted(self.required),
            'slots': {pname: sorted({value for value, _ in forms.values()}) for pname, forms in self.slots.items()},
        }


def build_commands(desc):
    """ The commands in a service description. Raises ValueError if the description is broken. """
    return [Command(desc, name, cmd)
            for name, cmd in desc['commands'].items() if not cmd.get('assistant_ignore', False)]


def command_warnings(cmds):
    """ Problems in a set of commands that make some requests unmatchable or ambiguous """
    warnings = []
    # Shared service keywords are allowed (a request naming both services is just ambiguous), but worth knowing
    svc_keywords = {c.topic: c.svc_keywords for c in cmds}
    for a in svc_keywords:
        for b in svc_keywords:
            if a < b and svc_keywords[a] & svc_keywords[b]:
                warnings.append(f"{a} and {b} share keywords "
                                f"{sorted(' '.join(p) for p in svc_keywords[a] & svc_keywords[b])}")
    # Within a service, a command whose keywords are all another command's can never be told apart from it
    for a in cmds:
        for b in cmds:
            if a is not b and a.topic == b.topic and a.keywords <= b.keywords:
                warnings.append(f"{a} can't be told apart from {b.name}: every keyword of it is also one of {b.name}'s")
    return warnings


# Generic English, shared by every service: words that carry no meaning for matching
_FILLERS = {'the', 'a', 'an', 'please', 'can', 'could', 'would', 'you', 'will', 'turn', 'switch', 'put', 'set',
           'in', 'at', 'of', 'to', 'my', 'for', 'me', 'now', 'all', 'every', 'and', 'hey', 'just', 'it', 'this',
           'go'}
# How alike a said word must be to a vocabulary word, and words to a param value's name, to count as the same
_WORD_MATCH_CUTOFF = 0.8
_SLOT_MATCH_CUTOFF = 0.85
# Shorter names must be heard exactly: one wrong letter is too large a part of a short word ('all' vs 'wall')
_SLOT_MIN_FUZZY_LEN = 5
# How STT mishears 'off', in requests that don't say 'on' or 'off'. Too far from 'off' for fuzzy matching to catch.
_MISHEARD_OFF = {'of': 'off', 'fall': 'off'}
# A request starting with one of these is a question, not a command
_QUESTION_WORDS = {'is', 'are', 'was', 'were', 'did', 'does', 'do', 'what', 'which', 'how', 'why', 'when', 'where'}


# Bounded: requests are arbitrary text, so the caches would otherwise grow forever
@functools.lru_cache(maxsize=8192)
def _phonetic(word):
    """ Rough sound-alike key: 'lites' and 'lights', 'kocina' and 'cocina' get the same key """
    w = word.lower()
    for src, dst in (('gh', ''), ('ph', 'f'), ('ck', 'k'), ('qu', 'k'), ('sh', 'x'), ('ch', 'x')):
        w = w.replace(src, dst)
    w = re.sub(r'c(?=[eiy])', 's', w)
    w = w.translate(str.maketrans('cqzvy', 'kssfi'))
    key = w[:1] + re.sub(r'[aeiouhw]', '', w[1:])
    return re.sub(r'(.)\1+', r'\1', key)


@functools.lru_cache(maxsize=65536)
def _similar(a, b, cutoff):
    """ How alike two spoken strings are, 0..1; 0 if less than cutoff """
    if a == b:
        return 1.0
    if len(a) >= 4 and _phonetic(a) == _phonetic(b):
        return 0.9
    # Most pairs are nowhere near alike: rule them out with difflib's cheap upper bounds before the real ratio
    sm = difflib.SequenceMatcher(None, a, b)
    if sm.real_quick_ratio() < cutoff or sm.quick_ratio() < cutoff:
        return 0.0
    score = sm.ratio()
    return score if score >= cutoff else 0.0


def _find_phrases(tokens, wanted):
    """ The phrases in wanted that appear in tokens, in order """
    found = set()
    for phrase in wanted:
        n = len(phrase)
        if any(tuple(tokens[i:i + n]) == phrase for i in range(len(tokens) - n + 1)):
            found.add(phrase)
    return found


def _find_slot(tokens, cmd, debug):
    """ Best (param, value, (start, end)) for any of cmd's slots in tokens, or None. Whole names win over part of
    one, then longer matches. Filler words are never (all of) a name. """
    best = None
    for pname, forms in cmd.slots.items():
        longest = max(len(f.split()) for f in forms)
        for n in range(longest, 0, -1):
            for i in range(len(tokens) - n + 1):
                if all(t in _FILLERS for t in tokens[i:i + n]):
                    continue
                said = ' '.join(tokens[i:i + n])
                for form, (value, whole) in forms.items():
                    if len(form) < _SLOT_MIN_FUZZY_LEN and said != form:
                        continue
                    score = _similar(said, form, _SLOT_MATCH_CUTOFF)
                    if not score:
                        continue
                    rank = (whole, len(form), score)
                    if best is None or rank > best[0]:
                        best = (rank, pname, value, (i, i + n))
    if best:
        debug.append(f"{cmd}: slot {best[1]}={best[2]} from '{' '.join(tokens[best[3][0]:best[3][1]])}' "
                     f"(score {best[0][2]:.2f})")
        return best[1:]
    return None


def _correct(token, known, vocab, debug):
    """ A misheard word, as the vocab word it most likely is. Unchanged if there's no clear candidate, or if it's a
    known word (some command's, or a filler): it was heard right, even if it sounds like a vocab word. """
    if token in known or token in _FILLERS:
        return token
    scored = sorted(((_similar(token, w, _WORD_MATCH_CUTOFF), w) for w in vocab), reverse=True)
    if scored and scored[0][0] and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        debug.append(f"heard '{token}' as '{scored[0][1]}'")
        return scored[0][1]
    return token


def _try_command(cmd, tokens, known, debug):
    """ (rank, args) if cmd explains every word in tokens, or (None, reason, unexplained words, rank or None).
    The rank of a failed command is set when the request is about it, but some required param is missing: it
    can still make a request ambiguous. """
    rest = list(tokens)
    args = {}
    slot = _find_slot(rest, cmd, debug)
    if slot:
        pname, value, (start, end) = slot
        args[pname.rstrip('?')] = value
        del rest[start:end]
    if not {'on', 'off'} & set(rest):
        rest = [_MISHEARD_OFF.get(t, t) for t in rest]
    # Correct unknown words only towards this command's words: correcting towards any command's could turn a word
    # into another service's ('sets' sounds like shelly's 'stats' more than like scene's 'set')
    vocab = {w for p in cmd.keywords | cmd.svc_keywords for w in p}
    rest = [_correct(t, known, vocab, debug) for t in rest]

    svc_hits = _find_phrases(rest, cmd.svc_keywords)
    cmd_hits = _find_phrases(rest, cmd.keywords)
    explained = _FILLERS | {w for p in svc_hits | cmd_hits for w in p}
    unexplained = [t for t in rest if t not in explained]
    if unexplained:
        return None, f"{cmd.name}: don't know what {unexplained} means", unexplained, None
    if not cmd_hits:
        return None, f"{cmd.name}: request doesn't say any of {sorted(' '.join(p) for p in cmd.keywords)}", [], None
    # Naming the service (by keyword or by a param value) counts first, then how much of the action was said
    rank = (len(svc_hits) + (1 if args else 0), len(cmd_hits))
    missing = {p for p in cmd.required if p.rstrip('?') not in args}
    if missing:
        return None, f"{cmd.name}: request doesn't say {sorted(missing)}", [], rank
    return rank, args


def match(text, cmds, debug=None):
    """ (command, args) for text, or (None, reason why nothing matched). debug, if a list, collects how each
    command was tried. """
    debug = [] if debug is None else debug
    tokens = re.sub(r"[^a-z0-9' ]", ' ', text.lower()).split()
    if not tokens:
        return None, "empty request"
    if tokens[0] in _QUESTION_WORDS:
        return None, "that's a question, not a command"

    # Every word some command has: those were heard right
    known = {w for c in cmds for p in c.keywords | c.svc_keywords for w in p}
    matched, failed, incomplete = [], [], []
    for cmd in cmds:
        result = _try_command(cmd, tokens, known, debug)
        if result[0] is None:
            failed.append(result[1:3])
            if result[3] is not None:
                incomplete.append((result[3], cmd))
        else:
            debug.append(f"{cmd}: candidate, rank {result[0]}")
            matched.append((result[0], cmd, result[1]))

    if matched:
        best = max(rank for rank, _, _ in matched)
        winners = [(cmd, args) for rank, cmd, args in matched if rank == best]
        if len(winners) > 1:
            return None, f"ambiguous: {[str(c) for c, _ in winners]}"
        # A request that names no service ('pause') is ambiguous if another service has that action too, even if
        # that service's command is missing a param: picking the one that happens to need no params is a guess
        cmd, args = winners[0]
        if best[0] == 0:
            rivals = [str(c) for rank, c in incomplete if c.topic != cmd.topic and rank[0] == 0]
            if rivals:
                return None, f"ambiguous: {[str(cmd)] + rivals}"
        return cmd, args

    unknown_everywhere = set.intersection(*(set(unknown) for _, unknown in failed))
    if unknown_everywhere:
        return None, f"no command knows what {sorted(unknown_everywhere)} means"
    # Closest commands first: the ones with the fewest words they couldn't explain
    fewest = min(len(unknown) for _, unknown in failed)
    reasons = [reason for reason, unknown in failed if len(unknown) == fewest]
    more = f" (and {len(reasons) - 3} more)" if len(reasons) > 3 else ''
    return None, '; '.join(reasons[:3]) + more
