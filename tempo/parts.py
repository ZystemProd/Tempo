"""Find the parts of a song (intro, verse, chorus, ...) from its sound. numpy only.

Four small networks read the whole song bar by bar: the spectrum at eight places in the bar and how alike the
bars are. For every bar they say how likely a new part starts there and what kind of part it is in. They also
learned to hear what the lyrics are like (is someone singing, do these words come back), which naming.py uses.
divide() then picks the best division of the song, knowing how long parts usually are and which kind
follows which.

The networks were trained for Tempo on the Harmonix Set (Nieto et al., ISMIR 2019; section labels under the
MIT licence) with the spectrograms published by Foscarin, Schlüter & Widmer (CC BY 4.0). See
assets/parts-LICENSE.txt.
"""
import os

import numpy as np

from . import beats as beats_mod

NAMES = ('Intro', 'Verse', 'Pre-chorus', 'Chorus', 'Bridge', 'Instrumental', 'Outro')
WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'parts.npz')
REACH = 64    # bars: places further apart than this count as equally far
LONGEST = 40  # bars in one part


def bar_features(S, times):
    """S: beats.spectrogram(). times: bar starts and the end, in seconds -> (bars, 8 places in the bar,
    64 bands of loudness and 32 bands of attacks)."""
    n = len(S)
    rise = np.maximum(0, np.diff(S, axis=0, prepend=S[:1]))
    X = np.c_[S.reshape(n, 64, 2).mean(axis=2), rise.reshape(n, 32, 4).mean(axis=2) * 4]
    cum = np.vstack([np.zeros(96), np.cumsum(X, axis=0, dtype=np.float64)])
    at = np.concatenate([np.linspace(a, b, 8, endpoint=False) for a, b in zip(times[:-1], times[1:])] + [times[-1:]])
    i = np.clip(np.round(at * beats_mod.FPS).astype(int), 0, n)
    last = np.maximum(i[1:], np.minimum(i[:-1] + 1, n))
    return ((cum[last] - cum[i[:-1]]) / np.maximum(1, i[1:] - i[:-1])[:, None]).reshape(-1, 8, 96)


def _unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-12)


def _changes(S):
    """S: (2, n, n) how alike the bars are -> (n, 22): how much changes at every bar, compared over 2, 4
    and 8 bars, and how alike each bar is to the one 1, 2, 4, 8 and 16 bars earlier."""
    n = S.shape[1]
    bar = np.arange(n)
    pad = np.pad(S, ((0, 0), (8, 8), (8, 8)))
    out = []
    for k in (2, 4, 8):
        old, new = bar[:, None] + 8 + np.arange(-k, 0), bar[:, None] + 8 + np.arange(k)
        mean = lambda a, b: pad[:, a[:, :, None], b[:, None, :]].mean(axis=(-1, -2))
        out.append((mean(old, old) + mean(new, new)) / 2 - mean(old, new))
    lag = np.zeros((2, n, 2 * n))
    lag[:, bar[:, None], bar[None] - bar[:, None] + n] = S
    cum = np.pad(np.cumsum(lag, axis=1), ((0, 0), (1, 0), (0, 0)))
    for k in (2, 4, 8):
        a, b = np.maximum(bar - k, 0), np.minimum(bar + k, n)
        out.append(np.linalg.norm(cum[:, b] - 2 * cum[:, bar] + cum[:, a], axis=-1) / k)
    before = [S[:, bar, np.maximum(bar - k, 0)] for k in (1, 2, 4, 8, 16)]
    return np.concatenate([np.stack(x, axis=-1).transpose(1, 0, 2).reshape(n, -1) for x in (out, before)], axis=1)


def _layer_norm(x, w, name):
    y = x - x.mean(axis=-1, keepdims=True)
    return y / np.sqrt((y ** 2).mean(axis=-1, keepdims=True) + 1e-5) * w[name + '.weight'] + w[name + '.bias']


def _linear(x, w, name):
    return x @ w[name + '.weight'].T + w[name + '.bias']


def _place(n):
    """Where every bar is in the song."""
    bar = np.arange(n)
    return np.stack([bar / n, np.minimum(bar / 16, 1), np.minimum((n - bar) / 16, 1), np.full(n, n / 128)], axis=1)


def band_shape(x):
    """The loudness of every band next to its neighbours: shows the notes more than the tone colour."""
    loud = x[:, :, :64]
    size = np.convolve(np.pad(np.ones(64), 4), np.ones(9), mode='valid')
    around = np.lib.stride_tricks.sliding_window_view(np.pad(loud, ((0, 0), (0, 0), (4, 4))), 9, axis=2)
    return loud - around.sum(axis=-1) / size


