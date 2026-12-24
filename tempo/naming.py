"""Name the parts of a song from its lyrics, its sound and its harmony together. numpy only.

parts.py listens to the song once, in the background, and keeps a short summary of every bar: what the sound
suggests, what the harmony and the tone colour are like, and which bars seem to have the same words. Here eight
very small networks read that summary next to the timed lyrics, if there are any: which lines come back, where
the singer pauses, where the title is sung, and which bars share their words or their harmony. It takes a
fraction of a second, so it can run again whenever the lyrics change. Trained for Tempo, see
assets/parts-LICENSE.txt.
"""
import base64
import os
import re

import numpy as np

from . import parts as parts_mod

WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'naming.npz')
SOUND = 1 + len(parts_mod.NAMES)  # numbers per bar from the network in parts.py
HARMONY, COLOUR = 24, 8           # numbers per bar for the harmony and for the tone colour
HEARD, SAME = 5, 48               # and for what the singing is like, and which bars seem to have the same words
SCALE = 16.0                      # the numbers are stored as whole numbers from -127 to 127
_FILLER = {'oh', 'ooh', 'ah', 'yeah', 'na', 'la', 'da', 'hey', 'uh', 'mm', 'whoa', 'woah', 'ohh', 'doo', 'ay', 'eh'}


# ---------------------------------------------------------------- the summary of the sound
def pack(X):
    """(bars, numbers) -> text that can be stored with the song."""
    return base64.b64encode(np.clip(np.round(X * SCALE), -127, 127).astype(np.int8).tobytes()).decode('ascii')


def unpack(text, bars):
    X = np.frombuffer(base64.b64decode(text), dtype=np.int8).astype(np.float64) / SCALE
    return X.reshape(bars, -1)


# ---------------------------------------------------------------- the lyrics
def _words(text):
    text = re.sub(r'\([^)]*\)', ' ', text.lower()) if re.sub(r'\([^)]*\)', '', text).strip() else text.lower()
    return re.findall(r"[^\W_]+", re.sub(r"['’`]", '', text))


def _matching(a, b):
    """Words in the longest stretch two lines share, and in the longest ones before and after it. The same as
    difflib.SequenceMatcher, which may be missing in the stand-alone app: a quick update cannot add it."""
    best, i, j = 0, 0, 0
    run = [0] * (len(b) + 1)
    for x in range(len(a)):
        run = [0] + [run[y] + 1 if a[x] == b[y] else 0 for y in range(len(b))]
        longest = max(run)
        if longest > best:
            y = run.index(longest)
            best, i, j = longest, x + 1 - longest, y - longest
    if not best:
        return 0
    return best + _matching(a[:i], b[:j]) + _matching(a[i + best:], b[j + best:])


def _same(a, b):
    """How alike two lines are, 0..1."""
    if a == b:
        return 1.0
    common = set(a) & set(b)
    if len(common) < 0.4 * max(len(set(a)), len(set(b))):
        return 0.0
    return 2.0 * _matching(a, b) / (len(a) + len(b))


def lyric_features(lines, times, title=''):
    """lines: [(seconds, text), ...], blank text for a pause. times: bar starts and the end of the song.
    -> (bars, 11) about the words of every bar, and (bars, bars) how much two bars share their words."""
    times = np.asarray(times, dtype=float)
    n = len(times) - 1
    F, L = np.zeros((n, 11)), np.zeros((n, n))
    size = float(np.median(np.diff(times)))
    stamps = sorted((float(t), _words(x or '')) for t, x in lines or () if t is not None)
    sung = [(t, w, next((u for u, _ in stamps[k + 1:]), t + 3 * size)) for k, (t, w) in enumerate(stamps) if w]
    if len(sung) < 4:
        return F, L
    m = len(sung)
    alike = np.zeros((m, m))
    for i in range(m):
        for j in range(i):
            alike[i, j] = alike[j, i] = _same(sung[i][1], sung[j][1])
    alike[alike < 0.6] = 0
    apart = np.abs(np.arange(m)[:, None] - np.arange(m)[None]) > 2
    # 'Artist - Title (Remastered)': any of the pieces may be the title
    names = [' '.join(_words(x)) for x in re.split(r'\s[-–—]\s', re.sub(r'[(\[].*', '', title or ''))]
    names = [' %s ' % x for x in names if x]
    first = {}
    for k, (_, words, _) in enumerate(sung):
        for w in words:
            first.setdefault(w, k)
    line_of = np.full(n, -1)  # the line that is sung in a bar, and which bar of that line it is
    bar_of = np.zeros(n, dtype=int)
    F[:, 0] = 1  # there are lyrics
    before = times[0] - 4 * size
    for k, (t, words, following) in enumerate(sung):
        end = min(following, t + 0.45 * len(words) + 1.0)
        a = int(np.clip(np.searchsorted(times, t + 0.3 * size, side='right') - 1, 0, n - 1))
        b = int(np.clip(np.searchsorted(times, end - 0.3 * size, side='right') - 1, a, n - 1))
        if line_of[a] < 0 or F[a, 2] == 0:
            F[a, 2] = 1
            F[a, 3] = np.clip((t - before) / size, 0, 4) / 4
            F[a, 10] = np.clip((t - times[a]) / size, -0.5, 1)  # just before the bar line, or some way into the bar
        for i in range(a, b + 1):
            if line_of[i] < 0 or i == a:
                line_of[i], bar_of[i] = k, i - a
                F[i, 1] = 1
                F[i, 4] = np.log1p((alike[k] * apart[k]).sum())
                F[i, 5] = float(any(x in ' %s ' % ' '.join(words) for x in names))
                F[i, 6] = np.mean([first[w] == k for w in words])
                F[i, 7] = np.mean([w in _FILLER for w in words])
                F[i, 8] = min(len(words), 12) / 12
        before = end
    last = np.flatnonzero(F[:, 1])
    F[last[-1] + 1:, 9] = 1  # after the last word
    on = np.flatnonzero(line_of >= 0)
    L[np.ix_(on, on)] = alike[np.ix_(line_of[on], line_of[on])] * (bar_of[on][:, None] == bar_of[on][None])
    L[on, on] = 1
    return F, L


