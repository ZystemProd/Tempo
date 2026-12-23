"""Write out the sung melody. numpy only, and only for songs that are split into instruments: with the band around
it, an instrument is easily taken for the voice.

find() goes from the separated vocals to notes in three steps:
* listen(): the pitch of the voice every 16 ms, with the network SwiftF0 (Lars Nieradzik, MIT licence), and how
  likely a new syllable starts there, with a small network of our own, trained on the vocadito recordings (CC BY 4.0).
  See assets/melody-LICENSE.txt.
* segment(): the notes that explain this best. A line of timed lyrics that got fewer notes than it has syllables
  is searched again with a sharper ear for new syllables.
* on_beats(): the notes on the beats of the lead sheet.

A melody is a list of [tick, ticks, midi], sorted and without overlaps. There are 12 ticks in a beat, counted from the
first beat of the sheet; midi is the note that sounds, in the key of the recording. What lies between two notes is a rest.
"""
import os
import re
import unicodedata

import numpy as np

from . import progress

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


def segment(pitch, sure, new, tune, inside=None, more=0.0):
    """The most likely notes: [(first frame, last frame + 1, midi), ...]. Every frame is part of a note or of a rest.
    It costs something when the pitch is not that of the note, and when a new note starts where no syllable seems to.
    more: added to `new`, to find more notes there."""
    K = np.arange(36, 89)
    n, rest = len(pitch), len(K)
    same = np.arange(rest)
    voiced = np.clip((sure - 0.2) / 0.6, 0, 1)
    note = np.minimum(np.abs((_midi(pitch) - tune)[:, None] - K), 1.0) * voiced[:, None] + 0.6 * (1 - voiced)[:, None]
    strange = np.array([0.0 if inside is None or k % 12 in inside else 1.0 for k in K])
    L = 2.0 * np.clip(_peaks(new) + 1.0 + more, 0, 5)
    cost = np.r_[np.full(rest, 1e3), 0.0]
    back = np.zeros((n, rest + 1), dtype=np.int16)
    begins = np.zeros((n, rest), dtype=bool)
    for t in range(n):
        last = int(cost[:rest].argmin())
        value = cost[last] + max(5.0 - L[t], 0.05)  # another note
        after = cost[rest] + max(3.0 - 0.5 * L[t], 0.0)
        source = last
        if after < value:
            value, source = after, rest
        again = cost[:rest] + (max(4.0 - L[t], -3.0) if L[t] > 0 else 1e3)  # the same note once more
        repeat = again < value
        value = np.where(repeat, again, value) + strange
        stay = cost[:rest] <= value
        begins[t] = ~stay
        back[t, :rest] = np.where(stay, same, np.where(repeat, same, source))
        stop = cost[last] + 1.0
        back[t, rest] = last if stop < cost[rest] else rest
        cost = np.r_[np.where(stay, cost[:rest], value) + note[t], min(stop, cost[rest]) + voiced[t]]
        cost -= cost.min()
    out, k, end = [], int(cost.argmin()), n
    for t in range(n - 1, -1, -1):
        b = int(back[t, k])
        if k < rest and begins[t, k]:
            out.append((t, end, int(K[k])))
            end = t
        elif b != k:
            end = t
        k = b
    return [(a, b, q) for a, b, q in out[::-1] if b - a >= 4 and (sure[a:b] > 0.5).sum() >= 3]


