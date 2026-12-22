"""Lead sheet: the bars of every section with their chords.

* analyse() runs in the background process. It recognises the chords (chords.py), finds the beats and
  bar lines (beats.py), and finds sections as stretches of bars whose
  chords and sound come back. The result is stored with the song's analysis under 'sheet'.
* build() turns that, the section markers and the user's own changes into bars, sections and rows.

The user's changes are stored per song: {'meter': beats per bar, 'shift': beats, 'per_row': bars,
'bar_lines': [seconds where a new bar starts], 'chords': [[bar start in seconds, 'G A/C#'], ...]}.
Chords are always stored in the key of the recording and shown in the key that is playing.
"""
import json
import re

import numpy as np

from . import beats as beats_mod
from . import chords as chords_mod
from . import progress

VERSION = 3
METERS = (2, 3, 4, 5, 6, 7, 8)


# ---------------------------------------------------------------- beats and bars
def all_beats(beats, duration):
    """The beat times, continued to the start and end of the recording (the beat tracker leaves out
    quiet stretches)."""
    b = [float(x) for x in beats]
    if len(b) < 4:
        return np.array(b)
    first = float(np.median(np.diff(b[:9])))
    last = float(np.median(np.diff(b[-9:])))
    head = []
    t = b[0] - first
    while t > -0.12 * first:
        head.append(max(0.0, t))
        t -= first
    t = b[-1] + last
    while t < duration - 0.3 * last:
        b.append(t)
        t += last
    return np.array(head[::-1] + b)


def bar_starts(beats, meter, bar1, shift=0, bar_lines=()):
    """Indexes of the beats that start a bar. bar1: the time of any beat that starts one."""
    n = len(beats)
    if not n:
        return []
    near = lambda t: int(np.argmin(np.abs(beats - t)))
    at = (near(bar1) + shift) % meter
    lines = sorted({near(t) for t in bar_lines})
    out = []
    i = at
    while i < n:
        out.append(i)
        nxt = i + meter
        cut = next((x for x in lines if i < x < nxt), None)
        i = nxt if cut is None else cut
    if at:  # an upbeat, or a first bar that is cut short
        out.insert(0, 0)
    return out


# ---------------------------------------------------------------- analysis (background process)
def _length_cost(n):
    """How unusual a section of n bars is."""
    if n < 3:
        return 1.2
    if n in (8, 16):
        return 0.0
    if n in (4, 12):
        return 0.15
    if n % 4 == 0:
        return 0.3
    return 0.45 if n % 2 == 0 else 0.75


def _chord_changes(P):
    """How much harmony and bass change at every frame of the beat network, 0 on average."""
    cum = np.vstack([np.zeros(86), np.cumsum(P[:, :86], axis=0, dtype=np.float64)])
    n = len(P)
    t = np.arange(int(n * chords_mod.HOP / chords_mod.SR * beats_mod.FPS) + 1) / float(beats_mod.FPS)
    at = lambda s: np.clip(np.round((t + s) * chords_mod.SR / chords_mod.HOP).astype(int), 0, n)
    mean = lambda a, b: (cum[b] - cum[a]) / np.maximum(b - a, 1)[:, None]
    old, new = mean(at(-0.55), at(-0.05)), mean(at(0.05), at(0.55))
    c = np.maximum(0, 2 - np.sqrt(np.maximum(old * new, 0)).sum(axis=1)) / 2
    return c - c.mean()


