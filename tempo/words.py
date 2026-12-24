"""Divide lyrics into syllables and find the note each of them is sung on.

Timed lyrics only say when a line begins. align() lays all syllables of the song along all notes of the melody, in
order, so that lines begin close to their time and as few notes and syllables as possible are left over. A note
without a syllable of its own belongs to the syllable before it (a melisma); a syllable without a note stands with the
one before it, or where it is probably sung when no note is near.
"""
import re
import unicodedata

import numpy as np

HYPHEN, JOINED = 1, 2  # how a syllable goes on in the next one: with a hyphen, or with nothing between them
_VOWELS = 'aeiouyåäöáàâéèêëíîïóôúùûüœæøãõ'
_CJK = re.compile('[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]')
_LETTERS = re.compile(r"[^\W_]")
_COMMON = {'en': {'the', 'you', 'and', 'i', 'to', 'my', 'it', 'of', 'me'},
           'fr': {'je', 'et', 'les', 'le', 'la', 'des', 'est', 'tu', 'un'},
           'sv': {'och', 'jag', 'det', 'du', 'är', 'att', 'som', 'på', 'inte', 'mig', 'en'}}
# units that are not divided, and pairs that can begin a syllable
_UNITS = re.compile("sch|tch|dge|ch|ck|gh|ng|ph|sh|th|wh|qu|.")
_STARTS = {a + b for a in 'bcdfgkptv' for b in 'lr'} - {'dl', 'tl', 'vl'} | {'tw', 'gn', 'kn'}
_WHOLE = {'every': ('ev', 'ery'), 'evening': ('eve', 'ning'), 'business': ('busi', 'ness'), 'people': ('peo', 'ple'),
          'being': ('be', 'ing'), 'idea': ('i', 'de', 'a'), 'area': ('a', 're', 'a'), 'yeah': ('yeah',), 'quiet': ('qui', 'et'), 'diet': ('di', 'et'), 'science': ('sci', 'ence'),
          'different': ('dif', 'ferent'), 'lonely': ('lone', 'ly')}


