#!/usr/bin/env python3
""" Fast matcher experiment: map a natural language request to a service command, without an LLM.

Reads service descriptions (replies to get_mqtt_description, one *.json per service next to this script) and
builds a matcher from them:
- A service's transcription_keywords name its domain ('heating', 'boiler'). A command's transcription_keywords
  name its action ('on', 'warm up'); a command without them is matched by the words in its name.
- Params with "values" (a list, or a dotted path into the description such as "runtime_state.<key>") are
  filled by matching those values against the request. Every path must resolve to a non-empty list of strings,
  or the matcher refuses to start. Values are matched as spoken: 'TVRoomSnoopy' also matches 'tv room snoopy'.

A request matches the command that explains all of its words, preferring commands whose service the request
names (by a service keyword, or by a param value, eg 'cocina' is a light): 'turn on the heating' picks
zmw_heating, then its 'on' command. Requests often come from speech-to-text, so words are fuzzy matched against
the (small, closed) vocabulary: by spelling and by sound. Anything the matcher can't explain, or a tie between
commands, gives NO_MATCH instead of a guess.

Usage: ./fastmatchertest.py [-v] turn the cocina lights on
"""
import difflib
import glob
import json
import os
import re
import sys

DESCRIPTIONS_DIR = os.path.dirname(os.path.abspath(__file__))

# Generic English, shared by every service: words that carry no meaning for matching
FILLERS = {'the', 'a', 'an', 'please', 'can', 'could', 'would', 'you', 'will', 'turn', 'switch', 'put', 'set',
           'in', 'at', 'of', 'to', 'my', 'for', 'me', 'now', 'all', 'every', 'and', 'hey', 'just', 'it', 'this',
           'go'}
# A request starting with one of these is a question, not a command
QUESTION_WORDS = {'is', 'are', 'was', 'were', 'did', 'does', 'do', 'what', 'which', 'how', 'why', 'when', 'where'}
# Words in a command name that don't need to be said
NAME_NOISE = {'all', 'get', 'set', 'do'}

_CAMEL_SPLIT_RE = re.compile(r'(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-zA-Z])(?=[0-9])|_')


def phonetic(word):
    """ Rough sound-alike key: 'lites' and 'lights', 'kocina' and 'cocina' get the same key """
    w = word.lower()
    for src, dst in (('gh', ''), ('ph', 'f'), ('ck', 'k'), ('qu', 'k'), ('sh', 'x'), ('ch', 'x')):
        w = w.replace(src, dst)
    w = re.sub(r'c(?=[eiy])', 's', w)
    w = w.translate(str.maketrans('cqzvy', 'kssfi'))
    key = w[:1] + re.sub(r'[aeiouhw]', '', w[1:])
    return re.sub(r'(.)\1+', r'\1', key)


def similar(a, b):
    """ How alike two spoken strings are, 0..1 """
    if a == b:
        return 1.0
    if len(a) >= 4 and phonetic(a) == phonetic(b):
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def spoken_forms(value):
    """ Ways to say a value: 'TVRoomSnoopy' -> 'tvroomsnoopy', 'tv room snoopy' """
    return {value.lower(), ' '.join(p.lower() for p in _CAMEL_SPLIT_RE.split(value) if p)}


def phrases(keywords):
    """ Keywords as word tuples: ['on', 'warm up'] -> {('on',), ('warm', 'up')} """
    return {tuple(k.lower().split()) for k in keywords}


def find_phrases(tokens, wanted):
    """ The phrases in wanted that appear in tokens, in order """
    found = set()
    for phrase in wanted:
        n = len(phrase)
        if any(tuple(tokens[i:i + n]) == phrase for i in range(len(tokens) - n + 1)):
            found.add(phrase)
    return found


def resolve_values(desc, where, values):
    """ The list a param's values point to. Exits with an error if a path doesn't resolve to a list of strings. """
    if isinstance(values, str):
        resolved = desc
        for key in values.split('.'):
            if not isinstance(resolved, dict) or key not in resolved:
                sys.exit(f"{where}: values '{values}' don't resolve: no '{key}'")
            resolved = resolved[key]
        values = resolved
    if not (isinstance(values, list) and values and all(isinstance(v, str) for v in values)):
        sys.exit(f"{where}: values must be a non-empty list of strings, got {values!r}")
    return values


class Command:
    def __init__(self, desc, name, cmd):
        self.topic = desc['meta']['mqtt_topic']
        self.name = name
        self.svc_keywords = phrases(desc.get('transcription_keywords', []))
        if 'transcription_keywords' in cmd:
            self.keywords = phrases(cmd['transcription_keywords'])
        else:
            self.keywords = {(t,) for t in name.split('_') if t not in NAME_NOISE}
        self.required = {p for p in cmd['params'] if not p.endswith('?')}
        self.slots = {}  # param -> {spoken form: value}
        for pname, param in cmd['params'].items():
            if 'values' in param:
                values = resolve_values(desc, f"{self.topic}/{name}.{pname}", param['values'])
                self.slots[pname] = {f: v for v in values for f in spoken_forms(v)}

    def __str__(self):
        return f"{self.topic}/{self.name}"


def build_matcher(descs):
    cmds = [Command(desc, name, cmd) for desc in descs
            for name, cmd in desc['commands'].items() if not cmd.get('assistant_ignore', False)]

    # Shared service keywords are allowed (a request naming both services is just ambiguous), but worth knowing
    svc_keywords = {}
    for c in cmds:
        svc_keywords[c.topic] = c.svc_keywords
    for a in svc_keywords:
        for b in svc_keywords:
            if a < b and svc_keywords[a] & svc_keywords[b]:
                print(f"Warning: {a} and {b} share keywords {sorted(' '.join(p) for p in svc_keywords[a] & svc_keywords[b])}",
                      file=sys.stderr)
    # Within a service, a command whose keywords are all another command's can never be told apart from it
    for a in cmds:
        for b in cmds:
            if a is not b and a.topic == b.topic and a.keywords <= b.keywords:
                print(f"Warning: {a} can't be told apart from {b.name}: every keyword of it is also one of {b.name}'s",
                      file=sys.stderr)

    vocab = {w for c in cmds for p in c.keywords | c.svc_keywords for w in p}
    return cmds, vocab