def _learn_from_repeats(scores, seventh, P, edges, starts, meter):
    """A verse that comes back is easier to hear the second time: add what the same bar says in the other
    places where the chords around it are the same."""
    full = [i for i, j in zip(starts, starts[1:]) if j - i == meter]
    n = len(full)
    if n < 8:
        return scores, seventh
    fr = np.clip(np.round(edges * chords_mod.SR / chords_mod.HOP).astype(int), 0, len(P))
    X = np.array([np.r_[tuple(P[fr[a]:max(fr[a] + 1, fr[b]), :86].mean(axis=0)
                              for a, b in ((i, i + (meter + 1) // 2), (i + meter // 2, i + meter)))] for i in full])
    S = _unit(X) @ _unit(X).T
    around = np.zeros((n, n))  # how alike the 8 bars around two bars are, before, after or on both sides
    pad = np.pad(S, 7, constant_values=0.0)
    for lag in range(1, n):
        d = np.diagonal(pad, lag)
        run = np.convolve(d, np.ones(8) / 8, mode='valid')  # run[k]: bars k-7 .. k
        best = np.lib.stride_tricks.sliding_window_view(run, 8).max(axis=1)[:n - lag]
        k = np.arange(len(best))
        around[k, k + lag] = around[k + lag, k] = best
    W = np.where(S > 0.6, np.maximum(0, around - 0.75), 0) / 0.25
    out, out7 = scores.copy(), seventh.copy()
    B7 = np.array([seventh[i:i + meter] for i in full])
    B = np.array([scores[i:i + meter] for i in full])
    top = W.max(axis=1)
    for a, i in enumerate(full):
        if top[a] > 0:
            other = np.tensordot(W[a], B, axes=1) / W[a].sum()
            out[i:i + meter] += top[a] * other
            out7[i:i + meter] = (B7[a] + np.tensordot(W[a], B7, axes=1)) / (1 + W[a].sum())
    return out, out7


def _sevenths(labels, seventh, starts):
    """Decide bar by bar if a plain major or minor chord has a 7th: the network is careful with them."""
    out = list(labels)
    line = set(starts)
    i = 0
    while i < len(labels):
        j = i + 1
        while j < len(labels) and labels[j] == labels[i] and j not in line:
            j += 1
        root, _, kind = labels[i].partition(':')
        base = {'maj': 'maj', 'maj7': 'maj', '7': 'maj', 'min': 'min', 'min7': 'min'}.get(kind)
        if base:
            _, major, minor = seventh[i:j].mean(axis=0)
            if base == 'maj':
                new = 'maj7' if major > max(0.33, minor) else '7' if minor > 0.33 else 'maj'
            else:
                new = 'min7' if minor > 0.42 else 'min'
            out[i:j] = [root + ':' + new] * (j - i)
        i = j
    return out


def _unit(X):
    return X / (np.linalg.norm(X, axis=-1, keepdims=True) + 1e-9)


def _find_sections(harmony, sound):
    """harmony: (bars, features) of the chords, sound: (bars, features) of the tone colour.
    Returns (first bar of every section, letter number of every section, boundary strength per bar)."""
    n = len(harmony)
    if n < 8:
        return [0], [0], np.zeros(n)
    H = _unit(harmony) @ _unit(harmony).T
    Z = _unit(sound) @ _unit(sound).T
    # 1. where the sound or harmony changes
    cut = np.zeros(n)
    for S, w in ((Z, 1.0), (H, 0.5)):
        nov = np.zeros(n)
        for i in range(2, n - 1):
            k = min(4, i, n - i)
            a, b = slice(i - k, i), slice(i, i + k)
            nov[i] = max(0.0, (S[a, a].mean() + S[b, b].mean()) / 2 - S[a, b].mean())
        cut += w * nov / (nov.max() + 1e-9)
    # 2. where a repeated stretch of chords starts or ends
    rep = np.zeros(n + 1)
    same = (H > 0.8) & (Z > -0.2)
    for lag in range(4, n):
        d = np.r_[False, np.diagonal(same, lag), False].astype(int)
        e = np.flatnonzero(np.diff(d))
        for a, b in zip(e[::2], e[1::2]):
            if b - a >= 4:
                for x in (a, a + lag, b, b + lag):
                    rep[x] += 1
    rep = rep[:n]
    rep[0] = 0
    cut += 0.8 * rep / (rep.max() + 1e-9)
    # 3. where other parts of the song start or stop being alike: row i of `alike` says how alike bar i is
    # to the bar any number of bars earlier or later
    for S in (np.maximum(0, H - 0.5) * 2, np.maximum(0, Z)):
        alike = np.zeros((n, 2 * n))
        for i in range(n):
            alike[i, n - i:2 * n - i] = S[i]
        cum = np.vstack([np.zeros(2 * n), np.cumsum(alike, axis=0)])
        nov = np.zeros(n)
        for i in range(2, n - 1):
            k = min(4, i, n - i)
            nov[i] = np.linalg.norm(cum[i + k] - 2 * cum[i] + cum[i - k]) / k
        nov = np.maximum(0, nov - np.median(nov))
        cut += 0.5 * nov / (nov.max() + 1e-9)
    # 4. the best division: strong boundaries, usual lengths, not too many sections
    best = np.full(n + 1, -np.inf)
    best[0] = 0.0
    prev = np.zeros(n + 1, dtype=int)
    for j in range(1, n + 1):
        for i in range(max(0, j - 32), j):
            s = best[i] + (cut[i] if i else 0.0) - 0.8 - 1.65 * _length_cost(j - i) - 0.1 * max(0, j - i - 16)
            if s > best[j]:
                best[j], prev[j] = s, i
    starts = []
    j = n
    while j > 0:
        j = int(prev[j])
        starts.append(j)
    starts = starts[::-1]
    # 5. sections with the same chords and a similar sound get the same letter
    ends = starts[1:] + [n]
    seg = list(zip(starts, ends))
    labels, first = [], []
    for a, b in seg:
        found = None
        score = 0.0
        for k, (c, d) in enumerate(first):
            m = min(b - a, d - c)
            if m < 0.5 * max(b - a, d - c):
                continue
            h = np.diagonal(H[a:a + m, c:c + m]).mean()
            z = float(_unit(sound[a:b].mean(axis=0)) @ _unit(sound[c:d].mean(axis=0)))
            if h > 0.8 and z > 0.0 and h + 0.3 * z > score:
                found, score = k, h + 0.3 * z
        if found is None:
            first.append((a, b))
            found = len(first) - 1
        labels.append(found)
    # two short halves of one section read better as one
    k = len(starts) - 1  # from the end, so that an intro stays on its own
    while k > 0:
        if labels[k] == labels[k - 1] and (starts + [n])[k + 1] - starts[k - 1] <= 8:
            del starts[k], labels[k]
        k -= 1
    return starts, labels, cut / (cut.max() + 1e-9)


def analyse(mono, P=None, act=None, band=None, P2=None):
    """mono: float32 at 22050 Hz. Returns the data for the lead sheet, including 'segments' (sections
    named A, B, C...). band: the same song without drums and vocals, if
    there is there is one. P, act, P2: the output of the chord, beat and second chord network, when already known."""
    from . import analysis
    mono = np.asarray(mono, dtype=np.float32)
    duration = len(mono) / chords_mod.SR
    if band is not None and abs(len(band) - len(mono)) >= chords_mod.SR:
        band = None

    def heard(network):
        A = network(mono)
        if band is not None:  # drums and vocals hide chords
            B = network(np.asarray(band, dtype=np.float32))
            n = min(len(A), len(B))
            A[:n] = (A[:n] + B[:n]) / 2
        return A
    if P is None:
        P = heard(chords_mod.probabilities)
    if P2 is None:
        P2 = heard(chords_mod.probabilities2)
    if act is None:
        act = beats_mod.activations(mono)
    change = _chord_changes(P)[:len(act)]
    found, meter, first = beats_mod.track(act, 8.0 * np.pad(change, (0, len(act) - len(change))))
    if len(found) < 8 or not len(first):
        raise ValueError('no steady beat found in this song')
    beats = all_beats(found, duration)
    first = first + int(np.argmin(np.abs(beats - found[0])))
    bar1 = float(beats[first[0]])
    lines = [round(float(beats[b]), 3) for a, b in zip(first[:-1], first[1:]) if b - a != meter]
    starts = bar_starts(beats, meter, bar1, 0, lines)
    edges = np.r_[beats, duration]
    mean = lambda X, a, b: X[a:max(a + 1, b)].mean(axis=0)
    pen = np.full(len(beats), 60.0)
    if meter % 2 == 0:  # the middle of the bar
        pen[[i + meter // 2 for i in starts if i + meter // 2 < len(beats)]] = 27.0
    pen[starts] = 9.0
    names, scores = chords_mod.beat_scores(P, edges, P2)
    fr = np.clip(np.round(edges * chords_mod.SR / chords_mod.HOP).astype(int), 0, len(P))
    scores[:, 0] -= np.diff(fr)  # 'no chord' has to be clear: quiet chords make the network doubt
    seventh = np.array([mean(P[:, 86:89], a, b) for a, b in zip(fr[:-1], fr[1:])])
    scores, seventh = _learn_from_repeats(scores, seventh, P, edges, starts, meter)
    labels = [names[c] for c in chords_mod.decode(scores, pen)]
    labels = _sevenths(labels, seventh, starts)
    chords = [[round(float(beats[i]), 3), c] for i, c in enumerate(labels) if i == 0 or c != labels[i - 1]]
    # silence at the start and end is not part of the song
    rms = np.array([np.sqrt(np.mean(mono[int(a * chords_mod.SR):max(int(b * chords_mod.SR), int(a * chords_mod.SR) + 1)] ** 2))
                    for a, b in zip(edges[:-1], edges[1:])])
    loud = np.flatnonzero(rms > 0.03 * np.median(rms))
    start = float(edges[loud[0]]) if len(loud) else 0.0
    end = float(edges[loud[-1] + 1]) if len(loud) else duration
    out = {'version': VERSION, 'meter': meter, 'bar1': round(bar1, 3), 'lines': lines,
           'beats': [round(float(t), 3) for t in beats], 'chords': chords,
           'start': round(start, 3), 'end': round(end, 3)}
    progress.step('sections')
    M = analysis._spectrogram(mono) @ analysis._mel_bands()
    T = np.log1p(1000.0 * M / (M.max() + 1e-9))
    bars = [i for i in starts if start - 1e-3 <= beats[i] < end - 1e-3]
    if len(bars) >= 2:
        be = np.r_[beats[bars], end]
        har, snd = [], []
        for a, b in zip(be[:-1], be[1:]):
            m = (a + b) / 2
            c = lambda t: int(np.clip(round(t * chords_mod.SR / chords_mod.HOP), 0, len(P)))
            har.append(np.r_[mean(P[:, :73], c(a), c(m)), mean(P[:, :73], c(m), c(b))])
            s = lambda t: int(np.clip(round(t * analysis.FPS), 0, len(T)))
            snd.append(mean(T, s(a), s(b)))
        snd = np.array(snd)
        snd = (snd - snd.mean(axis=0)) / (snd.std(axis=0) + 0.05)
        starts, labels, cut = _find_sections(np.array(har), snd)
        out['cuts'] = [[round(float(t), 2), round(float(c), 2)] for t, c in zip(be[:-1], cut)]
        out['segments'] = [{'t': 0.0 if k == 0 else round(float(be[a]), 2), 'label': chr(65 + min(lab, 25))}
                           for k, (a, lab) in enumerate(zip(starts, labels))]
    return out


# ---------------------------------------------------------------- chord names
_SHARP = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
_FLAT = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']
_MIXED = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
_PC = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11, 'H': 11}
_QUALITY = {'maj': '', 'min': 'm', 'sus4': 'sus4', 'sus2': 'sus2', 'dim': 'dim', 'aug': 'aug', '7': '7',
            'maj7': 'maj7', 'min7': 'm7', 'hdim7': 'm7b5', 'dim7': 'dim7', 'sus4(b7)': '7sus4', '9': '9',
            'maj9': 'maj9', 'min9': 'm9'}
_BASS = {'2': 2, 'b3': 3, '3': 4, '5': 7, 'b7': 10}
_CHORD = re.compile(r'^([A-Ha-h])([#b♯♭]?)([^/\s]*)(?:/([A-Ha-h])([#b♯♭]?))?$')
_KEY = re.compile(r'^\s*([A-Ga-g])([#b♯♭]?)\s*(.*)$')


def _acc(a):
    return {'#': 1, '♯': 1, 'b': -1, '♭': -1}.get(a, 0)


def note_names(key, semis=0):
    """Names for the 12 notes that suit the key (as text, e.g. 'Bb major') after transposing."""
    m = _KEY.match(key or '')
    if not m:
        return _MIXED
    tonic = (_PC[m.group(1).upper()] + _acc(m.group(2)) + semis) % 12
    rest = m.group(3)
    minor = rest.lower().startswith('min') or rest.strip() == 'm' or rest.startswith('moll')
    major = (tonic + 3) % 12 if minor else tonic
    if major in (0, 7):  # C, G: F# and C#, but Eb, Ab and Bb
        return _MIXED
    if major in (5, 10, 3, 8, 1, 6):  # F, Bb, Eb, Ab, Db, Gb
        return _FLAT
    return _SHARP


def display(label, names=_MIXED, semis=0):
    """'A:maj/3' (as recognised) or 'A/C#' (as typed) -> 'A/C#', transposed by semis."""
    if label in ('N', 'N.C.', ''):
        return 'N.C.' if label else ''
    if ':' in label:
        root, q = label.split(':', 1)
        q, _, bass = q.partition('/')
        r = _MIXED.index(root)
        out = names[(r + semis) % 12] + _QUALITY.get(q, q)
        return out + ('/' + names[(r + _BASS[bass] + semis) % 12] if bass else '')
    m = _CHORD.match(label)
    if not m or semis % 12 == 0:  # typed in this key: keep the user's spelling
        return label
    r = _PC[m.group(1).upper()] + _acc(m.group(2)) + semis
    out = names[r % 12] + m.group(3)
    if m.group(4):
        out += '/' + names[(_PC[m.group(4).upper()] + _acc(m.group(5)) + semis) % 12]
    return out


def typed(text, semis=0):
    """Check the chords a user typed ('G  A/C#') and move them back to the recording's key.
    Returns the cleaned-up text, or None when a word is not a chord."""
    words = []
    for w in re.split(r'[\s,|]+', text.strip()):
        if not w:
            continue
        if w.upper().replace('.', '') in ('NC', 'N') or w == '-':
            words.append('N')
        elif _CHORD.match(w):
            w = w[0].upper() + w[1:]
            words.append(display(w, _MIXED, -semis) if semis % 12 else w)
        else:
            return None
    return ' '.join(words)


# ---------------------------------------------------------------- the sheet
def stored(song):
    try:
        d = json.loads((song or {}).get('leadsheet') or '{}')
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def _place(times, bars, cuts):
    """The bar each section starts at: near its time, preferably at a clear change in the music and
    giving the sections usual lengths."""
    n = len(bars)
    t0 = np.array([b['t'] for b in bars])
    size = float(np.median(np.diff(t0))) if n > 1 else 2.0
    strength = np.zeros(n)
    for t, c in cuts or []:
        i = int(np.argmin(np.abs(t0 - t)))
        if abs(t0[i] - t) < 0.3 * size:
            strength[i] = c
    options = []
    for k, t in enumerate(times):
        near = int(np.argmin(np.abs(t0 - t)))
        opts = {}
        for i in range(max(0, near - 2), min(n, near + 3)):
            d = abs(t0[i] - t) / size
            if d <= 1.6 or i == near:
                opts[i] = 0.5 * d * d - 0.8 * strength[i]
        options.append({0: 0.0} if k == 0 and t0[0] >= t - size else opts)
    best = [{i: (c, None) for i, c in options[0].items()}]
    for k in range(1, len(options)):
        row = {}
        for i, c in options[k].items():
            prior = [(v[0] + 0.5 * _length_cost(i - j), j) for j, v in best[-1].items() if j < i]
            if prior:
                p, j = min(prior)
                row[i] = (p + c, j)
        if not row:  # no room: leave this section where the previous one is
            row = {j: (v[0], j) for j, v in best[-1].items()}
        best.append(row)
    i = min(best[-1], key=lambda x: best[-1][x][0] + 0.5 * _length_cost(n - x))
    out = [i]
    for k in range(len(best) - 1, 0, -1):
        i = best[k][i][1]
        out.append(i)
    return out[::-1]


def bars_per_row(lengths):
    """4, unless the song's sections divide clearly better into 3, 5 or 6."""
    total = float(sum(lengths)) or 1.0
    fit = {n: sum(x for x in lengths if x % n == 0) / total for n in (4, 3, 5, 6)}
    if fit[4] >= 0.5:
        return 4
    n = max((6, 5, 3), key=lambda k: fit[k])
    return n if fit[n] > fit[4] + 0.3 else 4


def build(sheet, sections, source, mine, duration):
    """-> {'meter', 'per_row', 'bars': [...], 'sections': [...]}.
    A bar: {'t', 'end', 'beats', 'chords': [(beat, label), ...], 'edited'}; a section: {'name', 'a', 'b',
    'marker'} with its bars a..b-1 and the index of the marker it comes from (None: before the first)."""
    beats = np.array(sheet['beats'])
    meter = mine.get('meter') if mine.get('meter') in METERS else sheet['meter']
    shift = mine.get('shift') or 0
    lines = []
    if meter == sheet['meter']:  # bars that are shorter than the others
        at = [int(np.argmin(np.abs(beats - t))) + shift for t in sheet.get('lines') or ()]
        lines = [float(beats[i]) for i in at if 0 <= i < len(beats)]
    starts = bar_starts(beats, meter, sheet['bar1'], shift, lines + list(mine.get('bar_lines') or ()))
    edges = np.r_[beats, max(duration, beats[-1] + 0.1)] if len(beats) else beats
    ch = sheet['chords']
    ct = np.array([c[0] for c in ch]) - 0.02
    label = lambda t: ch[max(0, int(np.searchsorted(ct, t, side='right')) - 1)][1]
    bars = []
    for k, i in enumerate(starts):
        j = starts[k + 1] if k + 1 < len(starts) else min(len(beats), i + meter)
        t, end = float(edges[i]), float(edges[j])
        if end <= sheet['start'] + 0.05 or t >= sheet['end'] - 0.25 * (end - t):
            continue
        inside = []
        for x in range(i, j):
            c = label((edges[x] + edges[x + 1]) / 2)
            if not inside or inside[-1][1] != c:
                inside.append((x - i, c))
        bars.append({'t': t, 'end': end, 'beats': j - i, 'chords': inside, 'edited': False})
    # an upbeat before the first full bar only counts when there is harmony in it
    if len(bars) > 1 and bars[0]['beats'] < meter and all(c == 'N' for _, c in bars[0]['chords']):
        bars.pop(0)
    while len(bars) > 1 and all(c == 'N' for _, c in bars[-1]['chords']):
        bars.pop()
    for t, text in mine.get('chords') or []:
        b = min(bars, key=lambda b: abs(b['t'] - t), default=None)
        if b and abs(b['t'] - t) < 0.3 * (b['end'] - b['t']):
            words = text.split()
            b['chords'] = [(k * b['beats'] / len(words), w) for k, w in enumerate(words)]
            b['edited'] = True
    out = {'meter': meter, 'bars': bars, 'sections': []}
    n = len(bars)
    if n:
        marks = [(k, s) for k, s in enumerate(sections) if s['t'] < bars[-1]['end']]
        if not marks:
            out['sections'] = [{'name': '', 'a': 0, 'b': n, 'marker': None}]
        else:
            if source == 'edited':
                t0 = np.array([b['t'] for b in bars])
                at = [int(np.argmin(np.abs(t0 - s['t']))) for _, s in marks]
            else:
                at = _place([s['t'] for _, s in marks], bars, sheet.get('cuts'))
            first = {}
            for (k, s), i in zip(marks, at):
                first[i] = (k, s['name'])  # two markers in one bar: the later one counts
            where = sorted(first)
            if where[0] > 0:
                if where[0] <= 1 and source != 'edited':
                    first[0] = first.pop(where[0])
                else:
                    first[0] = (None, '')
                where = sorted(first)
            for i, j in zip(where, where[1:] + [n]):
                out['sections'].append({'name': first[i][1], 'a': i, 'b': j, 'marker': first[i][0]})
    auto = bars_per_row([s['b'] - s['a'] for s in out['sections']])
    out['per_row'] = mine.get('per_row') or auto
    out['auto_per_row'] = auto
    return out
