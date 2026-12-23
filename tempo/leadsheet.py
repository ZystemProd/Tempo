"""Lead sheet: the bars of every section with their chords.

* analyse() runs in the background process. It recognises the chords (chords.py), finds the beats and
  bar lines (beats.py), and finds the sections from the sound of the bars (parts.py). The result is stored with the song's analysis under 'sheet'.
* build() turns that, the section markers and the user's own changes into bars, sections and rows.

The user's changes are stored per song: {'meter': beats per bar, 'shift': beats, 'per_row': bars,
'bar_lines': [seconds where a new bar starts], 'chords': [[bar start in seconds, 'G A/C#'], ...],
'melody': [[bar start in seconds, the notes of that bar as in build()], ...]}.
The melody comes from melody.py, when the song is split into instruments: 'melody' in the result of the analysis.
Chords and melody are always stored in the key of the recording and shown in the key that is playing.
"""
import bisect
import json
import re

import numpy as np

from . import beats as beats_mod
from . import chords as chords_mod
from . import naming
from . import notation
from . import parts as parts_mod
from . import progress
from . import sections as sections_mod
from . import words as words_mod

VERSION = 6
# Below this certainty (see chords.certainty) a chord gets a question mark. On eight real songs that was 1 in 12
# chords; almost half of those were wrong, and they were half of all the wrong ones.
SURE = 0.5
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


def _chord_changes(P, groups=2, rate=(chords_mod.SR, chords_mod.HOP)):
    """How much harmony and bass change at every frame of the beat network, 0 on average.
    P: probabilities that add up to `groups`, rate[0] / rate[1] frames a second."""
    cum = np.vstack([np.zeros(P.shape[1]), np.cumsum(P, axis=0, dtype=np.float64)])
    n = len(P)
    t = np.arange(int(n * rate[1] / rate[0] * beats_mod.FPS) + 1) / float(beats_mod.FPS)
    at = lambda s: np.clip(np.round((t + s) * rate[0] / rate[1]).astype(int), 0, n)
    mean = lambda a, b: (cum[b] - cum[a]) / np.maximum(b - a, 1)[:, None]
    old, new = mean(at(-0.55), at(-0.05)), mean(at(0.05), at(0.55))
    c = np.maximum(0, groups - np.sqrt(np.maximum(old * new, 0)).sum(axis=1)) / groups
    return c - c.mean()


def tempo_of(sheet):
    """Beats a minute, from all the beats that were found, so that a slower ending does not count much."""
    beats = np.asarray(sheet['beats'], dtype=np.float64)
    n = min(32, len(beats) - 1)
    return round(float(60.0 * n / np.median(beats[n:] - beats[:-n])), 1)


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
    # the more alike the bars themselves, the more they count: a verse can come back with one other chord
    W = np.clip((S - 0.6) / 0.4, 0, 1) * np.maximum(0, around - 0.75) / 0.25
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


