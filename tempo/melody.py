"""Write out the sung melody. numpy only, and only for songs that are split into instruments: with the band around
it, an instrument is easily taken for the voice.

find() goes from the separated vocals to notes in three steps:
* listen(): the pitch of the voice every 16 ms, with the network SwiftF0 (Lars Nieradzik, MIT licence), and how
  likely a new syllable starts there, with a small network of our own, trained on the vocadito recordings (CC BY 4.0).
  See assets/melody-LICENSE.txt.
* segment(): the notes that explain this best. Singers slide up to a note and fall off it, so those parts count less;
  notes in the chord and the key, and notes that start on a beat, are more likely. A line of timed lyrics that got
  fewer notes than it has syllables is searched again with a sharper ear for new syllables.
* on_beats(): the notes on the beats of the lead sheet.

A melody is a list of [tick, ticks, midi], sorted and without overlaps. There are 12 ticks in a beat, counted from the
first beat of the sheet; midi is the note that sounds, in the key of the recording. What lies between two notes is a rest.
Next to it stands how clearly a new syllable begins on every note, 0..100, for words.align().
"""
import os
import re

import numpy as np

from . import progress, words

SR = 16000
HOP = 256
STEP = HOP / SR  # seconds
TICKS = 12
LOWEST, HIGHEST = 65.0, 1100.0  # Hz
WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'melody.npz')


# ---------------------------------------------------------------- the networks
def _frames(x, size, n, a, b):
    """Frames a..b-1 of the n frames in x, each in the middle around a multiple of HOP."""
    at = np.arange(a, b)[:, None] * HOP - size // 2 + np.arange(size)
    out = x[np.clip(at, 0, len(x) - 1)]
    out[(at < 0) | (at >= len(x))] = 0
    return out


def _conv(x, w, b, dilation=1, down=None):
    """x: (channels, frequency, time). Dilation is along the frequency. down: rows added below and above."""
    out, across, high, wide = w.shape
    low, up = down or ((high - 1) * dilation // 2,) * 2
    side = (wide - 1) // 2
    pad = np.pad(x, ((0, 0), (low, up), (side, side)))
    F, T = pad.shape[1] - (high - 1) * dilation, x.shape[2]
    y = np.zeros((out, F * T), dtype=np.float32) + b[:, None]
    for i in range(high):
        for j in range(wide):
            y += w[:, :, i, j] @ pad[:, i * dilation:i * dilation + F, j:j + T].reshape(across, -1)
    return y.reshape(out, F, T)


def _conv1(x, w, b, dilation=1):
    """x: (channels, time)."""
    side = (w.shape[2] - 1) * dilation // 2
    pad = np.pad(x, ((0, 0), (side, side)))
    y = np.zeros((w.shape[0], x.shape[1]), dtype=np.float32) + b[:, None]
    for j in range(w.shape[2]):
        y += w[:, :, j] @ pad[:, j * dilation:j * dilation + x.shape[1]]
    return y


def _pitch(x, W, a, b, n):
    """Frequency in Hz and how sure the network is, for frames a..b-1."""
    X = []
    for size in (1024, 2048, 512):
        win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)).astype(np.float32)
        S = np.abs(np.fft.rfft(_frames(x, size, n, a, b) * win, axis=1)).astype(np.float32)
        X.append(np.log(S @ W['fb%d' % size] + np.float32(1e-8)).T)
    X = np.stack(X)
    y = np.maximum(0, _conv(X, W['w0'], W['b0']))
    for k, dilation in enumerate((1, 17, 27, 40, 48, 2)):
        z = np.maximum(0, _conv(y, W['w%d' % (2 * k + 1)], W['b%d' % (2 * k + 1)], dilation))
        y = np.maximum(0, y + _conv(z, W['w%d' % (2 * k + 2)], W['b%d' % (2 * k + 2)], dilation))
    y = np.maximum(0, _conv(y[:, :96], W['w13'], W['b13'], down=(1, 0)))
    logits = _conv(y, W['w14'], W['b14'])[0]
    f = np.exp(W['freqs'])
    logits[(f < LOWEST) | (f > HIGHEST)] = -np.inf
    top = logits.argmax(axis=0)
    near = top + np.arange(-1, 2)[:, None]
    three = np.pad(logits, ((1, 1), (0, 0)), constant_values=-np.inf)[near + 1, np.arange(b - a)]
    three = np.exp(three - three.max(axis=0))
    pitch = np.exp((three / three.sum(axis=0) * W['freqs'][np.clip(near, 0, len(f) - 1)]).sum(axis=0))
    z = np.vstack([_conv(y, W['w15'], W['b15']).max(axis=1), X.mean(axis=(0, 1))[None]])
    z = _conv1(np.maximum(0, _conv1(z, W['w16'], W['b16'])), W['w17'], W['b17'])[0]
    return pitch, 1 / (1 + np.exp(-z))


