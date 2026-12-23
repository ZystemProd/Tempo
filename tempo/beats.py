"""Find the beats and bar lines of a real recording. numpy only, so it runs without any add-on.

The network is the small version of "Beat This! Accurate beat tracking without DBN postprocessing"
(Foscarin, Schlüter & Widmer, ISMIR 2024; MIT licence, see assets/beats-LICENSE.txt). For every 1/50 s
it says how likely a beat and the first beat of a bar are. follow() turns that into one steady line of
beats: the tempo may drift, and a bar may be shorter than the others when the music clearly says so.
"""
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import progress

SR = 22050
HOP = 441
FPS = 50
N_FFT = 1024
WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'beats.npz')


# ---------------------------------------------------------------- the network
def _mel_filters(n=128, lo=30.0, hi=11000.0):
    """Triangular filters on the Slaney mel scale, shape (bins, n)."""
    k = 27.0 / np.log(6.4)
    mel = lambda f: 3 * f / 200.0 if f < 1000 else 15 + k * np.log(f / 1000.0)
    m = np.linspace(mel(lo), mel(hi), n + 2)
    f = np.where(m < 15, 200.0 * m / 3, 1000.0 * np.exp((m - 15) / k))
    x = np.linspace(0, SR / 2, N_FFT // 2 + 1)[:, None]
    return np.maximum(0, np.minimum((x - f[:-2]) / (f[1:-1] - f[:-2]),
                                    (f[2:] - x) / (f[2:] - f[1:-1]))).astype(np.float32)


def spectrogram(mono):
    pad = np.pad(np.asarray(mono, dtype=np.float32), N_FFT // 2, mode='reflect')
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)
    view = np.lib.stride_tricks.sliding_window_view(pad, N_FFT)[::HOP]
    fb = _mel_filters()
    out = np.empty((len(view), fb.shape[1]), dtype=np.float32)
    for i in range(0, len(view), 512):
        out[i:i + 512] = np.abs(np.fft.rfft(view[i:i + 512] * win, axis=1)).astype(np.float32) @ fb
    return np.log1p(out * (1000.0 / np.sqrt(N_FFT)))


def _gelu(x):
    a = np.abs(x) * np.float32(0.70710678)
    t = 1 / (1 + np.float32(0.3275911) * a)
    tail = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))))
    half = 0.5 * tail * np.exp(-a * a)
    return x * np.where(x > 0, 1 - half, half)


def _norm(x, gamma):
    n = np.sqrt(np.einsum('...i,...i->...', x, x))[..., None]
    return x / np.maximum(n, 1e-12) * (np.sqrt(np.float32(x.shape[-1])) * gamma)


def _turn(n, dim=32):
    a = np.arange(n)[:, None] / 10000.0 ** (np.arange(0, dim, 2) / dim)
    return np.cos(a).astype(np.float32), np.sin(a).astype(np.float32)


def _rotate(x, cos, sin):
    a, b = x[..., ::2], x[..., 1::2]
    out = np.empty_like(x)
    out[..., ::2] = a * cos - b * sin
    out[..., 1::2] = b * cos + a * sin
    return out