def language(text):
    """'en', 'fr' or 'sv', which have rules of their own, or ''."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    share = {k: sum(w in common for w in words) / max(1, len(words)) for k, common in _COMMON.items()}
    best = max(share, key=share.get)
    return best if share[best] >= 0.08 else ''


def _nuclei(w, lang):
    """The vowels in the middle of every syllable of a word, as (start, end)."""
    out = []
    for m in re.finditer('[%s]+' % _VOWELS, w):
        a, b = m.span()
        if w[a] == 'u' and a and w[a - 1] == 'q' and b > a + 1:
            a += 1
        if w[a] == 'y' and a == 0 and b > 1:  # a consonant here: you, yes
            a += 1
        # two vowels that are two syllables
        cut = [a]
        for i in range(a + 1, b):
            pair, before, rest = w[i - 1:i + 1], w[max(0, i - 2):i - 1], w[i:]
            if lang == 'en':
                two = ((pair in ('ia', 'io') and before not in tuple('tscg')) or (pair == 'eo' and before != 'p')
                       or (pair == 'ua' and before not in ('q', 'g')) or (rest.startswith('ing') and pair[0] in 'yeou')
                       or (pair == 'ye' and i - 1 > a and rest in ('er', 'ers')))
            else:
                two = lang == 'sv' and w[i - 1] == 'i' and w[i] in 'aoeuå' or w[i] in 'ëï'
            if two:
                cut.append(i)
        out += list(zip(cut, cut[1:] + [b]))
    if len(out) > 1:
        a, b = out[-1]
        end = w[a:]
        silent = False
        if lang == 'en' and b - a == 1 and w[a - 1] not in _VOWELS:
            silent = ((end == 'e' and not re.search('[^%s]le$' % _VOWELS, w)) or (end == 'ed' and w[a - 1] not in 'td')
                      or (end == 'es' and w[a - 1] not in 'scxzg' and not re.search('(ch|sh)es$', w) and not re.search('[^%s]les$' % _VOWELS, w)))
        elif lang == 'fr' and b - a == 1 and w[a - 1] not in _VOWELS:
            silent = end in ('e', 'es', 'ent')
        if silent:
            out.pop()
    if lang == 'en':  # lonely, sometimes
        out = [(a, b) for k, (a, b) in enumerate(out) if not (
            0 < k < len(out) - 1 and w[a:b] == 'e' and w[a - 1] not in _VOWELS and
            (re.match('(ly|li(ness|er|est)|ness|less|ful|ment)', w[b:]) or re.match('some(thing|times?|one|body|where|how)', w)))]
    return out


def _divide(word, lang):
    """'Saturday,' -> ['Sa', 'tur', 'day,']"""
    w = word.lower()
    letters = [i for i, c in enumerate(w) if c.isalpha()]
    if not letters:
        return [word]
    a, b = letters[0], letters[-1] + 1
    stem = re.match(r"(.*?)['’](s|re|ll|d|ve|t|m)$", w[a:b]) if lang == 'en' else None  # there's, we're
    stem = a + len(stem.group(1)) if stem and re.search('[%s]' % _VOWELS, stem.group(1)) else b
    whole = _WHOLE.get(w[a:b]) if lang == 'en' else None
    if whole:
        cut = np.cumsum([a] + [len(x) for x in whole])[1:-1]
    else:
        cut, groups = [], _nuclei(w[:stem], lang)
        for (_, x), (y, _) in zip(groups, groups[1:]):
            units = [u.span() for u in _UNITS.finditer(w[x:y])]
            if lang == 'en' and w[y - 1:stem] in ('le', 'les', 'led') and y - 2 >= x and w[y - 3:y - 1] != 'ck':
                at = max(x, y - 2)  # lit-tle
            elif not units:
                at = x
            elif len(units) == 1:
                u = w[x:y]
                at = y if u in ('ck', 'ng', 'x', 'dge', 'tch') else x
            elif w[x:y][units[-2][0]:] in _STARTS:
                at = x + units[-2][0]
            else:
                at = x + units[-1][0]
            cut.append(at)
    edges = [0] + [int(c) for c in cut] + [len(word)]
    return [word[i:j] for i, j in zip(edges, edges[1:]) if j > i]


def syllables(text, lang=''):
    """-> [(text, how it goes on: 0, HYPHEN or JOINED), ...]. Signs that stand alone go with the word before them."""
    out, start = [], ''
    for word in unicodedata.normalize('NFC', text).split():
        if not _LETTERS.search(word):
            if out:
                out[-1] = (out[-1][0] + ' ' + word, out[-1][1])
            else:
                start = start + word + ' '
            continue
        if _CJK.search(word):
            parts = [(p, JOINED) for p in re.findall('%s[^%s]*|[^%s]+' % ((_CJK.pattern,) + (_CJK.pattern[1:-1],) * 2), word)]
        else:
            parts = []
            for piece in re.findall('[^-–—]+[-–—]*|[-–—]+', word):  # la-la
                if parts and not _LETTERS.search(piece):
                    parts[-1] = (parts[-1][0] + piece, JOINED)
                    continue
                cut = _divide(piece, lang)
                parts += [(p, JOINED if p[-1] in "'’" else HYPHEN) for p in cut[:-1]] + [(cut[-1], JOINED)]
        parts[-1] = parts[-1][0], 0
        parts[0], start = (start + parts[0][0], parts[0][1]), ''
        out += parts
    return out


def align(lines, notes, end):
    """lines: [(seconds, text), ...]. notes: the notes that begin, as [(start, end, 0..1 how clearly a syllable begins
    there), ...] in seconds. end: of the song.
    -> [{'text', 'more': see syllables(), 'note': index or None, 'time': where it is sung, 'line': index}, ...]"""
    lines = sorted((t, text) for t, text in lines)
    lang = language(' '.join(text for _, text in lines))
    items = []
    for n, (t, text) in enumerate(lines):
        until = min(t + 12, lines[n + 1][0] if n + 1 < len(lines) else end)
        depth, before = 0, 0  # inside brackets: another singer
        for k, (piece, more) in enumerate(syllables(text, lang)):
            depth += piece.count('(')
            items.append({'text': piece, 'more': more, 'line': n, 'first': k == 0, 'inside': before in (HYPHEN, JOINED),
                          'aside': depth > 0, 'from': t, 'until': until, 'note': None, 'time': t})
            depth -= piece.count(')')
            before = more
    N = len(notes)
    if not items:
        return []
    if N:
        at = np.array([a for a, _, _ in notes])
        clear = np.array([c for _, _, c in notes])
        rest = np.r_[1.0, [float(b[0] - a[1] > 0.12) for a, b in zip(notes, notes[1:])]]
        skip = np.r_[0, np.cumsum(0.2 + 1.6 * clear + 1.2 * rest)]  # a note without a syllable
        breath = np.r_[0, np.cumsum(3.0 * rest)]  # a rest inside a word
        best, back = np.r_[0.0, np.full(N, np.inf)], []  # best[j]: note j - 1 is the last one that is used
        for x in items:
            fit = 0.8 * (1 - clear) + 2.0 * np.maximum(0, np.maximum(x['from'] - 0.3 - at, at - x['until'] - 0.2))
            if x['first']:
                fit += 4.0 * np.maximum(0, np.abs(at - x['from']) - 0.35) + 2.0 * (1 - rest)  # a line starts after a breath
            inside = breath if x['inside'] else 0 * breath
            before = best - skip - inside
            least = np.minimum.accumulate(before)[:-1]
            which = np.maximum.accumulate(np.where(np.r_[True, before[1:] < np.minimum.accumulate(before)[:-1]], np.arange(N + 1), 0))[:-1]
            own = fit + skip[:-1] + inside[1:] + least
            stay = best + (0.7 if x['aside'] else 1.2 if x['inside'] else 2.2)
            new = np.r_[np.inf, own]
            take = new < stay
            back.append(np.where(take, np.r_[0, which], -1))
            best = np.where(take, new, stay)
        j = int((best + skip[-1] - skip).argmin())
        for x, b in zip(items[::-1], back[::-1]):
            if b[j] >= 0:
                x['note'], j = j - 1, int(b[j])
    # where the others are sung: between the ones that have a note
    for n in range(len(lines)):
        mine = [x for x in items if x['line'] == n]
        if not mine:
            continue
        known = [(k, notes[x['note']][0]) for k, x in enumerate(mine) if x['note'] is not None]
        pace = min(0.25, 0.9 * (mine[0]['until'] - mine[0]['from']) / len(mine))
        for k, x in enumerate(mine):
            left = max((p for p in known if p[0] <= k), default=None)
            right = min((p for p in known if p[0] > k), default=None)
            if left and right:
                x['time'] = left[1] + (right[1] - left[1]) * (k - left[0]) / (right[0] - left[0])
            elif left:
                x['time'] = left[1] + pace * (k - left[0])
            elif right:
                x['time'] = max(mine[0]['from'], right[1] - pace * (right[0] - k)) if mine[0]['from'] < right[1] else right[1] - pace * (right[0] - k)
            else:
                x['time'] = x['from'] + pace * k
    return items