def _mel_filters(size, n=40, lo=80.0, hi=7600.0):
    mel = lambda f: 2595 * np.log10(1 + f / 700)
    e = 700 * (10 ** (np.linspace(mel(lo), mel(hi), n + 2) / 2595) - 1)
    f = (np.arange(size // 2 + 1) * SR / size)[:, None]
    return np.maximum(0, np.minimum((f - e[:-2]) / (e[1:-1] - e[:-2]), (e[2:] - f) / (e[2:] - e[1:-1]))).astype(np.float32)


def _syllables(x, pitch, sure, W):
    """How likely a new syllable starts at every frame, as a logit."""
    n, size = len(pitch), 1024
    win, fb = np.hanning(size).astype(np.float32), _mel_filters(size)
    M = np.concatenate([np.abs(np.fft.rfft(_frames(x, size, n, a, min(n, a + 1024)) * win, axis=1)).astype(np.float32) @ fb
                        for a in range(0, n, 1024)])
    M = np.log10(M / (np.percentile(M.mean(axis=1), 90) + 1e-9) + 1e-3) + 1.5
    m, heard, jump = 12 * np.log2(pitch / 440), sure > 0.5, np.zeros(n)
    jump[2:] = np.clip(m[2:] - m[:-2], -3, 3) * (heard[2:] & heard[:-2])
    y = np.column_stack([M, sure, jump / 2]).astype(np.float32).T
    for k, dilation in enumerate((1, 1, 2)):
        y = np.maximum(0, _conv1(y, W['sw%d' % k], W['sb%d' % k], dilation))
    return _conv1(y, W['sw3'], W['sb3'])[0]


def listen(voice):
    """voice: float32 at 16 kHz. -> (Hz, 0..1 how sure, logit of a new syllable), one of each every 16 ms."""
    x = np.asarray(voice, dtype=np.float32)
    n = max(1, len(x) // HOP)
    with np.load(WEIGHTS) as f:
        W = {k: f[k] for k in f.files}
    size, edge = 2048, 24  # in blocks, with some frames around them that the network looks at too
    starts = range(0, n, size)
    progress.step('melody', len(starts) + 1)
    parts = []
    for a in starts:
        b = min(n, a + size)
        lo, hi = max(0, a - edge), min(n, b + edge)
        p, c = _pitch(x, W, lo, hi, n)
        parts.append((p[a - lo:b - lo], c[a - lo:b - lo]))
        progress.tick()
    pitch, sure = (np.concatenate(p) for p in zip(*parts))
    loud = np.abs(np.pad(x, (0, HOP))[:n * HOP]).reshape(n, HOP).max(axis=1)
    sure = np.where(loud < 1e-3, 0.0, sure)  # the network does not know silence
    return pitch, sure, _syllables(x, pitch, sure, W)


# ---------------------------------------------------------------- the notes
_LETTER = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}


def scale(key):
    """The notes of 'F# minor' as numbers from C, with both sevenths in minor. None when the key is not known."""
    m = re.match(r'\s*([A-G])([#b♯♭]?)\s*(.*)$', key or '')
    if not m:
        return None
    root = _LETTER[m.group(1)] + {'': 0, '#': 1, '♯': 1, 'b': -1, '♭': -1}[m.group(2)]
    minor = m.group(3).lower().startswith(('min', 'moll')) or m.group(3).strip() == 'm'
    return {(root + i) % 12 for i in ((0, 2, 3, 5, 7, 8, 10, 11) if minor else (0, 2, 4, 5, 7, 9, 11))}


def _midi(pitch):
    return 69 + 12 * np.log2(np.maximum(pitch, 30) / 440)


def _drift(pitch, sure, band, inside):
    """The tuning of the singer, in semitones, at every frame: near the band's tuning, but it may drift slowly."""
    n, half, step = len(pitch), 200, 50
    m, w = _midi(pitch) - band, np.clip((sure - 0.3) / 0.5, 0, 1)
    in_key = np.array([inside is None or k in inside for k in range(12)])
    grid = np.arange(-0.45, 0.46, 0.05)
    cost = []
    for g in grid:
        near = np.round(m - g).astype(int)
        cost.append(np.minimum(np.abs(m - g - near), 0.5) + 0.25 * ~in_key[near % 12])
    total = np.concatenate([np.zeros((len(grid), 1)), np.cumsum(np.array(cost) * w, axis=1)], axis=1)
    weight = np.r_[0, np.cumsum(w)]
    at = np.arange(0, n + step, step)
    a, b = np.minimum(np.maximum(0, at - half), n), np.minimum(n, at + half)
    far = grid[:, None] ** 2
    E = ((total[:, b] - total[:, a] + 80 * far) / (weight[b] - weight[a] + 20) + far).T
    move = 0.15 * np.abs(grid[:, None] - grid[None])
    best, back = E[0], []
    for e in E[1:]:
        c = best[:, None] + move
        back.append(c.argmin(axis=0))
        best = c.min(axis=0) + e
    k = [int(best.argmin())]
    for b in back[::-1]:
        k.append(int(b[k[-1]]))
    return band + np.interp(np.arange(n), at, grid[k[::-1]])


def _peaks(x, reach=2):
    """x where nothing within `reach` frames is higher, and very low elsewhere."""
    pad = np.pad(x, reach, constant_values=-np.inf)
    top = np.lib.stride_tricks.sliding_window_view(pad, 2 * reach + 1).max(axis=1)
    return np.where(x >= top, x, -99.0)


# The settings of segment(), chosen on twelve songs of the RWC Music Database (used for testing only, nothing of it is
# in Tempo) and checked on eleven others. They are far from exact: small changes make no difference.
STEP_COST, FAR, SILENT = 1.1, 1.0, 0.63  # a frame: for each semitone beside the note, at most, and when nobody sings
SLIDE_IN, IN_COST = 0.32, 0.16  # sliding up to a note: how much a semitone counts then, and what every frame of it costs
FALL_OFF, OFF_COST = 0.4, 0.15  # the same for the end of a note
ANOTHER, FIRST, AGAIN = 6.3, 4.2, 4.6  # another note, a note after a rest, the same note once more
REST, STOP = 1.0, 0.63  # a frame of rest while somebody sings, and going to a rest
ON_BEAT = 1.5  # a note that starts on a beat or halfway between two
COLOUR, STRANGE = 0.7, 4.7  # a note that is not in the chord, and one that is not in the key either


def fitting(n, chords, inside):
    """What a note costs that does not fit the chord or the key: (frames, 12). chords: [(seconds, notes from C), ...]
    The notes of the chords just before and after count as in the key, for songs that change key."""
    if inside is None:
        inside = range(12)
    out = np.full((n, 12), STRANGE, dtype=np.float64)
    out[:, sorted(inside)] = COLOUR if chords else 0.0
    spans = [(t, end, sorted(tones)) for (t, tones), (end, _) in zip(chords, list(chords[1:]) + [(n * STEP, ())])]
    for around, cost in ((3.0, COLOUR), (0.0, 0.0)):
        for t, end, tones in spans:
            out[max(0, int((t - around) / STEP)):int((end + around) / STEP), tones] = cost
    return out


def near_beats(n, beats):
    """How close every frame is to a beat or to halfway between two, 0..1. Singers are often a little late."""
    beats = np.asarray(beats, dtype=np.float64)
    if len(beats) < 2:
        return np.zeros(n)
    half = 2 if np.median(np.diff(beats)) >= 0.4 else 1
    t = np.arange(n) * STEP
    at = np.interp(t, beats, np.arange(len(beats))) * half
    length = np.interp(t, beats[:-1], np.diff(beats)) / half
    return np.exp(-0.5 * (((at - np.round(at)) * length - 0.03) / 0.05) ** 2)


def segment(pitch, sure, new, tune, fit, beat, more=0.0):
    """The most likely notes: [(first frame, last frame + 1, midi), ...]. Every frame is part of a note or of a rest,
    and a note has three parts: sliding up to it, the note itself, and falling off. It costs something when the pitch
    is not that of the note, but less in the first and last part, and when a new note starts where no syllable seems to.
    fit, beat: from fitting() and near_beats(). more: added to `new`, to find more notes there."""
    K = np.arange(36, 89)
    n, m = len(pitch), len(K)
    same, rest = np.arange(m), 3 * m
    voiced = np.clip((sure - 0.2) / 0.6, 0, 1)[:, None]
    away = (_midi(pitch) - tune)[:, None] - K
    silent = SILENT * (1 - voiced)
    note = np.minimum(STEP_COST * np.abs(away), FAR) * voiced + silent
    inn = np.where((away > 0.7) | (away < -3.5), FAR, np.minimum(SLIDE_IN * STEP_COST * np.abs(away) + IN_COST, FAR))
    inn = inn * voiced + silent + np.where((away > 0.7) | (away < -3.5), IN_COST, 0.0)
    off = np.where(away > 0.7, FAR, np.minimum(FALL_OFF * STEP_COST * np.abs(away) + OFF_COST, FAR))
    off = off * voiced + silent + np.where(away > 0.7, OFF_COST, 0.0)
    voiced = voiced[:, 0]
    clear = np.clip(_peaks(new) + 1.0 + more, 0, 5)
    on = np.maximum(ANOTHER - 2 * clear - ON_BEAT * beat, 0.05)
    first = np.maximum(FIRST - clear - ON_BEAT * beat, 0.0)
    again = np.where(clear > 0, np.maximum(AGAIN - 2 * clear - ON_BEAT * beat, -3.0), 1e5)
    strange = fit[:, K % 12]
    A, B, C, Z = np.full(m, 1e6), np.full(m, 1e6), np.full(m, 1e6), 0.0
    back = np.zeros((n, rest + 1), dtype=np.int16)  # the state before; NEW is added when a note begins
    NEW = 1000
    for t in range(n):
        end, last = B, same + m  # the cheapest way to end every note here
        last = np.where(C < end, same + 2 * m, last)
        end = np.minimum(end, C)
        last = np.where(A + 1.0 < end, same, last)
        end = np.minimum(end, A + 1.0)
        one = int(end.argmin())
        kept, end[one] = end[one], np.inf
        two = int(end.argmin())
        other = end[two]
        end[one] = kept
        value, source = np.full(m, kept + on[t]), np.full(m, last[one])
        value[one], source[one] = other + on[t], last[two]
        after = Z + first[t]
        source = np.where(after <= value, rest, source)
        value = np.minimum(after, value)
        repeat = end + again[t] < value
        source = np.where(repeat, last, source) + NEW
        value = np.where(repeat, end + again[t], value) + strange[t]
        back[t, :m] = np.where(A <= value, same, source)
        x, b = np.where(A < B, A, B), np.where(A < B, same, same + m)
        back[t, m:2 * m] = np.where(value < x, source, b)
        back[t, 2 * m:rest] = np.where(B < C, same + m, same + 2 * m)
        stop = kept + STOP
        back[t, rest] = last[one] if stop < Z else rest
        A, B, C, Z = (np.minimum(A, value) + inn[t], np.minimum(x, value) + note[t], np.minimum(B, C) + off[t],
                      min(Z, stop) + REST * voiced[t])
        low = min(A.min(), B.min(), C.min(), Z)
        A, B, C, Z = A - low, B - low, C - low, Z - low
    out, end = [], n
    k = int(np.concatenate([A, B, C, [Z]]).argmin())
    for t in range(n - 1, -1, -1):
        b = int(back[t, k])
        if k < rest and b >= NEW:
            out.append((t, end, int(K[k % m])))
            end, b = t, b - NEW
        elif b != k and k == rest:
            end = t
        k = b
    return [(a, b, q) for a, b, q in out[::-1] if b - a >= 4 and (sure[a:b] > 0.5).sum() >= 3]


# ---------------------------------------------------------------- the words
def _with_words(find, frames, lines):
    """find(more) -> notes. lines: [(seconds, text), ...]. Listen harder in the lines with too few notes for
    the words: with one note missing, every later word of the line ends up under the wrong note."""
    more = np.zeros(frames)
    lang = words.language(' '.join(text for _, text in lines))
    times = [t for t, _ in lines] + [frames * STEP]
    todo = [(t - 0.3, min(end, t + 12) - 0.3, len(words.syllables(re.sub(r'\([^)]*\)', '', text), lang)))
            for (t, text), end in zip(lines, times[1:]) if text.strip()]
    notes = find(more)
    for _ in range(4):
        at = np.array([a * STEP for a, _, _ in notes])
        short = [(a, b) for a, b, n in todo if ((at >= a) & (at < b)).sum() < n]
        if not short:
            break
        for a, b in short:
            more[max(0, int(a / STEP)):max(0, int(b / STEP))] += 0.5
        notes = find(more)
    return notes


# ---------------------------------------------------------------- on the beats
_GRIDS = (((0, 12), 0.0), ((0, 6, 12), 0.25), ((0, 3, 6, 9, 12), 1.2), ((0, 4, 8, 12), 1.6))  # and what each costs


def _without_strays(notes):
    """Leave out short notes far away from the others: overtones, or another instrument that came through."""
    for _ in range(3):
        q = [x[2] for x in notes]
        keep = []
        for i, (a, b, m, _) in enumerate(notes):
            near = q[max(0, i - 4):i] + q[i + 1:i + 5]
            far = abs(m - np.median(near)) if near else 0
            keep.append(far <= 12 and (far < 9 or b - a >= 0.2))
        notes = [x for x, k in zip(notes, keep) if k]
    return notes


def on_beats(notes, beats):
    """notes: [(start, end, midi, how clearly it begins), ...] in seconds. -> the melody: [[tick, ticks, midi], ...],
    and how clearly every note of it begins"""
    beats = np.asarray(beats, dtype=np.float64)
    notes = _without_strays(notes)
    if len(beats) < 2 or not notes:
        return [], []
    place = lambda t: np.interp(t, beats, np.arange(len(beats)))
    length = float(np.median(np.diff(beats)))
    # many singers are a little behind the beat all the time
    grid = 2 if length < 0.4 else 4
    late = np.angle(np.mean(np.exp(2j * np.pi * grid * place([x[0] for x in notes])))) / (2 * np.pi * grid) * length
    s, e = (place([x[k] - late for x in notes]) for k in (0, 1))
    beat, at = np.floor(s + 0.125).astype(int), np.zeros(len(notes), dtype=int)
    for n in np.unique(beat):  # the grid that fits the notes of this beat best
        here = np.flatnonzero(beat == n)
        i = min(max(n, 0), len(beats) - 2)
        best = None
        for g, cost in _GRIDS:
            if len(g) > 2 and (beats[i + 1] - beats[i]) / (len(g) - 1) < 0.095:
                continue  # nobody sings that fast
            x = (s[here] - n) * TICKS
            q = np.array(g)[np.abs(x[:, None] - np.array(g)).argmin(axis=1)]
            cost += 30 * np.sum(((x - q) / TICKS) ** 2) + 2.5 * (len(here) - len(np.unique(q)))
            if best is None or cost < best[0]:
                best = cost, q
        at[here] = n * TICKS + best[1]
    single = []
    for tick, a, b, (_, _, m, clear) in zip(at, s, e, notes):
        new = (int(tick), b * TICKS, m, b - a, clear)
        if single and tick <= single[-1][0]:  # two notes in one place: keep the longer one
            if new[3] > single[-1][3]:
                single[-1] = new
        else:
            single.append(new)
    out, begins = [], []
    for k, (tick, end, m, _, clear) in enumerate(single):
        following = single[k + 1][0] if k + 1 < len(single) else 10 ** 9
        stop = min(following, max(tick + 3, int(round(end / 6) * 6)))
        beat_end = (tick // TICKS + 1) * TICKS
        if tick % 6 in (2, 4) and stop < beat_end:  # part of a triplet
            stop = min(following, tick + 4 if stop <= tick + 4 else beat_end)
        if following - stop <= 6 or (following - stop < 12 and stop - tick < 12):
            stop = following  # no tiny rests
        if tick >= 0:
            out.append([tick, stop - tick, m])
            begins.append(clear)
    return out, begins


def find(voice, beats, key='', tune=0.0, lines=(), chords=()):
    """voice: the separated vocals, float32 at SR. beats: from the lead sheet, in seconds. tune: how far the band is
    from A = 440, in semitones. lines: timed lyrics [(seconds, text), ...]. chords: [(seconds, its notes
    counted from C), ...]. -> what on_beats() returns"""
    voice = np.asarray(voice, dtype=np.float32)
    if len(voice) < SR or np.abs(voice).max() < 1e-3:
        return [], []
    pitch, sure, new = listen(voice)
    inside = scale(key)
    tuning = _drift(pitch, sure, tune, inside)
    fit, beat = fitting(len(pitch), chords, inside), near_beats(len(pitch), beats)
    notes = _with_words(lambda more: segment(pitch, sure, new, tuning, fit, beat, more), len(pitch), sorted(lines))
    clear = lambda a: int(round(100 / (1 + np.exp(-1.0 - new[max(0, a - 3):a + 4].max()))))
    out = on_beats([(a * STEP, b * STEP, m, clear(a)) for a, b, m in notes], beats)
    progress.tick()
    return out
