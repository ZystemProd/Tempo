"""Checks what comes out of the speakers and into exported files: playing, loops, clicks, count-in, speed, pitch,
the instrument mix and export. Part of check.py; also runs on its own. No sound card needed."""
import os
import shutil
import tempfile

import numpy as np

import sandbox  # noqa: F401
from tempo import audio, stretch
from tempo.player import Player, render_offline

SR = 44100
BLOCK = 1024


def stereo(x):
    return np.stack([x, x], 1).astype(np.float32)


def tone(freq, seconds, level=0.4):
    return stereo(level * np.sin(2 * np.pi * freq * np.arange(int(seconds * SR)) / SR))


def player(song, **stems):
    p = Player()
    p.volume = 1.0
    p.load(song, stems)
    return p


def listen(p, seconds):
    """What the sound card gets in the next seconds."""
    out = []
    for _ in range(int(np.ceil(seconds * SR / BLOCK))):
        block = np.full((BLOCK, 2), np.nan, dtype=np.float32)
        p._cb(block, BLOCK, None, None)
        assert not p.error, p.error
        out.append(block)
    out = np.concatenate(out)
    assert np.isfinite(out).all()
    return out


def loud(x):
    return float(np.sqrt(np.mean(x ** 2)))


def pitch(x):
    return stretch._measure_freq(x, SR)


def starts(x):
    """The times at which clicks start in otherwise silent sound."""
    on = np.flatnonzero(np.abs(x[:, 0]) > 0.02)
    return on[np.r_[True, np.diff(on) > 2000]] / SR


def same(a, b, tolerance):
    a, b = np.asarray(a), np.asarray(b)
    assert a.shape == b.shape and np.all(np.abs(a - b) < tolerance), (a, b)


# every sample says where in the song it is
LONG = 4 * SR
ramp = stereo(np.arange(LONG) / LONG * 0.9 + 0.05)
where = lambda x: (x[:, 0] - 0.05) / 0.9 * 4

p = player(ramp)
assert loud(listen(p, 0.1)) == 0, 'sound before play'
p.play()
x = listen(p, 1)
assert np.allclose(x, ramp[:len(x)]), 'the song does not come out unchanged at 100 %'
same(p.position(), len(x) / SR, 1e-6)
p.pause()
at = p.position()
assert loud(listen(p, 0.1)) == 0 and p.position() == at
p.play()
same(where(listen(p, 0.1))[0], at, 1e-3)
p.seek(3.5)
same(where(listen(p, 0.1))[0], 3.5, 1e-3)
listen(p, 1)
assert p.ended and not p.playing, 'the song does not stop at the end'
p.play()
same(where(listen(p, 0.1))[0], 0.0, 1e-3)
p.volume = 0.5
p.seek(2)
same(listen(p, 0.1)[0], ramp[2 * SR] / 2, 1e-4)

# a loop goes from B straight on to A, again and again
p = player(ramp)
p.set_loop(1.0, 1.5)
p.play()
x = where(listen(p, 3))
same(x[0], 1.0, 1e-3)
assert x.min() > 0.99 and x.max() < 1.501, 'the loop plays something outside it'
for k in range(1, 6):
    same(x[int((k * 0.5 + 0.1) * SR)], 1.1, 1e-3)
p.set_loop(None, None)
listen(p, 1)
assert p.position() > 1.6, 'the loop does not turn off'

# clicks on the beats, at any speed, and around a loop
quiet = np.zeros((8 * SR, 2), dtype=np.float32)
beats = np.arange(0.25, 8, 0.5)
for speed in (1.0, 0.5, 1.5):
    p = player(quiet)
    p.set_beats(beats, 0)
    p.set_click(True)
    p.set_speed(speed)
    p.play()
    x = starts(listen(p, 3))
    same(x, (beats / speed)[:len(x)], 0.004)
    assert len(x) >= int(3 * 2 * speed) - 1
p = player(quiet)
p.set_beats(beats, 0)
p.set_click(True)
p.set_loop(1.0, 2.0)
p.play()
same(starts(listen(p, 3.0))[:6], 0.25 + 0.5 * np.arange(6), 0.004)

# count-in: a bar of clicks, and the music right after it; also before every repeat of a loop
p = player(ramp)
p.set_beats(beats, 0)
p.set_countin(1)
p.play()
assert p.counting_in()
x = listen(p, 2.5)
same(starts(x[:int(1.99 * SR)]), [0, 0.5, 1, 1.5], 0.004)
same(where(x)[int(2.2 * SR)], 0.2, 1e-3)
p = player(ramp)
p.set_beats(beats, 0)
p.set_countin(2)
p.set_loop(1.0, 2.0)
p.play()
x = where(listen(p, 6))
for k in (0, 1):
    same(x[int((3 * k + 2.5) * SR)], 1.5, 1e-3)
    assert x[int((3 * k + 0.3) * SR)] < 0, 'music during the count-in'