def find_slot(tokens, cmd, debug):
    """ Best (param, value, (start, end)) for any of cmd's slots in tokens, or None. Longer matches win. """
    best = None
    for pname, forms in cmd.slots.items():
        for n in (3, 2, 1):
            for i in range(len(tokens) - n + 1):
                said = ' '.join(tokens[i:i + n])
                for form, value in forms.items():
                    score = similar(said, form)
                    if score < 0.85:
                        continue
                    rank = (len(form), score)
                    if best is None or rank > best[0]:
                        best = (rank, pname, value, (i, i + n))
    if best:
        debug.append(f"{cmd}: slot {best[1]}={best[2]} from '{' '.join(tokens[best[3][0]:best[3][1]])}' "
                     f"(score {best[0][1]:.2f})")
        return best[1:]
    return None


def correct(token, vocab, debug):
    """ A misheard word, as the vocabulary word it most likely is; unchanged if there's no clear candidate """
    if token in vocab or token in FILLERS:
        return token
    scored = sorted(((similar(token, w), w) for w in vocab), reverse=True)
    if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        debug.append(f"heard '{token}' as '{scored[0][1]}'")
        return scored[0][1]
    return token


def try_command(cmd, tokens, vocab, debug):
    """ (rank, args) if cmd explains every word in tokens, or (None, reason, unexplained words) """
    rest = list(tokens)
    args = {}
    slot = find_slot(rest, cmd, debug)
    if slot:
        pname, value, (start, end) = slot
        args[pname.rstrip('?')] = value
        del rest[start:end]
    rest = [correct(t, vocab, debug) for t in rest]
    # STT often hears 'off' as 'of'
    if 'of' in rest and not {'on', 'off'} & set(rest):
        rest = ['off' if t == 'of' else t for t in rest]

    svc_hits = find_phrases(rest, cmd.svc_keywords)
    cmd_hits = find_phrases(rest, cmd.keywords)
    explained = FILLERS | {w for p in svc_hits | cmd_hits for w in p}
    unexplained = [t for t in rest if t not in explained]
    if unexplained:
        return None, f"{cmd.name}: don't know what {unexplained} means", unexplained
    if not cmd_hits:
        return None, f"{cmd.name}: request doesn't say any of {sorted(' '.join(p) for p in cmd.keywords)}", []
    missing = {p for p in cmd.required if p.rstrip('?') not in args}
    if missing:
        return None, f"{cmd.name}: request doesn't say {sorted(missing)}", []
    # Naming the service (by keyword or by a param value) counts first, then how much of the action was said
    return (len(svc_hits) + (1 if args else 0), len(cmd_hits)), args


def match(text, cmds, vocab, debug):
    """ (command, args) for text, or (None, reason) """
    tokens = re.sub(r"[^a-z0-9' ]", ' ', text.lower()).split()
    if not tokens:
        return None, "empty request"
    if tokens[0] in QUESTION_WORDS:
        return None, "that's a question, not a command"

    matched, failed = [], []
    for cmd in cmds:
        result = try_command(cmd, tokens, vocab, debug)
        if result[0] is None:
            failed.append(result[1:])
        else:
            debug.append(f"{cmd}: candidate, rank {result[0]}")
            matched.append((result[0], cmd, result[1]))

    if matched:
        best = max(rank for rank, _, _ in matched)
        winners = [(cmd, args) for rank, cmd, args in matched if rank == best]
        if len(winners) == 1:
            return winners[0]
        return None, f"ambiguous: {[str(c) for c, _ in winners]}"

    unknown_everywhere = set.intersection(*(set(unknown) for _, unknown in failed))
    if unknown_everywhere:
        return None, f"no command knows what {sorted(unknown_everywhere)} means"
    # Closest commands first: the ones with the fewest words they couldn't explain
    fewest = min(len(unknown) for _, unknown in failed)
    reasons = [reason for reason, unknown in failed if len(unknown) == fewest]
    more = f" (and {len(reasons) - 3} more)" if len(reasons) > 3 else ''
    return None, '; '.join(reasons[:3]) + more


def main():
    argv = sys.argv[1:]
    verbose = bool(argv) and argv[0] == '-v'
    if verbose:
        argv = argv[1:]
    if not argv:
        print(__doc__.strip().split('\n')[-1])
        sys.exit(1)

    descs = []
    for path in sorted(glob.glob(os.path.join(DESCRIPTIONS_DIR, '*.json'))):
        with open(path, encoding='utf-8') as fp:
            descs.append(json.load(fp))
    cmds, vocab = build_matcher(descs)
    if verbose:
        for c in cmds:
            print(f"# {c}: service {sorted(' '.join(p) for p in c.svc_keywords)}, "
                  f"command {sorted(' '.join(p) for p in c.keywords)}, slots {[(p, len(v)) for p, v in c.slots.items()]}")

    debug = []
    cmd, result = match(' '.join(argv), cmds, vocab, debug)
    if verbose:
        for line in dict.fromkeys(debug):
            print(f"# {line}")
    if cmd is None:
        print(f"NO_MATCH: {result}")
        sys.exit(2)
    print(f"{cmd} {json.dumps(result)}")


if __name__ == '__main__':
    main()
