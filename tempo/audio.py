"""Reading and writing audio files (via ffmpeg) and reading song tags."""
import os
import shutil
import subprocess
import sys
import tempfile
import wave

import numpy as np

AUDIO_EXTS = {'.mp3', '.m4a', '.aac', '.wav', '.flac', '.ogg', '.opus', '.wma', '.aif', '.aiff', '.alac', '.mp4', '.webm'}
_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0
_ff = None


def ffmpeg_exe():
    global _ff
    if _ff:
        return _ff
    try:
        import imageio_ffmpeg
        _ff = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        _ff = shutil.which('ffmpeg')
    if not _ff:
        raise RuntimeError('ffmpeg was not found. Run the installer again.')
    return _ff


def is_audio(path):
    return os.path.splitext(path)[1].lower() in AUDIO_EXTS


def decode(path, sr):
    """Decode any audio file to a float32 array of shape (frames, 2) at sample rate sr."""
    cmd = [ffmpeg_exe(), '-v', 'error', '-nostdin', '-i', path, '-vn',
           '-f', 'f32le', '-acodec', 'pcm_f32le', '-ac', '2', '-ar', str(int(sr)), '-']
    p = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW)
    if p.returncode != 0 or not p.stdout:
        msg = p.stderr.decode('utf-8', 'replace').strip().splitlines()
        raise RuntimeError(msg[-1] if msg else 'Could not decode the file.')
    a = np.frombuffer(p.stdout, dtype='<f4')
    a = a[: len(a) - (len(a) % 2)]
    return a.reshape(-1, 2)


class Pcm16:
    """Stereo audio of shape (frames, 2) kept as 16-bit numbers: half the memory of float32.

    Values are stored with 6 dB of headroom (full scale is 2.0), so loud masters and separated
    instruments that go a little over 1.0 are kept as they are. That leaves a noise floor about
    90 dB below full scale, well under anything you can hear."""
    SCALE = 2.0 / 32767.0

    def __init__(self, data):
        self.data = data

    @classmethod
    def from_float(cls, x):
        y = np.empty(x.shape, dtype=np.int16)
        np.clip(np.rint(np.asarray(x, dtype=np.float32) * np.float32(1.0 / cls.SCALE)), -32767, 32767,
                out=y, casting='unsafe')
        return cls(y)

    def __len__(self):
        return len(self.data)

    @property
    def shape(self):
        return self.data.shape

    @property
    def nbytes(self):
        return self.data.nbytes

    def take(self, idx):
        """Float32 samples at the given frame indices (or slice), shape (len, 2)."""
        y = self.data[idx].astype(np.float32)
        y *= np.float32(self.SCALE)
        return y

    def to_float(self):
        return self.take(slice(None))


def as_float(a):
    """A float32 (frames, 2) array from either a Pcm16 or a plain array."""
    return a.to_float() if isinstance(a, Pcm16) else np.asarray(a, dtype=np.float32)


def decode_compact(path, sr):
    """Like decode(), but returns a Pcm16 and never holds the whole song as float32,
    so a 4-minute song needs about 46 MB instead of 92 MB (plus a short peak while reading)."""
    cmd = [ffmpeg_exe(), '-v', 'error', '-nostdin', '-i', path, '-vn',
           '-f', 'f32le', '-acodec', 'pcm_f32le', '-ac', '2', '-ar', str(int(sr)), '-']
    chunk = int(sr) * 8 * 4  # about four seconds of float32 stereo per read
    parts, rest = [], b''
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL,
                             creationflags=_NO_WINDOW)
        try:
            while True:
                buf = p.stdout.read(chunk)
                if not buf:
                    break
                buf = rest + buf
                k = len(buf) - len(buf) % 8
                rest = buf[k:]
                if k:
                    parts.append(Pcm16.from_float(np.frombuffer(buf[:k], dtype='<f4').reshape(-1, 2)).data)
        finally:
            p.stdout.close()
            code = p.wait()
        if code != 0 or not parts:
            err.seek(0)
            msg = err.read().decode('utf-8', 'replace').strip().splitlines()
            raise RuntimeError(msg[-1] if msg else 'Could not decode the file.')
    return Pcm16(np.concatenate(parts) if len(parts) > 1 else parts[0])


def write_wav(path, data, sr):
    """Write (frames, 2) float audio as 16-bit PCM WAV."""
    pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype('<i2')
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())


STEM_EXTS = ('.opus', '.flac', '.wav')  # preferred first: small Opus files, older WAV ones still play


def find_stem(folder, name):
    """Path of a separated instrument file in folder, whatever format it was saved in, or None."""
    for ext in STEM_EXTS:
        f = os.path.join(folder, name + ext)
        if os.path.exists(f):
            return f
    return None


