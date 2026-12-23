"""Finds beats, key and lead sheets in the background, one song at a time."""
import heapq
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

from . import progress, updater


class Analyzer:
    """Finds BPM, beats and key one song at a time, each in its own low-priority process so the
    window and the audio stay smooth. The song you open goes to the front of the queue;
    sections from the audio and the lead sheet are only made when asked for."""

    def __init__(self, bus):
        self.bus = bus
        self.q = []
        self.pending = set()
        self.seq = 0
        self.now = (None, '', 0.0, False)  # the song whose lead sheet is being made, its progress file, when
        # that began, and whether its separated instruments are used too
        self.took = {}  # song: (seconds its lead sheet took, separated instruments used)
        self.cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def add(self, sid, path, urgent=False, sections=False, sheet=False, stems='', song=None):
        with self.cv:
            sections = 'sheet' if sheet else sections
            key = (sid, sections)
            if key in self.pending and not urgent:
                return
            self.seq += 1
            heapq.heappush(self.q, (0 if urgent else 1, self.seq, sid, path, sections, stems, song))
            self.pending.add(key)
            self.cv.notify()

    def progress(self, sid):
        """How far the lead sheet of this song is: (0..1, what is going on), or None while it waits."""
        now, path = self.now[:2]
        return progress.read(path) if now == sid else None

    def draft(self, sid, seen=None):
        """(stamp, unfinished lead sheet) of this song, or None when there is nothing newer than the stamp `seen`."""
        now, path = self.now[:2]
        return progress.read_draft(path, seen) if now == sid else None

    @staticmethod
    def _command(args):
        if updater.FROZEN:
            return [sys.executable] + args
        return [sys.executable, os.path.join(updater.APP_DIR, 'run_tempo.py')] + args

    def _run(self):
        while True:
            with self.cv:
                while not self.q:
                    self.cv.wait()
                _, _, sid, path, sections, stems, song = heapq.heappop(self.q)
                if (sid, sections) not in self.pending:
                    continue
                self.pending.discard((sid, sections))
            out = os.path.join(tempfile.gettempdir(), 'tempo-analysis-%d-%d.json' % (os.getpid(), sid))
            try:
                args = ['--analyze', path, out] + (['sections'] if sections else [])
                env = None
                if sections == 'sheet':  # see analysis.analyze
                    env = dict(os.environ, TEMPO_LEADSHEET='1', TEMPO_STEMS=stems, TEMPO_PROGRESS=out + '.progress',
                               TEMPO_SONG=json.dumps(song or {}))
                    self.now = (sid, out + '.progress', time.monotonic(), bool(stems))
                flags = 0x00004000 | 0x08000000 if sys.platform == 'win32' else 0  # below normal, no window
                subprocess.run(self._command(args), timeout=1200 if env else 600, creationflags=flags, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with open(out, encoding='utf-8') as f:
                    res = json.load(f)
                if res.get('error'):
                    raise RuntimeError(res['error'])
                if res.get('sheet'):
                    self.took[sid] = (time.monotonic() - self.now[2], self.now[3])
                self.bus.analyzed.emit(sid, res, '')
            except Exception as e:
                self.bus.analyzed.emit(sid, None, str(e) or type(e).__name__)
            finally:
                self.now = (None, '', 0.0, False)
                for f in [out] + progress.files(out + '.progress'):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
            time.sleep(0.3)