def _block(x, w, name):
    """Attention and feed-forward along the middle axis. x: (batch, length, channels)."""
    g = lambda k: w[name + '.' + k]
    B, N, C = x.shape
    H = C // 32
    cos, sin = _turn(N)
    out = np.empty_like(x)
    group = max(1, 65536 // (N * N))  # long stretches of music one at a time, to save memory
    for i in range(0, B, group):
        y = _norm(x[i:i + group], g('ag'))
        q, k, v = (y @ g('qkv').T).reshape(len(y), N, 3, H, 32).transpose(2, 0, 3, 1, 4)
        A = _rotate(q, cos, sin) @ _rotate(k, cos, sin).swapaxes(-1, -2)
        A *= np.float32(32 ** -0.5)
        A -= A.max(axis=-1, keepdims=True)
        np.exp(A, out=A)
        A /= A.sum(axis=-1, keepdims=True)
        gate = 1 / (1 + np.exp(-(y @ g('gw').T + g('gb'))))
        z = (A @ v).transpose(0, 2, 1, 3) * gate[..., None]
        out[i:i + group] = z.reshape(len(y), N, C) @ g('out').T
    x = x + out
    return x + _gelu(_norm(x, g('fg')) @ g('w1').T + g('b1')) @ g('w2').T + g('b2')


def _conv(x, w, name):
    """x: (bins, frames, channels); 3 frames wide, as many bins high as it moves on."""
    W = w[name + '.w']
    k = W.shape[2]
    F, T, C = x.shape
    y = x.reshape(F // k, k, T, C).transpose(0, 2, 1, 3).reshape(F // k, T, k * C)
    y = np.pad(y, ((0, 0), (1, 1), (0, 0)))
    M = W.transpose(3, 2, 1, 0).reshape(3, k * C, -1)
    return _gelu(sum(y[:, i:i + T] @ M[i] for i in range(3)) + w[name + '.b'])


def _network(S, w):
    x = (S * w['in.scale'] + w['in.shift']).T[:, :, None]
    x = _conv(x, w, 'stem')
    for i in range(3):
        x = _block(x.swapaxes(0, 1), w, '%df' % i).swapaxes(0, 1)
        x = _conv(_block(x, w, '%dt' % i), w, '%dc' % i)
        progress.tick()
    F, T, C = x.shape
    x = x.transpose(1, 2, 0).reshape(T, C * F) @ w['lin.w'].T + w['lin.b']
    x = x[None]
    for i in range(6):
        x = _block(x, w, 'm%d' % i)
    progress.tick()
    y = _norm(x[0], w['norm']) @ w['head.w'].T + w['head.b']
    return np.c_[y[:, 0] + y[:, 1], y[:, 1]]


def activations(mono, heard=None):
    """mono: float32 at 22050 Hz -> (frames, 2): log odds of a beat and of the start of a bar.
    heard: called with what is known so far, from the start of the song, after every piece."""
    S = spectrogram(mono)
    n, size, edge = len(S), 1500, 6
    with np.load(WEIGHTS) as f:
        w = {k: f[k].astype(np.float32) for k in f.files}
    starts = list(range(-edge, n - edge, size - 2 * edge))
    if n > size - 2 * edge:
        starts[-1] = n - (size - edge)
    progress.step('beats', 4 * len(starts))
    ends = [min(a + size, n + edge) for a in starts]
    part = lambda a, b: _network(np.pad(S[max(a, 0):min(b, n)], ((max(0, -a), max(0, b - n)), (0, 0))), w)
    out = np.empty((n, 2), dtype=np.float32)
    with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) // 2))) as pool:
        done = 0
        for a, b, y in zip(starts, ends, pool.map(part, starts, ends)):
            out[done:b - edge] = y[done - a:-edge]  # where two pieces overlap, the first one counts
            done = b - edge
            if heard:
                heard(out[:done])
    return out


# ---------------------------------------------------------------- from log odds to beats and bars


def _peaks(x, k=3):
    pad = np.pad(x, k, constant_values=-1e9)
    return x >= np.lib.stride_tricks.sliding_window_view(pad, 2 * k + 1).max(axis=1)


def follow(beat, down, meter, tau, short_bar=9.0, drift=60.0):
    """The best line of beats with `meter` beats per bar. beat, down: how likely each frame is a beat and
    the start of a bar (log odds). tau: the frames there may be between two beats.
    Returns (score, frames of the beats, their place in the bar)."""
    n = len(beat)
    b = np.clip(beat, -5, 5).astype(np.float64)
    d = np.clip(down, -5, 5).astype(np.float64)
    near = lambda x: np.lib.stride_tricks.sliding_window_view(np.pad(x, 1, constant_values=-5.0), 3).max(axis=1)
    miss = np.r_[0, np.cumsum(np.where(_peaks(beat), np.maximum(b, 0), 0))]  # beats that are passed over
    d = near(d)
    gain = np.tile(b - 0.5 * d, (meter, 1))
    gain[0] = b + 0.5 * d
    K = len(tau)
    step = -drift * np.abs(np.log(tau[:, None] / tau[None, :])) ** 1.5  # [from, to]
    enter = np.full((n + 1, meter, K), -np.inf)  # best score of a beat here, ready to go on at tempo 'to'
    came = np.zeros((n, meter, K), dtype=np.int16)
    cut = np.zeros((n, K), dtype=np.int8)
    final = np.full((n, meter, K), -np.inf)
    ks = np.arange(K)
    begun = {}  # beats that are the first one of the song, by frame
    for t in range(n):
        p = t - tau
        ok = p >= 0
        D = np.full((meter, K), -np.inf)
        if ok.any():
            k = ks[ok]
            E = enter[p[ok], :, k].T - (miss[t] - miss[p[ok] + 1])  # beats before this one: (place, tempo)
            D[1:, k] = E[:-1]
            E[:-1] -= short_bar
            j = E.argmax(axis=0)
            D[0, k] = E[j, np.arange(len(k))]
            cut[t, k] = j
        start = -miss[t] - (2.0 if t > 100 else 0.0)
        fresh = D < start
        D = np.where(fresh, start, D) + gain[:, t][:, None]
        final[t] = D
        cand = D[:, :, None] + step[None]
        f = cand.argmax(axis=1)
        came[t] = f
        enter[t] = cand.max(axis=1)
        if fresh.any():
            begun[t] = fresh
    tail = final - (miss[n] - miss[1:n + 1])[:, None, None]
    t, m, k = np.unravel_index(int(np.argmax(tail)), tail.shape)
    score = float(tail[t, m, k])
    out = []
    while True:
        out.append((t, m))
        if t in begun and begun[t][m, k]:
            break
        q = int(cut[t, k]) if m == 0 else m - 1
        t = t - tau[k]
        k, m = int(came[t, q, k]), q
    out = out[::-1]
    return score, np.array([x[0] for x in out]), np.array([x[1] for x in out])



def _likely_tempos(act):
    """One song keeps to one kind of beat, so each run only allows tempos close to each other. The beats
    alone show which tempos are worth a full search: they come first."""
    ranges = [np.arange(round(60 * FPS / (1.4 * slow)), round(60 * FPS / slow) + 1)
              for slow in (50, 60, 72, 86, 103, 124, 148, 170)]
    even = np.zeros(len(act))
    return sorted(ranges, key=lambda tau: -follow(act[:, 0], even, 1, tau)[0])


class Sketch:
    """A quick version of track() for a song of which more and more is known. The first minute decides the
    tempo and the beats per bar; after that only the new part is searched."""
    SURE = 50 * FPS  # the pieces from activations() are half a minute

    def __init__(self):
        self.frames, self.place = np.zeros(0, int), np.zeros(0, int)
        self.meter = self.tau = None
        self.done = 0

    def add(self, act, change):
        """act: activations() from the start of the song to where it is known. -> the same as track()"""
        down = np.clip(act[:, 1], -5, 5) + change
        if self.done < self.SURE:
            self.tau = _likely_tempos(act)[0]
            tried = [follow(act[:, 0], down, m, self.tau) + (m,) for m in (4, 3, 6)]
            _, self.frames, self.place, self.meter = max(tried, key=lambda x: x[0])
        else:  # go on from a bar line some seconds back: the end of the last part was less certain
            back = self.frames[(self.place == 0) & (self.frames <= self.done - 8 * FPS)]
            a = max(0, int(back[-1]) - 2) if len(back) else 0
            _, frames, place = follow(act[a:, 0], down[a:], self.meter, self.tau)
            keep = self.frames < a + (frames[0] if len(frames) else 0) - self.tau[0] // 2
            self.frames, self.place = np.r_[self.frames[keep], frames + a], np.r_[self.place[keep], place]
        self.done = len(act)
        return self.frames / float(FPS), self.meter, np.flatnonzero(self.place == 0)


def track(act, change=None):
    """act: activations(). change: (frames,), extra evidence for the start of a bar, e.g. chord changes.
    -> (beat times, beats per bar, indexes of the beats that start a bar)."""
    down = act[:, 1] if change is None else np.clip(act[:, 1], -5, 5) + change
    progress.step('bars', 10)
    ranges = _likely_tempos(act)
    progress.tick()
    found = []
    for tau in ranges[:3]:
        for meter in (4, 3, 6):
            score, frames, place = follow(act[:, 0], down, meter, tau)
            found.append((score, frames, place, meter))
            progress.tick()
    score, frames, place, meter = max(found, key=lambda x: x[0])
    return frames / float(FPS), meter, np.flatnonzero(place == 0)