# ---------------------------------------------------------------- the words
def language(text):
    """'en' or 'fr', which have silent letters, or ''."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    share = lambda common: sum(w in common for w in words) / max(1, len(words))
    en, fr = share({'the', 'you', 'and', 'i', 'to', 'my', 'it', 'of'}), share({'je', 'et', 'les', 'le', 'la', 'des', 'est', 'tu', 'un'})
    return '' if max(en, fr) < 0.08 else 'en' if en >= fr else 'fr'


def syllables(text, lang=''):
    """About how many syllables this text has."""
    n = 0
    for w in re.split(r'[\s\-–—,.!?;:"()“”]+', unicodedata.normalize('NFC', text.lower())):
        w = re.sub(r"[^\w']", '', w).replace("'", '')
        if not w:
            continue
        signs = len(re.findall('[\u3040-\u30ff\u4e00-\u9fff]', w))
        k = signs or len(re.findall('[aeiouyåäöáàâéèêëíîïóôúùûüœæø]+', w))
        if lang == 'en':
            if k > 1 and not re.search('[^aeiouyl]les?$', w) and re.search('([^aeiouy]e|[^aeiouytd]ed|[^aeiouyscxzg]es)$', w):
                k -= 1
            if not re.search('tion|sion|cious|qu|gu|ious', w):
                k += len(re.findall('(?:ia|io|eo|ua|ying|eing|uing)(?!n?s?$)', w))
        elif lang == 'fr' and k > 1 and re.search('[^aeiouy](e|es|ent)$', w):
            k -= 1
        n += max(1, k)
    return n


def _with_words(find, frames, lines):
    """find(more) -> notes. lines: [(seconds, text), ...]. Listen harder in the lines with too few notes."""
    more = np.zeros(frames)
    lang = language(' '.join(text for _, text in lines))
    times = [t for t, _ in lines] + [frames * STEP]
    todo = [(t - 0.3, min(end, t + 12) - 0.3, syllables(re.sub(r'\([^)]*\)', '', text), lang))
            for (t, text), end in zip(lines, times[1:]) if text.strip()]
    notes = find(more)
    for _ in range(5):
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
        q = [m for _, _, m in notes]
        keep = []
        for i, (a, b, m) in enumerate(notes):
            near = q[max(0, i - 4):i] + q[i + 1:i + 5]
            far = abs(m - np.median(near)) if near else 0
            keep.append(far <= 12 and (far < 9 or b - a >= 0.2))
        notes = [x for x, k in zip(notes, keep) if k]
    return notes


def on_beats(notes, beats):
    """notes: [(start, end, midi), ...] in seconds. -> the melody: [[tick, ticks, midi], ...]"""
    beats = np.asarray(beats, dtype=np.float64)
    notes = _without_strays(notes)
    if len(beats) < 2 or not notes:
        return []
    place = lambda t: np.interp(t, beats, np.arange(len(beats)))
    length = float(np.median(np.diff(beats)))
    # many singers are a little behind the beat all the time
    grid = 2 if length < 0.4 else 4
    late = np.angle(np.mean(np.exp(2j * np.pi * grid * place([a for a, _, _ in notes])))) / (2 * np.pi * grid) * length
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
    for tick, a, b, (_, _, m) in zip(at, s, e, notes):
        new = (int(tick), b * TICKS, m, b - a)
        if single and tick <= single[-1][0]:  # two notes in one place: keep the longer one
            if new[3] > single[-1][3]:
                single[-1] = new
        else:
            single.append(new)
    out = []
    for k, (tick, end, m, _) in enumerate(single):
        following = single[k + 1][0] if k + 1 < len(single) else 10 ** 9
        stop = min(following, max(tick + 3, int(round(end / 6) * 6)))
        if following - stop <= 6 or (following - stop < 12 and stop - tick < 12):
            stop = following  # no tiny rests
        if tick >= 0:
            out.append([tick, stop - tick, m])
    return out


def find(voice, beats, key='', tune=0.0, lines=()):
    """voice: the separated vocals, float32 at SR. beats: from the lead sheet, in seconds. tune: how far the band is
    from A = 440, in semitones. lines: timed lyrics [(seconds, text), ...]. -> the melody"""
    voice = np.asarray(voice, dtype=np.float32)
    if len(voice) < SR or np.abs(voice).max() < 1e-3:
        return []
    pitch, sure, new = listen(voice)
    inside = scale(key)
    tuning = _drift(pitch, sure, tune, inside)
    notes = _with_words(lambda more: segment(pitch, sure, new, tuning, inside, more), len(pitch), sorted(lines))
    out = on_beats([(a * STEP, b * STEP, m) for a, b, m in notes], beats)
    progress.tick()
    return out
