"""Recognise the chords in a song. numpy only, so it runs in the app without any add-on.

The network is the one from "Large-Vocabulary Chord Transcription via Chord Structure Decomposition"
(Jiang, Chen, Li & Xia, ISMIR 2019; MIT licence, see assets/chords-LICENSE.txt): a small
convolutional network and a bidirectional LSTM that read a constant-Q spectrogram and say, for every
moment, how likely each triad, bass note and extension is. A second, smaller network gives its opinion
on major and minor chords: a transformer from "A Bi-Directional Transformer for Musical Chord
Recognition" (Park et al., ISMIR 2019; MIT licence, see assets/chords2-LICENSE.txt). They make
different mistakes. The last layers of both were trained further for Tempo, on made-up songs with many
chords over another bass note such as C/G (see the licence files). Together they are turned into chords
by a search that allows changes on beats only, most easily at the start of a bar.

recognize() returns [[seconds, 'A:min7/b3' style label or 'N'], ...], one entry per chord change.
"""
import os

import numpy as np

from . import progress

SR = 22050
HOP = 512
FMIN = 440.0 * 2 ** ((24 - 69) / 12.0)  # C1
BINS, PER_OCT = 252, 36
WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'chords.npz')
WEIGHTS2 = os.path.join(os.path.dirname(WEIGHTS), 'chords2.npz')
FPS2 = 10.8  # the second network: 108 frames for every 10 seconds
SHARE2 = 0.67  # how much the second network counts
DOUBT2 = 60.0  # how much worse it may find a slash chord in a beat than the major chord on the bass note
ROOTS = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']

# The chord types looked for: name, triad, bass (semitones above the root), 7th, 9th, 11th, 13th.
# Triads: 0 major, 1 minor, 2 sus4, 3 sus2, 4 diminished, 5 augmented. Extensions: -1 = either way.
_TYPES = [
    ('maj', 0, 0, 0, 0, 0, 0), ('min', 1, 0, 0, 0, 0, 0), ('sus4', 2, 0, 0, 0, 0, 0), ('sus2', 3, 0, 0, 0, 0, 0),
    ('dim', 4, 0, 0, 0, 0, 0), ('aug', 5, 0, 0, 0, 0, 0),
    ('7', 0, 0, 2, 0, 0, 0), ('maj7', 0, 0, 1, 0, 0, 0), ('min7', 1, 0, 2, 0, 0, 0),
    ('hdim7', 4, 0, 2, 0, 0, 0), ('dim7', 4, 0, 3, 0, 0, 0), ('sus4(b7)', 2, 0, 2, 0, 0, 0),
    ('9', 0, 0, 2, 1, 0, 0), ('maj9', 0, 0, 1, 1, 0, 0), ('min9', 1, 0, 2, 1, 0, 0),
    ('maj/3', 0, 4, 0, 0, 0, 0), ('maj/5', 0, 7, 0, 0, 0, 0), ('min/b3', 1, 3, 0, 0, 0, 0),
    ('min/5', 1, 7, 0, 0, 0, 0), ('maj/2', 0, 2, 0, 0, 0, 0), ('maj/b7', 0, 10, 0, 0, 0, 0),
    ('min/2', 1, 2, 0, 0, 0, 0), ('min/b7', 1, 10, 0, 0, 0, 0),
]