def _blocks(y, S, w):
    """Attention between the bars, also steered by how alike they are. S: (kinds of likeness, n, n)."""
    n = len(y)
    far = np.clip(np.arange(n)[None] - np.arange(n)[:, None], -REACH, REACH) + REACH
    k = 0
    while 'bl.%d.rel' % k in w:
        b = 'bl.%d.' % k
        heads = len(w[b + 'rel'])
        q, key, val = _linear(_layer_norm(y, w, b + 'n1'), w, b + 'q').reshape(n, 3, heads, -1).transpose(1, 2, 0, 3)
        A = q @ key.swapaxes(1, 2) / np.sqrt(q.shape[-1]) + w[b + 'rel'][:, far] + np.tensordot(w[b + 'sim'], S * 4, 1)
        A = np.exp(A - A.max(axis=-1, keepdims=True))
        A /= A.sum(axis=-1, keepdims=True)
        y = y + _linear((A @ val).transpose(1, 0, 2).reshape(n, -1), w, b + 'o')
        y = y + _linear(beats_mod._gelu(_linear(_layer_norm(y, w, b + 'n2'), w, b + 'f1')), w, b + 'f2')
        k += 1
    return y


def _network(x, w):
    """x: bar_features() -> (bars, 1 + kinds): log odds of a new part, then a score for every kind;
    (bars, 5): log odds of singing, a new line, words that come back, the title, new words;
    (bars, 12): alike in bars that seem to have the same words."""
    n = len(x)
    z = x - x.mean(axis=(0, 1))
    z = (z / (np.sqrt((z ** 2).mean(axis=(0, 1))) + 0.1)).reshape(n, -1)
    loud = x[:, :, :64]
    level = np.concatenate([loud - loud.mean(axis=2, keepdims=True), x[:, :, 64:]], axis=2).reshape(n, -1)
    u, v = _unit(z), _unit(band_shape(x).reshape(n, -1))
    S = np.stack([u @ u.T, v @ v.T])
    y = _linear(np.c_[z, level], w, 'inp') + _linear(np.c_[_changes(S), _place(n)], w, 'edge')
    y = _layer_norm(_blocks(y, S, w), w, 'n')
    return _linear(y, w, 'out'), _linear(y, w, 'aux'), _unit(_linear(y, w, 'emb'))


def _log_softmax(x):
    x = x - x.max(axis=1, keepdims=True)
    return x - np.log(np.exp(x).sum(axis=1, keepdims=True))


def divide(out, lengths, follows, border=1.0, kind=0.25, length=0.6, order=0.5, shift=0.0):
    """The best division of the song. out: _network(). lengths: (kinds, 1 + LONGEST), log chance of a part of
    that many bars. follows: (kinds + 1, kinds + 1), log chance that a kind comes after another; the last row
    is the start of the song and the last column the end. -> (first bar of every part, its kind)."""
    n, K = len(out), len(lengths)
    cum = np.vstack([np.zeros(K), np.cumsum(_log_softmax(out[:, 1:]), axis=0)]) * kind
    best = np.full((n + 1, K + 1), -np.inf)
    best[0, K] = 0.0
    back = {}
    for j in range(1, n + 1):
        i = np.arange(max(0, j - LONGEST), j)
        s = cum[j] - cum[i] + length * lengths[:, j - i].T + np.where(i > 0, border * (out[i, 0] + shift), 0.0)[:, None]
        before = best[i][:, :, None] + order * follows[None, :, :K]
        came = before.argmax(axis=1)
        s = s + before.max(axis=1)
        q = s.argmax(axis=0)
        best[j, :K] = s[q, np.arange(K)]
        back[j] = i[q], came[q, np.arange(K)]
    k = int((best[n, :K] + order * follows[:K, K]).argmax())
    starts, kinds = [], []
    j = n
    while j > 0:
        starts.append(int(back[j][0][k]))
        kinds.append(k)
        j, k = starts[-1], int(back[j][1][k])
    return starts[::-1], kinds[::-1]


def find(mono, times):
    """mono: float32 at 22050 Hz. times: bar starts and the end, in seconds.
    -> (first bar of every part, number of its kind in NAMES, how likely a part starts at every bar,
    bar_features(), what the networks say about every bar: see _network(), their (bars, 12) side by side)."""
    x = bar_features(beats_mod.spectrogram(mono), np.asarray(times, dtype=float))
    with np.load(WEIGHTS) as f:
        w = {k: f[k].astype(np.float64) for k in f.files}
    nets = sorted({k.split('/')[0] for k in w if '/' in k})
    said = [_network(x, {k[len(m) + 1:]: v for k, v in w.items() if k.startswith(m + '/')}) for m in nets]
    out, words = (np.mean([s[i] for s in said], axis=0) for i in (0, 1))
    starts, kinds = divide(out, w['lengths'], w['follows'], *w['weights'])
    return starts, kinds, 1 / (1 + np.exp(-out[:, 0])), x, (out, words, np.concatenate([s[2] for s in said], axis=1))
