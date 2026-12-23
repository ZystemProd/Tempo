"""Render Tempo's window offscreen with a test song and save screenshots (used in CI)."""
import os
import sys
import json
import tempfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtCore import QStandardPaths  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QStandardPaths.setTestModeEnabled(True)

import types  # noqa: E402

_sd = types.ModuleType('sounddevice')  # CI machines have no sound card
_sd.query_devices = lambda kind=None: {'default_samplerate': 44100.0}


class _Stream:
    latency = 0.0

    def __init__(self, **k):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


_sd.OutputStream = _Stream
sys.modules['sounddevice'] = _sd

from tempo import app as tapp, audio  # noqa: E402
from tempo.songlist import drag_pixmap  # noqa: E402

out_dir = sys.argv[1] if len(sys.argv) > 1 else 'screens'
os.makedirs(out_dir, exist_ok=True)
QApplication.setApplicationName('Tempo')
qa = QApplication([])
qa.setStyle('Fusion')
qa.setPalette(tapp.dark_palette())
qa.setStyleSheet(tapp.QSS)

sr = 44100
t = np.arange(sr * 200) / sr
x = (0.3 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(t))).astype(np.float32)
song = os.path.join(tempfile.mkdtemp(), 'Black or White (Single Version).wav')
audio.write_wav(song, np.stack([x, x], 1), sr)

w = tapp.MainWindow()
for f in ('ACDC - TNT.wav', 'Castle On The Hill.wav'):
    audio.write_wav(os.path.join(os.path.dirname(song), f), np.stack([x[:sr], x[:sr]], 1), sr)
ids, _ = w.lib.add_paths([os.path.dirname(song)])
for name in ('Drums', 'Guitar', 'Piano', 'Vocal'):
    w.lib.create_collection(name)
w.refresh_sidebar()
w.refresh()
_sid = w.lib.songs('all', 'Black')[0]['id']
w.lib.update(_sid, stems=json.dumps(['vocals', 'drums', 'bass', 'other']))
w.lib.update(_sid, sections=json.dumps({'edited': True, 'items': [
    {'t': 0, 'name': 'Intro'}, {'t': 12, 'name': 'Verse 1'}, {'t': 34, 'name': 'Pre-chorus'},
    {'t': 44, 'name': 'Chorus'}, {'t': 66, 'name': 'Verse 2'}, {'t': 88, 'name': 'Pre-chorus'},
    {'t': 98, 'name': 'Chorus'}, {'t': 120, 'name': 'Bridge'}, {'t': 140, 'name': 'Chorus'},
    {'t': 176, 'name': 'Outro'}]}))
w.refresh()
s = w.lib.get(_sid)
w._pending = (s, False)
w.load_token = 1
a = audio.decode(s['path'], w.player.sr)
w._on_loaded(1, a, {}, audio.peaks(a))
w.set_loop(40.0, 62.0, True)
w.player.seek(55.0)
for size in ((1440, 830), (1280, 760)):
    if size[0] < 1400:
        w.findChild(tapp.QSplitter).setSizes([190, 1000, 260])
        w.vsplit.setSizes([150, 500])
    w.resize(*size)
    w.show()
    for _ in range(5):
        qa.processEvents()
    w._tick()
    qa.processEvents()
    w.grab().save(os.path.join(out_dir, 'tempo-%dx%d.png' % size))
    print('saved', size)
# drag-and-drop look: a collection lit up as the drop target, with the drag label at the cursor
w.resize(1280, 760)
for _ in range(3):
    qa.processEvents()
side = w.sidebar
target = [side.item(i) for i in range(side.count()) if str(side.item(i).data(tapp.Qt.UserRole)).startswith('collection:')][1]
side._highlight(target)
qa.processEvents()
shot = w.grab()
from PySide6.QtGui import QPainter, QCursor  # noqa: E402
from PySide6.QtCore import QPoint  # noqa: E402
rect = side.visualItemRect(target)
cursor_at = side.viewport().mapTo(w, rect.center() + QPoint(30, 0))
painter = QPainter(shot)
painter.drawPixmap(cursor_at, drag_pixmap('\u266a  Black or White (Single Version)', shot.devicePixelRatio()))
painter.setPen(tapp.QColor('#ffffff'))
painter.setBrush(tapp.QColor('#000000'))
arrow = [cursor_at + QPoint(*xy) for xy in ((0, 0), (0, 16), (4, 12), (7, 18), (9, 17), (6, 11), (11, 11))]
from PySide6.QtGui import QPolygon  # noqa: E402
painter.drawPolygon(QPolygon(arrow))
painter.end()
shot.copy(0, 60, 640, 420).save(os.path.join(out_dir, 'tempo-drag.png'))
print('saved drag')
# the export window, with speed/pitch changed and vocals muted
w.player.speed, w.player.semis = 0.85, -2
_z = np.zeros((10, 2), np.float32)
w.player.src.stems = {n: _z for n in ('vocals', 'drums', 'bass', 'other')}
w.player.src.use_stems = True
if not getattr(w, 'stem_rows', None):
    from PySide6.QtWidgets import QPushButton as _B, QSlider as _S
    w.stem_rows = {n: (_B(checkable=True), _B(checkable=True), _S(maximum=150, value=100)) for n in w.player.src.stems}
w.stem_rows['vocals'][0].setChecked(True)
w.stem_rows['bass'][2].setValue(130)
print('mix:', w._mix_summary())


def _grab_exec(dlg):
    dlg.adjustSize()
    dlg.show()
    for _ in range(3):
        qa.processEvents()
    dlg.grab().save(os.path.join(out_dir, 'tempo-export.png'))
    print('saved export dialog')
    return 0


tapp.QDialog.exec = _grab_exec
w.export()
w.player.close()