# ---------------------------------------------------------------- constant-Q spectrogram
def _halve(x):
    """Resample to half the rate, by cutting the upper half of the spectrum."""
    n = len(x) // 2 * 2
    return np.fft.irfft(np.fft.rfft(x[:n])[:n // 4 + 1], n // 2).astype(np.float32) / 2


def tuning(mono):
    """How far the recording is from A = 440, in thirds of a semitone (-0.5 .. 0.5)."""
    n_fft, hop = 4096, 4096
    win = np.hanning(n_fft + 1)[:-1].astype(np.float32)
    hist = np.zeros(100)
    for i in range(0, len(mono) - n_fft, hop * 64):
        fr = np.lib.stride_tricks.sliding_window_view(mono[i:i + hop * 63 + n_fft], n_fft)[::hop]
        S = np.abs(np.fft.rfft(fr * win, axis=1))
        a, b, c = S[:, :-2], S[:, 1:-1], S[:, 2:]
        pk = (b > a) & (b >= c) & (b > 0.1 * S.max(axis=1, keepdims=True)) & (b > 1e-3)
        r, k = np.nonzero(pk)
        den = a[r, k] - 2 * b[r, k] + c[r, k]
        f = (k + 1 + 0.5 * (a[r, k] - c[r, k]) / np.where(den == 0, 1, den)) * SR / n_fft
        ok = (f > 150) & (f < 4000)
        if ok.any():
            d = PER_OCT * np.log2(f[ok] / 440.0)
            hist += np.histogram((d + 0.5) % 1.0, bins=100, range=(0, 1), weights=b[r, k][ok])[0]
    if hist.max() <= 0:
        return 0.0
    k = np.ones(5)
    hist = np.convolve(np.r_[hist[-2:], hist, hist[:2]], k, mode='valid')
    return float((np.argmax(hist) + 0.5) / 100 - 0.5)


def cqt(mono, tune=0.0, n_bins=BINS, per_oct=PER_OCT, hop=HOP, hybrid=True):
    """Magnitudes from C1 up, shape (frames, n_bins): as librosa's hybrid_cqt, or its cqt."""
    frames = 1 + len(mono) // hop
    freqs = FMIN * 2.0 ** ((np.arange(n_bins) + tune) / per_oct)
    r = 2.0 ** (2.0 / per_oct)
    q = (r + 1) / (r - 1)
    out = np.zeros((frames, n_bins), dtype=np.float32)
    lengths = q * SR / freqs
    single = hybrid & (2.0 ** np.ceil(np.log2(lengths)) < 2 * hop)  # shorter than two hops: magnitudes are enough
    y, rate = np.asarray(mono, dtype=np.float32), float(SR)
    for octave in range(n_bins // per_oct, 0, -1):
        bins = np.arange((octave - 1) * per_oct, octave * per_oct)
        while not single[bins].any() and freqs[bins[-1]] <= rate / 5 and hop % 2 == 0:
            y, rate, hop = _halve(y), rate / 2, hop // 2
        for part, magnitudes in ((bins[single[bins]], True), (bins[~single[bins]], False)):
            if not len(part):
                continue
            ln = q * rate / freqs[part]
            n_fft = int(2 ** np.ceil(np.log2(ln.max())))
            if magnitudes:
                n_fft = max(n_fft, 2 * hop)
            basis = np.zeros((len(part), n_fft), dtype=np.complex128)
            for i, (l, f) in enumerate(zip(ln, freqs[part])):
                t = np.arange(np.floor(-l / 2), np.floor(l / 2))
                w = np.exp(2j * np.pi * f / rate * t) * (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(len(t)) / len(t)))
                a = (n_fft - len(t)) // 2
                basis[i, a:a + len(t)] = w / np.abs(w).sum()
            B = np.fft.fft(basis, axis=1)[:, :n_fft // 2 + 1] / n_fft
            if magnitudes:
                B = np.abs(B) * ln[:, None] / np.sqrt(n_fft)
                win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n_fft) / n_fft)).astype(np.float32)
            else:
                B = B * np.sqrt(ln * SR / rate)[:, None]
            B = B.astype(np.float32 if magnitudes else np.complex64).T
            pad = np.pad(y, (n_fft // 2, n_fft + hop))
            view = np.lib.stride_tricks.sliding_window_view(pad, n_fft)[::hop][:frames]
            for i in range(0, len(view), 512):
                D = np.fft.rfft(view[i:i + 512] * win if magnitudes else view[i:i + 512], axis=1)
                D = np.abs(D).astype(np.float32) if magnitudes else D.astype(np.complex64)
                out[i:i + len(D), part] = np.abs(D @ B)
    return out


# ---------------------------------------------------------------- the network
def _selu(x):
    return np.where(x > 0, 1.0507009873554805 * x,
                    1.7580993408473766 * np.expm1(np.minimum(x, 0))).astype(np.float32)


def _conv(x, w, b, pad_f=True):
    """3x3 convolution, instance normalisation over the whole song, SELU. x: (frames, bins, channels)."""
    T, F, C = x.shape
    out_f = F if pad_f else F - 2
    W = w.transpose(2, 3, 1, 0).reshape(9 * C, -1)
    out = np.empty((T, out_f, w.shape[0]), dtype=np.float32)
    p = np.pad(x, ((1, 1), (1, 1) if pad_f else (0, 0), (0, 0)))
    step = 128
    buf = np.empty((step, out_f, 9, C), dtype=np.float32)
    for i in range(0, T, step):
        n = min(step, T - i)
        for dt in range(3):
            for df in range(3):
                buf[:n, :, 3 * dt + df] = p[i + dt:i + dt + n, df:df + out_f]
        out[i:i + n] = (buf[:n].reshape(n * out_f, 9 * C) @ W).reshape(n, out_f, -1)
    out += b
    mean = out.mean(axis=(0, 1), dtype=np.float64).astype(np.float32)
    out -= mean
    out /= np.sqrt(np.square(out).mean(axis=(0, 1), dtype=np.float64) + 1e-5).astype(np.float32)
    for i in range(0, T, step):
        out[i:i + step] = _selu(out[i:i + step])
    return out


def _pool(x, n):
    T, F, C = x.shape
    return x[:, :F // n * n].reshape(T, F // n, n, C).max(axis=2)


def _lstm(x, w_ih, w_hh, b):
    """x: (frames, inputs) -> (frames, hidden)."""
    z = x @ w_ih.T + b
    H = w_hh.shape[1]
    h, c = np.zeros(H, np.float32), np.zeros(H, np.float32)
    out = np.empty((len(x), H), dtype=np.float32)
    W = w_hh.T.copy()
    for t in range(len(x)):
        g = z[t] + h @ W
        s = 1.0 / (1.0 + np.exp(-g))
        c = s[H:2 * H] * c + s[:H] * np.tanh(g[2 * H:3 * H])
        h = s[3 * H:] * np.tanh(c)
        out[t] = h
    return out


def _softmax(x):
    e = np.exp(x - x.max(axis=1, keepdims=True))
    return e / e.sum(axis=1, keepdims=True)


_HEADS = np.cumsum([73, 13, 4, 4, 3, 3])  # triads (none + 6 x 12), bass (none + 12), 7th, 9th, 11th, 13th


def _network(X, w):
    c = lambda x, n, **k: _conv(x, w['conv%s.weight' % n], w['conv%s.bias' % n], **k)
    x = _pool(c(c(c(X[:, :, None], '1a'), '1b'), '1c'), 3)
    progress.tick()
    x = _pool(c(c(c(x, '2a'), '2b'), '2c'), 3)
    x = _pool(c(c(x, '3a'), '3b'), 4)
    progress.tick()
    x = c(c(x, '4a', pad_f=False), '4b', pad_f=False)
    x = x.transpose(0, 2, 1).reshape(len(x), -1)
    f = _lstm(x, w['lstm1.weight_ih_l0'], w['lstm1.weight_hh_l0'], w['lstm1.bias_ih_l0'] + w['lstm1.bias_hh_l0'])
    r = _lstm(x[::-1], w['lstm1.weight_ih_l0_reverse'], w['lstm1.weight_hh_l0_reverse'],
              w['lstm1.bias_ih_l0_reverse'] + w['lstm1.bias_hh_l0_reverse'])[::-1]
    y = np.hstack([f, r]) @ w['final_fc1.weight'].T + w['final_fc1.bias']
    progress.tick()
    return np.hstack([_softmax(p) for p in np.split(y, _HEADS[:-1], axis=1)])


def probabilities(mono, models=5, heard=None):
    """mono: float32 at 22050 Hz -> (frames, 100): how likely each triad, bass note and extension is.
    heard: called with the answer so far after every model but the last."""
    progress.step('chords', 1 + 3 * models)
    X = cqt(mono, tuning(mono))
    progress.tick()
    total = 0
    with np.load(WEIGHTS) as f:
        for i in range(models):
            pre = '%d.' % i
            w = {k[len(pre):]: f[k].astype(np.float32) for k in f.files if k.startswith(pre)}
            total = total + _network(X, w)
            if heard and i + 1 < models:
                heard(total / (i + 1))
    return total / models


# ---------------------------------------------------------------- the second network
def _norm(x, gamma, beta):
    x = x - x.mean(axis=-1, keepdims=True)
    return gamma * x / (x.std(axis=-1, keepdims=True, ddof=1) + 1e-6) + beta


def _transformer(X, w):
    """X: (pieces, 108, 144) -> (pieces, 108, 25). Eight layers; each looks back in one half, ahead in the other."""
    n, T, _ = X.shape
    heads = lambda x: x.reshape(n, T, 4, 32).transpose(0, 2, 1, 3)
    soft = lambda x: _softmax(x.reshape(-1, x.shape[-1])).reshape(x.shape)
    t = np.arange(T)[:, None] * 10000.0 ** (-np.arange(64) / 63.0)
    x = X @ w['embedding_proj.weight'].T + np.hstack([np.sin(t), np.cos(t)]).astype(np.float32)
    ahead = np.triu(np.full((T, T), -np.inf, dtype=np.float32), 1)
    for layer in range(8):
        both = []
        for half, mask in (('f', ahead), ('b', ahead.T)):
            g = lambda name: w['%d.%s.%s' % (layer, half, name)]
            y = _norm(x, g('layer_norm_mha.gamma'), g('layer_norm_mha.beta'))
            q, k, v = (heads(y @ g(name).T) for name in ('query', 'key', 'value'))
            a = soft(q @ k.transpose(0, 1, 3, 2) / np.float32(32 ** 0.5) + mask) @ v
            z = x + a.transpose(0, 2, 1, 3).reshape(n, T, 128) @ g('output').T
            y = _norm(z, g('layer_norm_ffn.gamma'), g('layer_norm_ffn.beta'))
            for c in ('conv0.', 'conv1.'):
                p, W = np.pad(y, ((0, 0), (1, 1), (0, 0))), g(c + 'weight')
                y = np.maximum(0, sum(p[:, d:d + T] @ W[:, :, d].T for d in range(3)) + g(c + 'bias'))
            both.append(z + y)
        x = np.concatenate(both, axis=2) @ w['%d.linear.weight' % layer].T + w['%d.linear.bias' % layer]
    x = _norm(x, w['layer_norm.gamma'], w['layer_norm.beta'])
    return soft(x @ w['out.weight'].T + w['out.bias'])


def probabilities2(mono):
    """mono: float32 at 22050 Hz -> (frames, 25), 10.8 a second: C, Cm, C#, C#m ... Bm, no chord."""
    mono = np.asarray(mono, dtype=np.float32)
    if len(mono) < 8192:
        mono = np.pad(mono, (0, 8192 - len(mono)))
    piece = 10 * SR
    progress.step('chords2', 3)
    X = np.vstack([cqt(mono[i:i + piece], 0.0, 144, 24, 2048, hybrid=False)
                   for i in range(0, len(mono), piece) if i == 0 or len(mono) - i > 4096])
    with np.load(WEIGHTS2) as f:
        w = {k: f[k].astype(np.float32) for k in f.files}
    X = (np.log(X + 1e-6) - w['mean']) / w['std']
    n, out = len(X), 0
    progress.tick()
    for shift in (0, 54):  # twice, so that no moment is at the edge of its piece both times
        p = np.pad(X, ((shift, 108 - (n + shift) % 108), (0, 0)))
        out = out + _transformer(p.reshape(-1, 108, 144), w).reshape(len(p), 25)[shift:shift + n]
        progress.tick()
    return out / 2


# ---------------------------------------------------------------- from probabilities to chords
def _vocabulary():
    names, cols = ['N'], [[0, 73, -1, -1, -1, -1]]
    base = np.r_[0, _HEADS]
    for name, triad, bass, *ext in _TYPES:
        for root in range(12):
            names.append('%s:%s' % (ROOTS[root], name))
            cols.append([1 + 12 * triad + root, 74 + (root + bass) % 12] +
                        [base[2 + i] + e if e >= 0 else -1 for i, e in enumerate(ext)])
    return names, np.array(cols)


def beat_scores(P, beats, P2=None):
    """Log-likelihood of every chord in every beat. beats: ascending times; the last one is the end.
    P, P2: the answers of the two networks; without P2 the first decides alone."""
    names, cols = _vocabulary()
    L = np.log(np.maximum(P, 1e-7))
    fr = np.clip(np.round(np.asarray(beats) * SR / HOP).astype(int), 0, len(P))
    cum = np.vstack([np.zeros(L.shape[1]), np.cumsum(L, axis=0, dtype=np.float64)])
    B = cum[fr[1:]] - cum[fr[:-1]]
    B = np.hstack([B, np.zeros((len(B), 1))])  # column -1: "either way"
    scores = B[:, cols].sum(axis=2)
    if P2 is not None:
        # it only knows major, minor and none: other chords count as the one with the same third. It often
        # calls C/G or F/G a plain G: then it does not hear the difference and the first network decides.
        cols2 = [24] + [2 * root + (triad in (1, 4)) for _, triad, *_ in _TYPES for root in range(12)]
        on_bass = [24] + [2 * ((root + bass) % 12) if bass else 2 * root + (triad in (1, 4))
                          for _, triad, bass, *_ in _TYPES for root in range(12)]
        L = np.log(np.maximum(P2, 1e-5))
        cum = np.vstack([np.zeros(L.shape[1]), np.cumsum(L, axis=0, dtype=np.float64)])
        at = np.clip(np.asarray(beats) * FPS2, 0, len(P2))
        i = at.astype(int)
        part = (at - i)[:, None]
        cum = cum[i] * (1 - part) + cum[np.minimum(i + 1, len(P2))] * part
        scores2 = (cum[1:] - cum[:-1]) * (SR / HOP / FPS2)  # as many frames as the first
        scores2 = np.maximum(scores2[:, cols2], scores2[:, on_bass] - DOUBT2 * (np.array(cols2) != on_bass))
        scores = (1 - SHARE2) * scores + SHARE2 * scores2
    return names, scores


def certainty(P, P2, beats, labels):
    """How sure the two networks are of the chord in every beat, 0..1: how likely they find its root and its
    kind (major, minor, sus...). The bass note and the 7th don't count. labels: a chord for every beat."""
    out = []
    kinds = {name: (triad,) if triad not in (2, 3) else (2, 3) for name, triad, *_ in _TYPES}
    for a, b, label in zip(beats[:-1], beats[1:], labels):
        i, j = int(a * SR / HOP), int(a * FPS2)
        p, p2 = P[i:max(i + 1, int(b * SR / HOP))], P2[j:max(j + 1, int(b * FPS2))]
        if not len(p) or not len(p2):  # after the last answer
            out.append(out[-1] if out else 1.0)
            continue
        if label == 'N':
            one, two = p[:, 0], p2[:, 24]
        else:
            root, _, name = label.partition(':')
            root = ROOTS.index(root)
            one = sum(p[:, 1 + 12 * triad + root] for triad in kinds[name])
            two = p2[:, 2 * root + (kinds[name][0] in (1, 4))]
        out.append(float(one.mean() + two.mean()) / 2)
    return out


def quick(P2, beats, penalties):
    """A first idea of the chord in every beat from the second network alone: major, minor or none."""
    names = ['%s:%s' % (r, q) for r in ROOTS for q in ('maj', 'min')] + ['N']
    cum = np.vstack([np.zeros(25), np.cumsum(np.log(np.maximum(P2, 1e-5)), axis=0, dtype=np.float64)])
    at = np.clip(np.round(np.asarray(beats) * FPS2).astype(int), 0, len(P2))
    return [names[c] for c in decode((cum[at[1:]] - cum[at[:-1]]) * (SR / HOP / FPS2), penalties)]


def decode(scores, penalties):
    """Most likely chord per beat; penalties[i] is the cost of changing chord at beat i."""
    n, k = scores.shape
    best = scores[0].copy()
    back = np.zeros((n, k), dtype=np.int32)
    stay = np.arange(k)
    for i in range(1, n):
        j = int(np.argmax(best))
        change = best[j] - penalties[i]
        back[i] = np.where(best >= change, stay, j)
        best = np.maximum(best, change) + scores[i]
    path = [int(np.argmax(best))]
    for i in range(n - 1, 0, -1):
        path.append(int(back[i][path[-1]]))
    return path[::-1]