def _bar_grid(found, meter, first, duration):
    """The answer of beats.track() for the whole recording: beat times, the first bar line, the bar lines that
    come early, the beats that start a bar, and what a new chord costs on every beat."""
    beats = all_beats(found, duration)
    first = first + int(np.argmin(np.abs(beats - found[0])))
    bar1 = float(beats[first[0]])
    lines = [round(float(beats[b]), 3) for a, b in zip(first[:-1], first[1:]) if b - a != meter]
    starts = bar_starts(beats, meter, bar1, 0, lines)
    pen = np.full(len(beats), 60.0)
    if meter % 2 == 0:  # the middle of the bar
        pen[[i + meter // 2 for i in starts if i + meter // 2 < len(beats)]] = 27.0
    pen[starts] = 9.0
    return beats, bar1, lines, starts, pen


def _labels(P, P2, edges, starts, meter, pen):
    """The chord on every beat. edges: the beat times and the end of the recording."""
    names, scores = chords_mod.beat_scores(P, edges, P2)
    fr = np.clip(np.round(edges * chords_mod.SR / chords_mod.HOP).astype(int), 0, len(P))
    scores[:, 0] -= np.diff(fr)  # 'no chord' has to be clear: quiet chords make the network doubt
    seventh = np.array([P[a:max(a + 1, b), 86:89].mean(axis=0) for a, b in zip(fr[:-1], fr[1:])])
    scores, seventh = _learn_from_repeats(scores, seventh, P, edges, starts, meter)
    return _sevenths([names[c] for c in chords_mod.decode(scores, pen)], seventh, starts)


def _changes(beats, labels):
    return [[round(float(beats[i]), 3), c] for i, c in enumerate(labels) if i == 0 or c != labels[i - 1]]


class _Draft:
    """The lead sheet while it is being made, for the window to show. It first grows with the beats, with the
    chords of the quick second network, and then follows the first network. Bars and chords may still change.
    This never changes the result, and when it fails the analysis goes on without it."""

    def __init__(self, P2, duration):
        self.P2, self.duration = P2, duration
        self.change = 8.0 * _chord_changes(P2, 1, (chords_mod.FPS2, 1))
        self.sketch = beats_mod.Sketch()
        self.grid = None

    def beats(self, act):
        """More of the song has been searched for beats: act is what is known from the start."""
        try:
            n = len(act)
            found, meter, first = self.sketch.add(act, np.pad(self.change[:n], (0, max(0, n - len(self.change)))))
            if len(found) < 8 or not len(first):
                return
            self.grid = _bar_grid(found, meter, first, self.duration) + (meter,)
            beats, pen = self.grid[0], self.grid[4]
            self._show(chords_mod.quick(self.P2, np.r_[beats, self.duration], pen), n / float(beats_mod.FPS))
        except Exception:
            self.grid = None

    def chords(self, P):
        """The first network has a better idea of the chords."""
        if self.grid:
            try:
                beats, _, _, starts, pen, meter = self.grid
                self._show(_labels(P, self.P2, np.r_[beats, self.duration], starts, meter, pen), self.duration)
            except Exception:
                self.grid = None

    def _show(self, labels, heard):
        """heard: the bars from this time on stay empty."""
        beats, bar1, lines, _, _, meter = self.grid
        labels = [c if t < heard - 0.05 else '' for t, c in zip(beats, labels)]
        progress.draft({'meter': meter, 'bar1': round(bar1, 3), 'lines': lines, 'start': 0.0, 'end': self.duration,
                        'beats': [round(float(t), 3) for t in beats], 'chords': _changes(beats, labels),
                        'heard': round(min(heard, self.duration), 3)})


def analyse(mono, P=None, act=None, band=None, P2=None):
    """mono: float32 at 22050 Hz. Returns the data for the lead sheet, including 'segments' (sections
    named Verse 1, Chorus...). band: the same song without drums and vocals, if
    there is one. P, act, P2: the output of the chord, beat and second chord network, when already known."""
    mono = np.asarray(mono, dtype=np.float32)
    duration = len(mono) / chords_mod.SR
    if band is not None and abs(len(band) - len(mono)) >= chords_mod.SR:
        band = None

    def heard(network, tell=None):
        mix = lambda A, B: np.vstack([(A[:len(B)] + B[:len(A)]) / 2, A[len(B):]])
        A = network(mono, tell)
        if band is None:  # drums and vocals hide chords
            return A
        return mix(A, network(np.asarray(band, dtype=np.float32), tell and (lambda B: tell(mix(A, B)))))
    if P2 is None:
        P2 = heard(lambda x, _: chords_mod.probabilities2(x))
    draft = _Draft(P2, duration) if progress.wanted() else None
    if act is None:
        act = beats_mod.activations(mono, draft and draft.beats)
    if P is None:
        P = heard(lambda x, tell: chords_mod.probabilities(x, heard=tell), draft and draft.chords)
    change = _chord_changes(P[:, :86])[:len(act)]
    found, meter, first = beats_mod.track(act, 8.0 * np.pad(change, (0, len(act) - len(change))))
    if len(found) < 8 or not len(first):
        raise ValueError('no steady beat found in this song')
    beats, bar1, lines, starts, pen = _bar_grid(found, meter, first, duration)
    edges = np.r_[beats, duration]
    labels = _labels(P, P2, edges, starts, meter, pen)
    chords = _changes(beats, labels)
    # silence at the start and end is not part of the song
    rms = np.array([np.sqrt(np.mean(mono[int(a * chords_mod.SR):max(int(b * chords_mod.SR), int(a * chords_mod.SR) + 1)] ** 2))
                    for a, b in zip(edges[:-1], edges[1:])])
    loud = np.flatnonzero(rms > 0.03 * np.median(rms))
    start = float(edges[loud[0]]) if len(loud) else 0.0
    end = float(edges[loud[-1] + 1]) if len(loud) else duration
    out = {'version': VERSION, 'meter': meter, 'bar1': round(bar1, 3), 'lines': lines,
           'beats': [round(float(t), 3) for t in beats], 'chords': chords,
           'sure': [round(100 * x) for x in chords_mod.certainty(P, P2, edges, labels)],  # for every beat, in percent
           'start': round(start, 3), 'end': round(end, 3)}
    progress.step('sections')
    bars = [i for i in starts if start - 1e-3 <= beats[i] < end - 1e-3]
    if len(bars) >= 2:
        be = np.r_[beats[bars], end]
        if len(bars) >= 8:
            first, kinds, cut, features, heard = parts_mod.find(mono, be)
            names = naming.names_of(kinds)
            out['parts'] = naming.pack(naming.summary(features, heard))
        else:  # too short to have parts
            first, names, cut = [0], ['A'], np.zeros(len(bars))
        out['cuts'] = [[round(float(t), 2), round(float(c), 2)] for t, c in zip(be[:-1], cut)]
        out['segments'] = [{'t': 0.0 if k == 0 else round(float(be[a]), 2), 'label': name}
                           for k, (a, name) in enumerate(zip(first, names))]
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


def key_signature(key, semis=0):
    """Sharps (above 0) or flats (below 0) of the key after transposing; 0 when the key is not known."""
    m = _KEY.match(key or '')
    if not m:
        return 0
    rest = m.group(3)
    minor = rest.lower().startswith('min') or rest.strip() == 'm' or rest.startswith('moll')
    tonic = _PC[m.group(1).upper()] + _acc(m.group(2)) + semis + (3 if minor else 0)
    return (0, -5, 2, -3, 4, -1, -6, 1, -4, 3, -2, 5)[tonic % 12]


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


# What the user corrected in the song itself; the rest ('per_row') is how they like to read it.
CORRECTIONS = ('chords', 'melody', 'bar_lines', 'shift', 'meter')


def corrections(song):
    """Everything the user corrected, with their own sections as 'sections'. Empty when they changed nothing."""
    d = {k: v for k, v in stored(song).items() if k in CORRECTIONS and v}
    if sections_mod.stored(song) is not None:
        d['sections'] = song['sections']
    return d


def swap_corrections(song, new):
    """-> the song fields 'leadsheet' and 'sections' with `new` (see corrections) in place of the user's present
    corrections. Those are put aside under 'before', so that they can always be brought back."""
    now, d = corrections(song), stored(song)
    before = now or (d.get('before') if not new else None)
    d = {k: v for k, v in d.items() if k not in CORRECTIONS and k != 'before'}
    d.update((k, v) for k, v in new.items() if k != 'sections')
    if before:
        d['before'] = before
    return {'leadsheet': json.dumps(d) if d else '', 'sections': new.get('sections') or ''}


def describe(found):
    """The result of corrections() in words: 'chords in 3 bars, your sections'."""
    n, m = len(found.get('chords') or ()), len(found.get('melody') or ())
    return ', '.join(text for text, there in (
        ('chords in %d bar%s' % (n, '' if n == 1 else 's'), n),
        ('the melody in %d bar%s' % (m, '' if m == 1 else 's'), m),
        ('your sections', found.get('sections')),
        ('moved bar lines', found.get('bar_lines') or found.get('shift')),
        ('beats per bar', found.get('meter'))) if there)


def same_shift(old, new, mine):
    """'All bars start a beat later' counts from the bar lines Tempo found. -> the shift that keeps the user's
    bar lines where they are when a new analysis found others."""
    shift = mine.get('shift') or 0
    a, b = np.array(old.get('beats') or ()), np.array(new['beats'])
    if not shift or not len(a) or not len(b):
        return shift
    near = lambda beats, t: int(np.argmin(np.abs(beats - t)))
    i = near(a, old['bar1']) + shift
    if i >= len(a):
        i -= mine.get('meter') or old['meter']
    return (near(b, a[i]) - near(b, new['bar1'])) % (mine.get('meter') or new['meter'])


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
    A bar: {'t', 'end', 'beats', 'chords': [(beat, label), ...], 'unsure': the numbers of the chords in that list that
    Tempo is not sure of, 'edited', 'at': its first beat in the sheet, 'notes':
    the melody as [[tick, ticks, midi, whether it goes on in the next bar], ...], 'tied': whether the first note goes on
    from the bar before, 'clear': how clearly a syllable begins on every note, 0..1, 'sung_edited'}; a section: {'name', 'a', 'b',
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
    sure = sheet.get('sure') or [100] * len(beats)  # the preview has none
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
        ends = [x for x, _ in inside[1:]] + [j - i]
        unsure = [k for k, ((a, _), b) in enumerate(zip(inside, ends)) if np.mean(sure[i + a:i + b]) < 100 * SURE]
        bars.append({'t': t, 'end': end, 'beats': j - i, 'chords': inside, 'unsure': unsure, 'edited': False, 'at': i,
                     'notes': [], 'clear': [], 'tied': False, 'sung_edited': False})
    # an upbeat before the first full bar only counts when there is harmony in it
    if len(bars) > 1 and bars[0]['beats'] < meter and all(c == 'N' for _, c in bars[0]['chords']):
        bars.pop(0)
    while len(bars) > 1 and all(c == 'N' for _, c in bars[-1]['chords']):
        bars.pop()
    lost = 0  # corrected chords that fit no bar
    for t, text in mine.get('chords') or []:
        b = min(bars, key=lambda b: abs(b['t'] - t), default=None)
        if b and abs(b['t'] - t) < 0.3 * (b['end'] - b['t']):
            words = text.split()
            b['chords'] = [(k * b['beats'] / len(words), w) for k, w in enumerate(words)]
            b['edited'], b['unsure'] = True, []
        else:
            lost += 1
    lost += _add_melody(bars, sheet.get('melody') or (), sheet.get('begins') or (), mine.get('melody') or ())
    out = {'meter': meter, 'bars': bars, 'sections': [], 'lost': lost}
    n = len(bars)
    if n:
        marks = [(k, s) for k, s in enumerate(sections) if s['t'] < bars[-1]['end']]
        if not marks:
            out['sections'] = [{'name': '', 'a': 0, 'b': n, 'marker': None}]
        else:
            t0 = np.array([b['t'] for b in bars])
            exact = all(np.min(np.abs(t0 - s['t'])) < 0.02 for _, s in marks if s['t'] > t0[0])  # on the bar lines
            if source == 'edited' or exact:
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


def _add_melody(bars, melody, begins, mine):
    """Put the melody in the bars, and then the user's own bars. -> how many of those fit nowhere."""
    k = 0
    for bar in bars:
        a, b = bar['at'] * notation.BEAT, (bar['at'] + bar['beats']) * notation.BEAT
        while k < len(melody) and melody[k][0] + melody[k][1] <= a:
            k += 1
        for n, (tick, ticks, midi) in enumerate(melody[k:], k):
            if tick >= b:
                break
            start, end = max(tick, a), min(tick + ticks, b)
            if end > start:
                bar['notes'].append([start - a, end - start, midi, tick + ticks > b])
                bar['clear'].append(begins[n] / 100 if n < len(begins) else 0.8)
    lost = 0
    for t, notes in mine:
        bar = min(bars, key=lambda b: abs(b['t'] - t), default=None)
        if bar and abs(bar['t'] - t) < 0.3 * (bar['end'] - bar['t']):
            bar['notes'], bar['sung_edited'] = [list(n) for n in notes if n[0] < bar['beats'] * notation.BEAT], True
            bar['clear'] = [0.8] * len(bar['notes'])
        else:
            lost += 1
    for bar, after in zip(bars, bars[1:] + [None]):  # a tie needs the same note on both sides
        if bar['notes']:
            tick, ticks, midi, on = bar['notes'][-1]
            on = bool(on and tick + ticks >= bar['beats'] * notation.BEAT and after and after['notes']
                      and after['notes'][0][0] == 0 and after['notes'][0][2] == midi)
            bar['notes'][-1][3] = on
            if on:
                after['tied'] = True
    return lost


def written_up(sheet, semis):
    """How many semitones higher the melody is written than it sounds, for a sheet that is transposed by `semis`."""
    return notation.octaves([(n[1], n[2]) for b in sheet['bars'] for n in b['notes']], semis)


def sung_bar(sheet, cell):
    """The bar whose melody is written in a cell of plain() or compact(): the first time it is played, unless the user
    corrected another one."""
    bars = sheet['bars']
    here = [i for i in cell['bars'] if bars[i]['beats'] == bars[cell['show']]['beats']]
    return next((i for i in here if bars[i]['sung_edited']), next((i for i in here if bars[i]['notes']), cell['show']))


def timed_words(lines, offset, bars):
    """Timed lyrics divided over the bars: -> for every bar a list of (beat, word, 0, 0), in the form of sung_words().
    Only the start of a line is known, so the time of each word in it is worked out from the length of the line."""
    out = [[] for _ in bars]
    if not bars:
        return out
    starts = [b['t'] for b in bars]
    lines = sorted((t + offset, text.strip()) for t, text in lines if t is not None)
    for k, (t, text) in enumerate(lines):
        if not re.search(r'\w', text) or t >= bars[-1]['end']:
            continue
        gap = lines[k + 1][0] - t if k + 1 < len(lines) else 1e9
        words = text.split()
        size = sum(len(w) + 1 for w in words)
        length = min(0.9 * gap, 0.11 * size)
        i = max(0, bisect.bisect_right(starts, t) - 1)
        if i + 1 < len(bars) and starts[i + 1] - t < 0.4 * (bars[i]['end'] - bars[i]['t']) / bars[i]['beats']:
            t = starts[i + 1]  # just before a bar line: it belongs to the next bar
        done = 0
        for w in words:
            at = t + length * done / size
            done += len(w) + 1
            i = max(0, bisect.bisect_right(starts, at + 0.02) - 1)
            b = bars[i]
            beat = b['beats'] * (at - b['t']) / (b['end'] - b['t'])
            out[i].append((min(b['beats'] - 1.0, max(0.0, beat)), w, 0, 0.0))
    return out


def sung_words(lines, sheet):
    """Timed lyrics under the notes of the melody: -> for every bar a list of (beat, syllable, how it goes on: 0 when
    the word ends or see words.syllables(), the beat until which it is held or 0). A syllable that is still held in the
    next bar comes back there without text. Bars without notes get whole words, as from timed_words()."""
    bars = sheet['bars']
    out = [[] for _ in bars]
    if not bars:
        return out
    starts = [b['t'] for b in bars]
    seconds = lambda i, tick: bars[i]['t'] + (bars[i]['end'] - bars[i]['t']) * tick / notation.BEAT / bars[i]['beats']
    notes, where = [], []
    for i, bar in enumerate(bars):
        for k, ((tick, ticks, _, _), clear) in enumerate(zip(bar['notes'], bar['clear'])):
            stop = seconds(i, tick + ticks)
            if k == 0 and bar['tied'] and notes:
                notes[-1][1] = stop
            else:
                notes.append([seconds(i, tick), stop, clear])
                where.append((i, tick / notation.BEAT))
    items = words_mod.align([(t, x) for t, x in lines if re.search(r'\w', x) and t < bars[-1]['end']], notes, bars[-1]['end'])
    put = []  # [bar, beat, text, how it goes on, note or None]
    for k, x in enumerate(items):
        n, before = x['note'], items[k - 1] if k else None
        if n is not None:
            put.append([*where[n], x['text'], x['more'], n])
            continue
        last = put[-1] if put else None
        if last and before['more']:  # the word goes on on the same note
            last[2:4] = last[2] + x['text'], x['more']
        elif last and last[4] is not None and (x['time'] < notes[last[4]][0] or (
                before['line'] == x['line'] and x['time'] < notes[last[4]][1] + 0.2)):
            last[2:4] = last[2] + ' ' + x['text'], x['more']
        else:
            i = max(0, bisect.bisect_right(starts, x['time'] + 0.02) - 1)
            beat = bars[i]['beats'] * (x['time'] - starts[i]) / (bars[i]['end'] - starts[i])
            put.append([i, min(bars[i]['beats'] - 1.0, max(0.0, beat)), x['text'], x['more'], None])
    sung = [p[4] for p in put if p[4] is not None] + [len(notes)]
    after = dict(zip(sung, sung[1:]))
    for i, beat, text, more, n in put:
        held = []  # where the notes begin that are sung on this syllable too
        if n is not None and not more:
            for q in range(n + 1, after[n]):
                if notes[q][0] - notes[q - 1][1] > 0.12:
                    break
                held.append(where[q])
        last = held[-1] if held else (i, 0.0)
        out[i].append((beat, text, more, (last[1] if last[0] == i else float(bars[i]['beats'])) if held else 0.0))
        for j in range(i + 1, last[0] + 1):
            out[j].append((0.0, '', 0, last[1] if j == last[0] else float(bars[j]['beats'])))
    return [sorted(b, key=lambda x: x[0]) for b in out]


def said(words):
    """The words of a bar as one text. words: a list from timed_words() or sung_words()."""
    out = ''
    for _, text, more, _ in words:
        out += text + ('' if more or not text else ' ')
    return out.strip()


# ---------------------------------------------------------------- compact: repeat signs, endings and jumps
_BASE_NAME = re.compile(r'^(.*?)\s*(\d+)?$')


def _parts_of(label):
    """'A:maj/3' or 'A/C#' -> (root, kind, colour, bass): kind is the chord without its 7th, 9th..."""
    m = _CHORD.match(display(label))
    if not m:
        return (None, '', label if label not in ('N', 'N.C.', '') else 'N', None)
    root = (_PC[m.group(1).upper()] + _acc(m.group(2))) % 12
    bass = (_PC[m.group(4).upper()] + _acc(m.group(5))) % 12 if m.group(4) else root
    q = m.group(3).lower() if m.group(3) != 'M7' else 'maj7'
    if 'b5' in q or q.startswith(('dim', 'o', '°', 'ø')):
        kind = 'dim'
    elif 'sus' in q:
        kind = 'sus'
    elif q.startswith(('aug', '+')):
        kind = 'aug'
    elif q.startswith(('m', '-')) and not q.startswith('maj'):
        kind = 'min'
    else:
        kind = 'maj'
    return root, kind, q, bass


def _alike(a, b):
    """How two bars compare: 0 the same, 1 the same but for a detail worth a small note (a 7th, the bass
    note, a change one beat earlier or later), 2 different. A bar the user corrected is never seen
    as 'almost' another chord."""
    if a['beats'] != b['beats'] or len(a['parts']) != len(b['parts']):
        return 2
    out = 0
    for (s, x), (t, y) in zip(a['parts'], b['parts']):
        if abs(s - t) > 1.01 or x[:2] != y[:2]:
            return 2
        if x != y:
            if a['edited'] or b['edited'] or x[0] is None:
                return 2
            out = 1
        elif abs(s - t) > 0.01:
            out = 1
    return out


def _merge(bars, at):
    """One written bar for the bars `at` (one for each time it is played), or None when they differ too much.
    -> (index of the bar to show, [([times it differs, from 0], index of a bar that shows how), ...])."""
    votes = [(any(bars[i]['edited'] and _alike(bars[i], bars[j]) == 0 for j in at),
              sum(_alike(bars[i], bars[j]) == 0 for j in at), -k) for k, i in enumerate(at)]
    show = at[-max(votes)[2]]
    notes = []
    for k, i in enumerate(at):
        d = _alike(bars[show], bars[i])
        if d == 2:
            return None
        if d == 1:
            same = next((n for n in notes if _alike(bars[n[1]], bars[i]) == 0), None)
            if same:
                same[0].append(k)
            else:
                notes.append(([k], i))
    return (show, notes) if len(notes) <= 2 else None


def _repeat(bars, a, size, times):
    """Write bars a .. a + size * times as one repeat, with endings if the last bars differ.
    -> (cost, item) or None. The cost is about the number of written bars."""
    rows = [list(range(a + k * size, a + (k + 1) * size)) for k in range(times)]
    if size < 4 and all(_alike(bars[a], bars[i]) < 2 for i in rows[0]):
        return None  # one chord all the time: count in fours
    body = []
    for c in range(size):
        m = _merge(bars, [r[c] for r in rows])
        if m is None:
            break
        body.append((m, [r[c] for r in rows]))
    n = len(body)
    if 2 * n < size:
        return None
    endings = []  # the times each ending is for
    for k in range(times if n < size else 0):
        for e in endings:
            if all(_merge(bars, [rows[q][c] for q in e + [k]]) for c in range(n, size)):
                e.append(k)
                break
        else:
            endings.append([k])
    if len(endings) > 3 or (size < 4 and endings and endings[1:] != [[times - 1]]):
        return None  # short repeats only get a different last time: more is hard to follow
    ends = [(e, [(_merge(bars, [rows[q][c] for q in e]), [rows[q][c] for q in e]) for c in range(n, size)])
            for e in endings]
    noted = sum(bool(m[1]) for m, _ in body + [x for _, cells in ends for x in cells])
    if noted > size // 2:
        return None
    cost = n + (size - n) * len(ends) + 2.0 + (0.25 if size >= 4 else 0.5) * len(ends) + 0.4 * noted
    cost += 1.5 if size % 2 else 0.5 if size % 4 and size > 2 else 0.0
    return cost, {'times': times, 'body': body, 'endings': ends}


def _fold(bars, a, b):
    """The shortest way to write bars a..b-1: -> (cost, [item, ...])."""
    best = [None] * (b - a) + [(0.0, None, None)]
    for i in range(b - 1, a - 1, -1):
        k = i - a
        best[k] = (1.0 + best[k + 1][0], None, i + 1)
        for size in range(2, (b - i) // 2 + 1):
            for times in range(2, (b - i) // size + 1):
                r = _repeat(bars, i, size, times)
                if r is None:
                    break  # more times will not fit either
                end = i + size * times
                cost = r[0] + best[end - a][0] + (1.2 if k % min(size, 4) else 0.0)  # keep phrases whole
                if cost < best[k][0] - 1e-6:
                    best[k] = (cost, r[1], end)
    items, i = [], a
    while i < b:
        _, item, end = best[i - a]
        if item is None:
            if not items or 'times' in items[-1]:
                items.append({'bars': []})
            items[-1]['bars'].append(i)
        else:
            items.append(item)
        i = end
    return best[0][0], items


def compact(sheet):
    """The sheet written as short as possible: repeat signs, 1st/2nd endings, and one jump back (D.C. or D.S.,
    al Fine or al Coda). -> a list of blocks {'name', 'a', 'b', 'runs'}.
    A block is a section, or sections with the same name and the same chords. Its runs are
    lists of written bars that belong together:
    {'bars': [the bars it stands for], 'passes': [the time each of them is played, from 0], 'show': the bar whose
    chords are written, 'notes': [([times], bar), ...], 'group': id of the repeat or None, 'times': how often it is played,
    'open', 'close': repeat signs, 'ending': [times] on the bars of an ending, 'first', 'last': of the ending,
    'length': bars in the ending, on its first bar, 'marks': the signs of the jump, 'jump': 'D.C.' or 'D.S.'}.
    Bars that are played after the jump back have JUMP added to their time."""
    bars = [dict(b, parts=[(at, _parts_of(c)) for at, c in b['chords']]) for b in sheet['bars']]
    secs = sheet['sections']
    w = _Writer(bars)
    best = None
    for start, size, times in [(0, 0, 0)] + _returning(secs):
        def upto(m):
            """The first m sections, with this repeat of several sections in them."""
            if not times:
                return w.write(secs[:m])
            end = start + size * times
            whole = w.long_repeat(secs, start, size, times) if m >= end else None
            if whole is None:
                return None
            parts = [w.write(secs[:start]), whole, w.write(secs[end:m])]
            return sum(p[0] for p in parts), [b for p in parts for b in p[1]]
        for m in range(1, len(secs) + 1):
            head = upto(m)
            if head is None:
                continue
            if m == len(secs):
                if best is None or head[0] < best[0] - 1e-6:
                    best = (head[0], head[1], None)
                continue
            for jump in w.jumps(head[1], secs, m):
                rest = w.write(jump['rest'])
                cost = head[0] + rest[0] + jump['cost']
                if best is None or cost < best[0] - 1e-6:
                    best = (cost, head[1] + rest[1], dict(jump, head=len(head[1])))
    _, blocks, jump = best
    if jump:
        _mark(blocks, jump)
    return blocks


JUMP = 100  # added to the times of bars that are played after D.C. or D.S.


def _base(name):
    return _BASE_NAME.match(name).group(1)


def _joined(names):
    """One name for sections that are written once: 'Verse 1–2', 'Verse 1, 3', 'Chorus'."""
    numbers = [_BASE_NAME.match(x).group(2) for x in names]
    if len(set(names)) == 1:
        return names[0]
    if not all(numbers):
        return _base(names[0])
    row = [int(n) for n in numbers] == list(range(int(numbers[0]), int(numbers[0]) + len(numbers)))
    return '%s %s' % (_base(names[0]), '%s–%s' % (numbers[0], numbers[-1]) if row else ', '.join(numbers))


def _returning(secs):
    """Two or more sections that come back at once in the same order: [(first section, sections, times), ...]."""
    out = []
    key = [(_base(s['name']), s['b'] - s['a']) for s in secs]
    for size in range(2, len(secs) // 2 + 1):
        for i in range(len(secs) - 2 * size + 1):
            part = key[i:i + size]
            if len(set(part)) < 2 or not all(k[0] for k in part):
                continue
            times = 1
            while key[i + times * size:i + (times + 1) * size] == part:
                times += 1
                if times > 1:
                    out.append((i, size, times))
    return out


class _Writer:
    """Writes sections as short as possible, and finds where a jump back saves more."""

    def __init__(self, bars):
        self.bars = bars
        self.folds, self.wholes, self.group = {}, {}, 0

    def _fold(self, a, b):
        if (a, b) not in self.folds:
            self.folds[a, b] = _fold(self.bars, a, b)
        return self.folds[a, b]

    def _whole(self, a, size, times):
        """Neighbouring sections with the same chords as one repeat."""
        if (a, size, times) not in self.wholes:
            found = [r for r in (_repeat(self.bars, a, n, size * times // n)
                                 for n in range(2, size + 1) if size % n == 0) if r]
            self.wholes[a, size, times] = min(found, key=lambda r: r[0], default=(None, None))
        return self.wholes[a, size, times]

    def write(self, secs):
        """-> (cost, blocks), with repeats inside sections and of neighbouring sections."""
        total, blocks, k = 0.0, [], 0
        while k < len(secs):
            a, size = secs[k]['a'], secs[k]['b'] - secs[k]['a']
            cost, items = self._fold(a, secs[k]['b'])
            alone, end, j, base = cost, k + 1, k + 1, _base(secs[k]['name'])
            while base and j < len(secs) and _base(secs[j]['name']) == base and secs[j]['b'] - secs[j]['a'] == size:
                alone += self._fold(secs[j]['a'], secs[j]['b'])[0]
                j += 1
                c, item = self._whole(a, size, j - k)
                if item and c < alone - 1e-6:
                    cost, items, end = c, [item], j
            names = [s['name'] for s in secs[k:end]]
            name = _joined(names) + (' ×%d' % len(names) if len(names) > 1 and not _BASE_NAME.match(names[0]).group(2) else '')
            blocks.append({'name': name, 'color': secs[k]['name'], 'a': a, 'b': secs[end - 1]['b'],
                           'runs': [self._run(item) for item in items]})
            total += cost
            k = end
        return total, [b for b in blocks if b['runs']]

    def _run(self, item):
        if 'bars' in item:
            return [_written([i], [0], (i, []), None, 1) for i in item['bars']]
        n = item['times']
        self.group += 1
        run = [_written(at, list(range(n)), m, self.group, n) for m, at in item['body']]
        run[0]['open'] = True
        if not item['endings']:
            run[-1]['close'] = True
        for passes, cells in item['endings']:
            part = [dict(_written(at, passes, m, self.group, n), ending=passes) for m, at in cells]
            part[0]['first'] = part[-1]['last'] = True
            part[0]['length'] = len(part)
            part[-1]['close'] = passes != [n - 1]  # after the last time the music goes on
            run += part
        return run

    def long_repeat(self, secs, start, size, times):
        """Several sections between one pair of repeat signs, such as |: Verse Chorus :|. -> (cost, blocks) or None."""
        self.group += 1
        n = secs[start + size - 1]['b'] - secs[start]['a']
        blocks, noted, other = [], 0, 0
        for k in range(start, start + size):
            same = secs[k:start + size * times:size]
            cells = []
            for c in range(secs[k]['b'] - secs[k]['a']):
                at = [s['a'] + c for s in same]
                m = _merge(self.bars, at)
                if m is None:
                    if len({self.bars[i]['beats'] for i in at}) > 1:
                        return None
                    other += 1
                    m = (at[0], [([q], i) for q, i in enumerate(at) if _alike(self.bars[at[0]], self.bars[i])])
                noted += bool(m[1])
                cells.append(_written(at, list(range(times)), m, self.group, times))
            blocks.append({'name': _joined([s['name'] for s in same]), 'color': secs[k]['name'], 'a': secs[k]['a'],
                           'b': secs[k]['b'], 'runs': [cells]})
        if other > n // 8 or noted > n // 2:
            return None
        blocks[0]['runs'][0][0]['open'] = True
        blocks[-1]['runs'][0][-1]['close'] = True
        return n + 2.5 + 0.4 * noted + other, blocks

    def jumps(self, blocks, secs, m):
        """Ways to play the bars from section m on by jumping back into blocks. The bars played after the jump follow
        the written ones; repeats are not taken again unless that is what the song does ('with repeats').
        The chords decide, not the names of the sections: those are guesses, and often wrong.
        A jump is harder to read than a repeat, so it has to save more: least of all right where it would leave again."""
        begin, n = secs[m]['a'], secs[-1]['b']
        section = {i: s for s in secs[m:] for i in range(s['a'], s['b'])}
        for s, first in enumerate(blocks):
            if not first['name']:
                continue
            for again in (False, True):
                path = _path(blocks, s, again)
                if path is None:
                    continue
                best, noted, other = None, 0, 0
                for k, (cell, _, starts, ends, whole) in enumerate(path):
                    i = begin + k
                    if (i >= n or self.bars[cell['show']]['beats'] != self.bars[i]['beats']
                            or (i == section[i]['a'] and not (starts or cell['open']))):
                        break
                    d = _alike(self.bars[cell['show']], self.bars[i])
                    noted, other = noted + (d > 0), other + (d == 2)
                    done = i + 2 >= section[i]['b'] or ends or (k + 1) % 4 == 0
                    if done and whole and d < 2 and k >= 7 and other <= (k + 1) // 8 and noted <= (k + 1) // 3:
                        best = (k + 1, noted, other)
                if best:
                    size, noted, other = best
                    stop = begin + size
                    rest = [dict(x, a=max(x['a'], stop), name=x['name'] if x['a'] >= stop else 'Coda')
                            for x in secs[m:] if x['b'] > stop]
                    last = path[size - 1][0] is blocks[-1]['runs'][-1][-1]
                    yield {'path': [c[0] for c in path[:size]], 'begin': begin, 'rest': rest, 'again': again,
                           'top': s == 0, 'cost': 4.0 + 0.4 * noted + other + (4.0 if last else 0.0), 'bars': self.bars}


def _path(blocks, s, again):
    """The written bars from block s on in the order they are played after a jump: every repeat once with its last
    ending, or (again) all times. -> [(cell, block, starts the block, ends the block, no repeat is unfinished), ...],
    or None when playing the repeats again makes no difference or is not possible."""
    flat = [(c, b, c is b['runs'][0][0], c is b['runs'][-1][-1]) for b in blocks[s:] for r in b['runs'] for c in r]
    if not again:
        return [x + (True,) for x in flat if x[0]['ending'] is None or x[0]['times'] - 1 in x[0]['ending']]
    out, k = [], 0
    if flat[0][0]['group'] is not None and not flat[0][0]['open']:
        return None  # in the middle of a repeat
    while k < len(flat):
        g = flat[k][0]['group']
        j = k + 1
        while g is not None and j < len(flat) and flat[j][0]['group'] == g:
            j += 1
        if g is None:
            out.append(flat[k] + (True,))
        else:
            times = flat[k][0]['times']
            for q in range(times):
                mine = [x for x in flat[k:j] if x[0]['ending'] is None or q in x[0]['ending']]
                out += [x + (q == times - 1 and x is mine[-1],) for x in mine]
        k = j
    return out if len(out) > len(flat) else None


def _mark(blocks, jump):
    """Write the signs of a jump back, and add the bars that are played after it to the written ones."""
    word = 'D.C.' if jump['top'] else 'D.S.'
    path, head = jump['path'], blocks[:jump['head']]
    for k, cell in enumerate(path):
        i = jump['begin'] + k
        t = JUMP + sum(p >= JUMP for p in cell['passes'])
        cell['bars'].append(i)
        cell['passes'].append(t)
        cell['jump'] = word
        if _alike(jump['bars'][cell['show']], jump['bars'][i]):
            cell['notes'].append(([t], i))
    coda = bool(jump['rest'])
    if not jump['top']:
        path[0]['marks'].append('segno')
    path[-1]['marks'].append('to coda' if coda else 'fine')
    repeats = jump['again'] and any(c['group'] is not None for c in path)
    head[-1]['runs'][-1][-1]['marks'].append('%s al %s%s' % (word, 'Coda' if coda else 'Fine', ', with repeats' if repeats else ''))
    if coda:
        blocks[jump['head']]['runs'][0][0]['marks'].append('coda')


def _written(at, passes, merged, group, times):
    show, notes = merged
    return {'bars': list(at), 'passes': list(passes), 'show': show, 'notes': [([passes[k] for k in ks], i) for ks, i in notes],
            'group': group, 'times': times, 'open': False, 'close': False, 'ending': None, 'first': False, 'last': False,
            'marks': [], 'jump': ''}


def plain(sheet):
    """The sheet with every bar written out, in the same form as compact()."""
    return [{'name': s['name'], 'color': s['name'], 'a': s['a'], 'b': s['b'],
             'runs': [[_written([i], [0], (i, []), None, 1) for i in range(s['a'], s['b'])]]} for s in sheet['sections']]


def unsure(sheet, cell):
    """The numbers of the chords in a written bar that Tempo is not sure of: in at least half of the times it is played."""
    bars = sheet['bars']
    show = bars[cell['show']]
    if show['edited']:
        return []
    same = [bars[i] for i in cell['bars'] if [_parts_of(c)[:2] for _, c in bars[i]['chords']]
            == [_parts_of(c)[:2] for _, c in show['chords']]]
    return [k for k in range(len(show['chords'])) if 2 * sum(k in b['unsure'] for b in same) >= len(same)]


def ordinal(n):
    return '%d%s' % (n, 'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))


def _signs(text):
    """'Bbm7b5/F#' with real flat and sharp signs."""
    return re.sub(r'(?<=[A-G])b|b(?=\d)', '♭', text).replace('#', '♯')


def time_name(cell, k):
    """Which time a written bar is played: '2nd', or 'D.S.' after the jump back."""
    if k < JUMP:
        return ordinal(k + 1)
    return cell['jump'] + (' %d' % (k - JUMP + 1) if cell['passes'].count(JUMP + 1) else '')


def note_texts(sheet, cell, names, semis):
    """What differs in some of the times a written bar is played: ['2nd: G7', '3rd: C♯ on beat 4', 'D.S.: Em']."""
    out = []
    main = sheet['bars'][cell['show']]['chords']
    for passes, i in cell['notes']:
        other = sheet['bars'][i]['chords']
        a, b = ([_signs(display(c, names, semis)) for _, c in x] for x in (main, other))
        if a == b:
            what = ', '.join('%s on beat %d' % (c, at + 1) for (at, _), (was, _), c in zip(other, main, b) if at != was)
        else:
            what = ' '.join(b)
        out.append('%s: %s' % (', '.join(time_name(cell, p) for p in passes), what))
    return out