# ---------------------------------------------------------------- the network
def _clues(x, words, L):
    """What all the networks read. x: (bars, numbers) the summary of the sound. words, L: lyric_features()."""
    n = len(x)
    out, harmony, colour, heard, same = np.split(x, np.cumsum([SOUND, HARMONY, COLOUR, HEARD]), axis=1)
    h, c, s = parts_mod._unit(harmony), parts_mod._unit(colour), parts_mod._unit(same)
    S = np.stack([c @ c.T, h @ h.T, L, s @ s.T])
    place = parts_mod._place(n)
    change = np.concatenate([np.c_[parts_mod._changes(S[k]), place] for k in ([0, 1], [1, 2], [3, 3])], axis=1)
    bars = np.c_[out, 2 * h, 2 * c, words, 1 / (1 + np.exp(-heard))]
    return [v.astype(np.float32) for v in (out, bars, change, S)]


def _network(clues, w):
    """-> (bars, 1 + kinds) like parts._network(), now with everything taken into account."""
    out, bars, change, S = clues
    y = parts_mod._linear(bars, w, 'inp') + parts_mod._linear(change, w, 'edge')
    y = parts_mod._blocks(y, S, w)
    return w['res'] * out + parts_mod._linear(parts_mod._layer_norm(y, w, 'n'), w, 'out')


_weights = {}


def _load():
    if not _weights:
        with np.load(WEIGHTS) as f:
            w = {k: f[k].astype(np.float32 if '/' in k else np.float64) for k in f.files}
        nets = sorted({k.split('/')[0] for k in w if '/' in k})
        _weights['nets'] = [{k[len(m) + 1:]: v for k, v in w.items() if k.startswith(m + '/')} for m in nets]
        _weights.update({k: v for k, v in w.items() if '/' not in k})
    return _weights


def summary(features, said):
    """The short summary to keep with the song. features: parts.bar_features(), said: what the networks in
    parts.py made of them -> (bars, SOUND + HARMONY + COLOUR + HEARD + SAME)."""
    out, heard, same = said
    w = _load()
    n = len(features)
    z = features - features.mean(axis=(0, 1))
    z = z / (np.sqrt((z ** 2).mean(axis=(0, 1))) + 0.1)
    shape = parts_mod.band_shape(features)
    shape = (shape - shape.mean(axis=(0, 1))).reshape(n, 2, 4, 64).mean(axis=2).reshape(n, -1)
    colour = z.mean(axis=1)
    even = lambda X: X / (np.linalg.norm(X, axis=1).mean() + 1e-9)
    return np.c_[out, even(shape) @ w['harmony'], even(colour) @ w['colour'], heard, same]


def names_of(kinds):
    """Names for the parts; verses are numbered when there are several."""
    names, verses = [], 0
    for k in kinds:
        name = parts_mod.NAMES[k]
        if name == 'Verse' and list(kinds).count(k) > 1:
            verses += 1
            name = 'Verse %d' % verses
        names.append(name)
    return names


_last = {}


def sections(sheet, lines=None, title=''):
    """The sections of a song from its lead sheet data and its timed lyrics [(seconds, text), ...], if any.
    -> [{'t', 'name'}, ...], or None when the data has no summary (made by an older Tempo)."""
    times = [c[0] for c in sheet.get('cuts') or []]
    if not sheet.get('parts') or not times:
        return None
    asked = (sheet['parts'], tuple(times), sheet['end'], tuple(map(tuple, lines or ())), title)
    if _last.get('asked') != asked:  # the window asks again and again
        _last.update(asked=asked, found=_sections(sheet, times, lines, title))
    return _last['found'] and [dict(s) for s in _last['found']]


def _sections(sheet, times, lines, title):
    x = unpack(sheet['parts'], len(times))
    if x.shape[1] != SOUND + HARMONY + COLOUR + HEARD + SAME:
        return None
    words, L = lyric_features(lines, times + [sheet['end']], title)
    w = _load()
    clues = _clues(x, words, L)
    out = np.mean([_network(clues, net) for net in w['nets']], axis=0, dtype=np.float64)
    out[:, 3] += w['before_chorus'][0 if words.any() else 1]
    starts, kinds = parts_mod.divide(out, w['lengths'], w['follows'], *w['weights'])
    return [{'t': 0.0 if a == 0 else times[a], 'name': name} for a, name in zip(starts, names_of(kinds))]