def _encode(src, dst, codec):
    tmp = dst + '.part'
    cmd = [ffmpeg_exe(), '-v', 'error', '-nostdin', '-y', '-i', src, '-vn'] + codec[:-1] + ['-f', codec[-1], tmp]
    p = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW)
    if p.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) == 0:
        try:
            os.remove(tmp)
        except OSError:
            pass
        msg = p.stderr.decode('utf-8', 'replace').strip().splitlines()
        raise RuntimeError(msg[-1] if msg else 'Could not compress the file.')
    os.replace(tmp, dst)


# Opus at 160 kbit/s per instrument: about a tenth of a WAV, with no difference you can hear in practice.
OPUS = ['-c:a', 'libopus', '-b:a', '160k', '-vbr', 'on', '-application', 'audio', 'ogg']
FLAC = ['-c:a', 'flac', 'flac']  # fallback if this ffmpeg has no Opus encoder


def compress_stem(wav, dest_dir=None):
    """Replace a separated-instrument WAV with a much smaller Opus file (FLAC if Opus is unavailable).
    The WAV is removed only once the new file is complete. With dest_dir, the small file is made next
    to the WAV and then moved into dest_dir (for example the synced library), replacing any older copy
    of that instrument there in another format. Returns (new path, bytes saved)."""
    base = os.path.splitext(wav)[0]
    before = os.path.getsize(wav)
    try:
        dst = base + '.opus'
        _encode(wav, dst, OPUS)
    except RuntimeError:
        dst = base + '.flac'
        _encode(wav, dst, FLAC)
    os.remove(wav)
    saved = before - os.path.getsize(dst)
    if dest_dir:
        dst = move_stem_into(dst, dest_dir)
    return dst, saved


def move_stem_into(f, dest_dir):
    """Move a finished instrument file into dest_dir: copied under a temporary name first so a
    sync app never sees half a file, and older copies of the same instrument are removed."""
    os.makedirs(dest_dir, exist_ok=True)
    name = os.path.basename(f)
    stem, ext = os.path.splitext(name)
    final = os.path.join(dest_dir, name)
    part = final + '.part'
    shutil.copyfile(f, part)
    os.replace(part, final)
    os.remove(f)
    for other in STEM_EXTS:
        if other != ext:
            try:
                os.remove(os.path.join(dest_dir, stem + other))
            except OSError:
                pass
    return final


def wav_stems(folder):
    """Separated-instrument WAV files in folder that can still be made smaller."""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return [os.path.join(folder, n) for n in sorted(names)
            if n.lower().endswith('.wav') and not n.startswith('.')]


def export(path, data, sr):
    """Save as WAV, or as MP3/M4A/FLAC through ffmpeg depending on the extension."""
    ext = os.path.splitext(path)[1].lower()
    if ext == '.wav':
        write_wav(path, data, sr)
        return
    codec = {'.mp3': ['-c:a', 'libmp3lame', '-b:a', '256k'],
             '.m4a': ['-c:a', 'aac', '-b:a', '256k'],
             '.flac': ['-c:a', 'flac']}.get(ext, [])
    cmd = [ffmpeg_exe(), '-v', 'error', '-y', '-f', 'f32le', '-ar', str(int(sr)), '-ac', '2', '-i', '-'] + codec + [path]
    p = subprocess.run(cmd, input=np.ascontiguousarray(data, dtype='<f4').tobytes(),
                       capture_output=True, creationflags=_NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode('utf-8', 'replace').strip() or 'Export failed.')


def read_tags(path):
    """Return dict with title, artist, album, duration (seconds or None)."""
    info = {'title': os.path.splitext(os.path.basename(path))[0], 'artist': '', 'album': '', 'duration': None}
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
        if f is not None:
            if getattr(f, 'info', None) is not None and getattr(f.info, 'length', None):
                info['duration'] = float(f.info.length)
            tags = f.tags or {}
            for k in ('title', 'artist', 'album'):
                v = tags.get(k) if hasattr(tags, 'get') else None
                if v:
                    info[k] = str(v[0] if isinstance(v, (list, tuple)) else v)
    except Exception:
        pass
    return info


def peaks(data, cols=1600):
    """Waveform overview: one 0..1 value per column."""
    n = len(data)
    if n == 0:
        return np.zeros(cols, dtype=np.float32)
    if isinstance(data, Pcm16):  # stored values are never -32768, so abs() can't overflow
        d = data.data
        mono = (np.abs(d[:, 0]).astype(np.int32) + np.abs(d[:, 1])).astype(np.float32)
    else:
        mono = np.abs(data[:, 0]) + np.abs(data[:, 1])
    edges = np.linspace(0, n, cols + 1).astype(np.int64)
    out = np.maximum.reduceat(mono, edges[:-1]) if n >= cols else np.interp(np.linspace(0, n - 1, cols), np.arange(n), mono)
    m = float(out.max()) or 1.0
    return (out / m).astype(np.float32)