# speed and pitch, with every engine there is
engines = [stretch.PhaseVocoderEngine] + ([stretch.RubberBandEngine] if stretch.rubberband_available() else [])
for engine in engines:
    ok, info = stretch.selftest(engine)
    assert ok, (engine.name, info)
    for speed, semis in ((0.5, 0), (1.0, 12), (1.25, -5), (0.75, 0.5)):
        p = player(tone(440, 8))
        p.engine = engine(SR)
        p.set_speed(speed)
        p.set_pitch(semis)
        p.play()
        x = listen(p, 2)
        want = 440 * 2 ** (semis / 12)
        assert abs(pitch(x[SR // 2:]) / want - 1) < 0.01, (engine.name, speed, semis, pitch(x[SR // 2:]), want)
        assert 0.15 < loud(x[SR // 2:]) < 0.45, (engine.name, speed, semis)
        same(p.position(), len(x) / SR * speed, 0.01)
    p = player(np.concatenate([tone(330, 2), tone(660, 2)]))  # a slow loop stays in its part of the song
    p.engine = engine(SR)
    p.set_speed(0.5)
    p.set_loop(2.2, 3.2)
    p.play()
    x = listen(p, 5)
    assert all(abs(pitch(x[int(t * SR):int((t + 0.8) * SR)]) - 660) < 8 for t in (0.6, 2.6)), engine.name
    p.set_speed(1.0)
    listen(p, 0.5)
    assert 2.2 <= p.position() <= 3.2

# the instruments: mute, solo and volume
low, high = tone(220, 3, 0.2), tone(880, 3, 0.2)
p = player(audio.Pcm16.from_float(low + high), bass=audio.Pcm16.from_float(low), other=high)
p.play()
mix = listen(p, 0.5)
p.seek(0)
p.set_mix(True, {'bass': 1.0, 'other': 1.0})
assert np.allclose(listen(p, 0.5), mix, atol=2e-4), 'the instruments together are not the song'
p.seek(0)
p.set_mix(True, {'bass': 0.0, 'other': 0.5})
assert np.allclose(listen(p, 0.5), high[:len(mix)] / 2, atol=2e-4)
p.seek(0)
p.set_mix(False, {})
assert np.allclose(listen(p, 0.5), mix, atol=2e-4)

# another output (headphones): go on where the music was, or stay paused
at = p.position()
p.switch_output()
assert p.playing and p.stream is not None
same(p.position(), at, 1e-3)
p.switch_output(resume=False)
assert not p.playing and p.stream is None
print('playing: all right, with ' + ' and '.join(e.name for e in engines))

# ---------------------------------------------------------------- export
work = tempfile.mkdtemp()
song = np.concatenate([tone(330, 1.5), tone(660, 1.5)])
stems = {'bass': song / 2, 'other': song / 2}
whole = render_offline(song, {}, {}, False, SR, 1.0, 0.0, 0.0, 3.0)
assert whole.shape == song.shape and np.allclose(whole[1000:-1000], song[1000:-1000])
part = render_offline(song, {}, {}, False, SR, 1.0, 0.0, 1.6, 2.6)
assert len(part) == SR and abs(pitch(part) - 660) < 3
told = []
slow = render_offline(song, {}, {}, False, SR, 0.5, 12, 0.0, 1.5, progress=told.append)
assert len(slow) == 3 * SR and abs(pitch(slow[SR // 2:-SR // 2]) - 660) < 6 and told[-1] == 1.0 and told == sorted(told)
half = render_offline(song, stems, {'bass': 0.0, 'other': 1.0}, True, SR, 1.0, 0.0, 0.0, 3.0)
assert np.allclose(half[1000:-1000], song[1000:-1000] / 2, atol=1e-4)
assert render_offline(song, {}, {}, False, SR, 0.5, 0, 0.0, 3.0, cancelled=lambda: True) is None
for ext in ('wav', 'mp3', 'm4a', 'flac'):
    path = os.path.join(work, 'Ett två.' + ext)
    audio.export(path, whole, SR)
    for x in (audio.decode(path, SR), audio.decode_compact(path, SR).to_float()):
        assert abs(len(x) - len(song)) < 0.1 * SR, (ext, len(x))
        assert abs(pitch(x[SR // 4:SR]) - 330) < 2 and abs(pitch(x[2 * SR:SR * 11 // 4]) - 660) < 3, ext
        assert abs(loud(x[SR // 4:SR]) / loud(song[SR // 4:SR]) - 1) < 0.05, ext
    assert abs(audio.read_tags(path)['duration'] - 3) < 0.1, ext
for data in (song, audio.Pcm16.from_float(song)):
    top = audio.peaks(data)
    assert len(top) == 1600 and top.max() == 1.0 and top.min() >= 0
try:
    audio.decode(os.path.join(work, 'missing.mp3'), SR)
    raise AssertionError('a missing file was read')
except RuntimeError:
    pass
shutil.rmtree(work, ignore_errors=True)
print('export: all right')
