"""Checks the parts of the window that check.py leaves out: splitting a song and the mixer, export, loops and
speed, lyrics, and quick updates. Part of check.py; also runs on its own. No sound card, screen or internet
needed: a small script stands in for the instrument splitter, and made-up answers for the websites."""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp()
os.environ['TEMPO_DATA_DIR'] = os.path.join(WORK, 'data')
sys.excepthook = lambda *e: (sys.__excepthook__(*e), os._exit(1))  # also errors inside Qt's own calls

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QNativeGestureEvent, QPointingDevice, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox  # noqa: E402

import sandbox  # noqa: E402
from tempo import __version__, addons, app as tapp, audio, lyrics, updater  # noqa: E402
from tempo.dialogs import UpdateDialog  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, 'packaging'))
import notes  # noqa: E402

sandbox.separate(tapp, os.path.join(WORK, 'library'))
SR = 44100

# ---------------------------------------------------------------- lyrics, without the window
lines, timed = lyrics.parse_text('[00:12.50]Two\n[00:01.00][01:05]Both\nno time')
assert timed and lines == [(1.0, 'Both'), (12.5, 'Two'), (65.0, 'Both')], lines
assert lyrics.parse_text('One\nTwo') == ([(None, 'One'), (None, 'Two')], False)
assert lyrics.parse({'instrumental': True})[0][0][1] == '(Instrumental)'
exact = {'id': 1, 'trackName': 'A', 'plainLyrics': 'x', 'duration': 100}
others = [{'id': 2, 'plainLyrics': 'x', 'duration': 300}, {'id': 3, 'duration': 201}, exact,
          {'id': 4, 'syncedLyrics': '[00:01]x', 'duration': 205}]
lyrics._get = lambda where, params: exact if where == 'get' else others
assert [r['id'] for r in lyrics.search('a b', 'A', 'B', 200)] == [1, 4, 2]
assert [r['id'] for r in lyrics.search('a b', duration=290)] == [2, 4, 1]
print('lyrics: all right')

# ---------------------------------------------------------------- updates
files = {}  # address: contents


def fake_open(url, accept='', timeout=20):
    if url not in files:
        raise OSError('no internet')
    r = io.BytesIO(files[url])
    r.headers = {'Content-Length': str(len(files[url]))}
    return r


def release(version, runtime, *names, code=None):
    """A release with the information file, the code and the given apps."""
    base = 'https://test/%s/' % version
    files[base + 'Tempo-update.json'] = json.dumps({'version': version, 'runtime': runtime}).encode()
    z = io.BytesIO()
    with zipfile.ZipFile(z, 'w') as f:
        for name, text in (code or {'tempo/__init__.py': '__version__ = "%s"' % version}).items():
            f.writestr(name, text)
    files[base + 'Tempo-code.zip'] = z.getvalue()
    return {'tag_name': 'v' + version, 'assets': [
        {'name': n, 'browser_download_url': base + n, 'size': 1} for n in ('Tempo-update.json', 'Tempo-code.zip') + names]}


real = {k: getattr(updater, k) for k in ('_open', 'FROZEN', 'runtime', 'latest_release', 'releases', '__version__')}
updater._open, updater.FROZEN, updater.runtime, updater.__version__ = fake_open, True, lambda: 'mine', '1.9.10'
full = updater.app_asset_name()
assert updater.is_newer('v1.10.0') and updater.is_newer('v2.0') and not updater.is_newer('v1.9.10') and not updater.is_newer('v1.9.9')
assert updater.plan(release('1.10.0', 'mine', full)) == 'code'
assert updater.plan(release('1.10.0', 'other', full)) == 'full'
assert updater.plan(release('1.10.0', 'other')) is None
newest, before = release('1.12.0', 'other'), release('1.11.0', 'mine')
updater.latest_release, updater.releases = lambda: newest, lambda: [newest, before, release('1.8.0', 'mine')]
found = updater.find_update()
assert (found['tag_name'], found['_plan']) == ('v1.11.0', 'code'), 'the newest version this computer can use is not found'
assert found['_changes'] == []
# what is new, also in the versions in between, without what GitHub adds
old = release('1.10.0', 'mine')
before['body'] = "## What's Changed\n* Zoom in by @Someone in https://github.com/a/b/pull/26\n\n**Full Changelog**: https://github.com/a/b"
old['body'] = '- Notes. For the *sung* melody.\n\n## New Contributors\n* @Someone made their first contribution'
updater.releases = lambda: [newest, before, old, dict(release('1.8.0', 'mine'), body='- Known already')]
told = [('1.11.0', ['Zoom in']), ('1.10.0', ['Notes. For the *sung* melody.'])]
assert updater.find_update()['_changes'] == told, updater.find_update()['_changes']
updater.latest_release = lambda: before
assert updater.find_update()['_changes'] == told
updater.releases = lambda: 1 / 0  # the list of versions can't be read: the update is still offered
assert updater.find_update()['_changes'] == told[:1]
assert updater.note_lines(notes.notes(__version__)), 'WHATS-NEW.md says nothing about this version'
updater.install_code_update(found)
code = os.path.join(WORK, 'data', 'code')
active = lambda: json.load(open(os.path.join(code, 'active.json')))
assert active() == {'version': '1.11.0', 'runtime': 'mine'}
assert os.path.isfile(os.path.join(code, '1.11.0', 'tempo', '__init__.py'))
bad = release('1.13.0', 'mine', code={'something/else.txt': ''})
cut = release('1.14.0', 'mine')
files['https://test/1.14.0/Tempo-code.zip'] = files['https://test/1.14.0/Tempo-code.zip'][:60]  # half a download
gone = release('1.15.0', 'mine')
del files['https://test/1.15.0/Tempo-code.zip']
for rel in (bad, cut, gone):
    try:
        updater.install_code_update(rel)
        raise AssertionError('a broken update was installed')
    except (RuntimeError, OSError, zipfile.BadZipFile):
        pass
    assert active()['version'] == '1.11.0' and os.listdir(os.path.join(code, '1.11.0')), 'a broken update replaced a good one'
assert sorted(os.listdir(code)) == ['1.11.0', 'active.json'], os.listdir(code)
for k, v in real.items():
    setattr(updater, k, v)
print('updates: all right')

# ---------------------------------------------------------------- the window
updater.find_update = lambda: {'tag_name': 'v0'}
lyrics.search = lambda *a: []
boxes = []
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.warning = staticmethod(lambda *a, **k: boxes.append(a[2]))
tapp.reveal = lambda path: None

FAKE = os.path.join(WORK, 'splitter.py')  # does what stems_worker.py promises: song, folder, model, progress file
with open(FAKE, 'w') as f:
    f.write('''
import json, os, sys, time
sys.path.insert(0, %r)
from tempo.audio import decode, write_wav
src, out, model, prog = sys.argv[1:]
def say(line):
    with open(prog, 'a') as f:
        f.write(line + '\\n')
say('STAGE 1 Starting'); say('PROGRESS 1')
if model == 'fails':
    say('ERROR out of memory'); sys.exit(1)
if model == 'waits':
    time.sleep(60)
x = decode(src, 44100)
os.makedirs(out, exist_ok=True)
names = ['vocals', 'drums', 'bass', 'other']
for k, name in enumerate(names):
    write_wav(os.path.join(out, name + '.wav'), x * (k + 1) / 10, 44100)
say('PROGRESS 99'); say('DONE ' + json.dumps(names))
''' % ROOT)
addons.installed = lambda d: True
addons.outdated = lambda d: False
addons.command = lambda d, args: (sys.executable, [FAKE] + args)


def until(ready, seconds=40):
    end = time.time() + seconds
    while not ready():
        assert time.time() < end, 'took too long'
        qa.processEvents()
        time.sleep(0.005)


def wait(seconds):
    end = time.time() + seconds
    until(lambda: time.time() > end)


QApplication.setApplicationName('Tempo')
qa = QApplication([])
for many in ([], told, [('2.0', ['A <change> & more. Why it is good, in some more words than fit on one line.'] * 30)]):
    d = UpdateDialog(None, '2.0', '1.0', many, 'A quick update.')
    d.show()
    qa.processEvents()
    assert not d.grab().isNull() and d.height() < 640, 'the update window is too tall'
    d.close()
w = tapp.MainWindow()
w.analyzer.add = lambda *a, **k: None
w.show()
os.makedirs(os.path.join(WORK, 'songs'))
tone = lambda f, s: 0.4 * np.sin(2 * np.pi * f * np.arange(int(s * SR)) / SR)
x = np.concatenate([tone(330, 2), tone(660, 2)])
for name in ('First', 'Second'):
    audio.write_wav(os.path.join(WORK, 'songs', name + '.wav'), np.stack([x, x], 1).astype(np.float32), SR)
first, second = (w.lib.add_file(os.path.join(WORK, 'songs', n + '.wav')) for n in ('First', 'Second'))


def open_song(sid):
    w.open_song(sid, autoplay=False)
    until(lambda: w._pending is None and w.song and w.song['id'] == sid and not w.stems_loading)


# speed, pitch and loops: the buttons and the player agree, and another song starts fresh
open_song(first)
w.set_speed(0.75)
w._step_pitch(2)
w.set_loop(2.5, 1.0, True)
p = w.player
assert (p.speed, p.semis, p.loop_bounds) == (0.75, 2.0, (SR, int(2.5 * SR)))
assert w.speed_lbl.text() == '75%' and w.speed_sl.value() == 75 and w.preset_btns[75].isChecked() and w.p_val.text() == '+2'
w.toggle_loop()
assert p.loop_bounds is None and w.loop_a == 1.0
w.toggle_loop()
w.nudge_speed(-500)
assert p.speed == 0.25
w.seek(1.2)
w.seek_rel(-5)
assert p.position() == 0
w.toggle()
assert p.playing
open_song(second)
assert (p.speed, p.semis, p.loop_bounds, p.playing, w.loop_a) == (1.0, 0.0, None, False, None)


# splitting
def split(model='htdemucs'):
    w.stem_model.addItem(model, model)
    w.stem_model.setCurrentIndex(w.stem_model.count() - 1)
    w.split_stems()
    assert w.stem_proc and w._split


leftovers = lambda: os.listdir(work) if os.path.isdir(work) else []
work = os.path.join(tapp.data_dir(), 'stems-work')
split('fails')
until(lambda: w._split is None)
assert 'out of memory' in w.stem_status.text() and not w.lib.get(second)['stems'] and not leftovers()
split('waits')
wait(0.2)
w.cancel_split()
until(lambda: w._split is None)
assert 'cancelled' in w.stem_status.text() and w.stem_proc is None and not leftovers()
split()
open_song(first)  # go on with another song meanwhile
until(lambda: w._split is None)
names = ['vocals', 'drums', 'bass', 'other']
assert json.loads(w.lib.get(second)['stems']) == names and not w.lib.get(first)['stems'] and not w.stems
kept = sorted(os.listdir(w._stem_dir(second)))
assert [os.path.splitext(n)[0] for n in kept] == sorted(names) and not any(n.endswith('.wav') for n in kept), kept
assert not leftovers()
open_song(second)
assert list(w.stems) == names and list(w.stem_rows) == names

# the mixer
gains = lambda: [round(p.src.gains[n], 2) for n in names]
w.stem_rows['drums'][0].setChecked(True)  # mute
assert p.src.use_stems and gains() == [1, 0, 1, 1] and w._mix_summary()[1] == 'no Drums'
w.stem_rows['bass'][1].setChecked(True)  # solo
assert gains() == [0, 0, 1, 0]
w.stem_rows['bass'][1].setChecked(False)
w.stem_rows['drums'][0].setChecked(False)
w.stem_rows['other'][2].setValue(50)
assert gains() == [1, 1, 1, 0.5]
w.stem_rows['vocals'][1].setChecked(True)

# export what is heard: one instrument, slower, only the loop
w.set_speed(0.5)
w.set_loop(2.2, 3.2, True)
target = os.path.join(WORK, 'out.wav')
offered = []
tapp.QFileDialog.getSaveFileName = staticmethod(lambda a, b, start, *k: (offered.append(start), (target, ''))[1])


def accept(d):
    box = d.findChildren(QComboBox)[0]
    assert box.count() == 2 and box.currentIndex() == 1
    return tapp.QDialog.Accepted


plain_exec, tapp.QDialog.exec = tapp.QDialog.exec, accept
w.export()
until(lambda: os.path.isfile(target) and w.statusBar().currentMessage().startswith('Exported'))
tapp.QDialog.exec = plain_exec
assert not boxes, boxes
y = audio.decode(target, SR)
assert abs(len(y) / SR - 2.0) < 0.05
z = y[SR // 2:-SR // 2, 0]
assert abs(np.sum((z[:-1] < 0) & (z[1:] >= 0)) / (len(z) / SR) - 660) < 8, 'the wrong part was exported'
assert abs(np.sqrt(np.mean(z ** 2)) - 0.4 / 2 ** 0.5 / 10) < 0.01, 'not only the vocals were exported'
assert os.path.basename(offered[0]) == 'Second - 50% - Vocals only loop.mp3', offered

w._delete_stems()
assert not w.lib.get(second)['stems'] and not os.listdir(w._stem_dir(second)) and not w.stems and not p.src.use_stems

# timed lyrics follow the music, and their timing is kept with the song
rec = {'syncedLyrics': '[00:01.00]One\n[00:02.00]Two\n[00:03.00]Three'}
w._cache_lyrics(rec)
w._show_lyrics(*lyrics.parse(rec), rec)
for t, line in ((0.5, -1), (1.1, 0), (2.5, 1), (3.9, 2), (1.5, 0)):
    w._tick_lyrics(t)
    assert w.ly_cur == line, (t, w.ly_cur)
w._nudge_lyrics(0.25)
w._nudge_lyrics(0.25)
w._tick_lyrics(2.2)
assert w.ly_cur == 0
w.seek(2.0)
w.ly_sync.setChecked(True)  # 'this line is sung now'
w.player.pause()
w.player.seek(2.0)
w._lyric_clicked(w.ly_list.item(0))
assert w.ly_offset == 1.0
w._lyric_clicked(w.ly_list.item(1))
assert abs(w.player.position() - 2.7) < 0.01
open_song(first)
assert w.ly_list.count() == 0 and w.ly_offset == 0
open_song(second)
assert w.ly_list.count() == 3 and w.ly_offset == 1.0 and w.ly_synced

# sections: add, move, loop, jump and back to automatic
w._save_sections([{'t': 2, 'name': 'Chorus'}, {'t': 0, 'name': 'Verse 1'}])
assert [s['name'] for s in w._sections()] == ['Verse 1', 'Chorus']
w._section_move(1, 1.5)
w._section_loop(0)
assert (w.loop_a, w.loop_b, w.loop_on) == (0, 1.5, True)
w.set_loop(None, None, False)
w.seek(0.2)
w.jump_section(1)
assert abs(p.position() - 1.5) < 0.01
w._section_reset()
assert not w.lib.get(second)['sections']

# zooming in on the waveform: how far, what stays in view, and that clicks and drags still find the right place
long = os.path.join(WORK, 'songs', 'Long.wav')
hum = np.tile(tone(330, 1) * np.linspace(1, 0.2, SR), 60)
audio.write_wav(long, np.stack([hum, hum], 1).astype(np.float32), SR)
third = w.lib.add_file(long)
open_song(third)
wave = w.wave
near = lambda a, b, d=0.1: abs(a - b) < d
seen = lambda: tuple(round(x, 2) for x in wave.view)


def mouse(kind, x, y=60, button=Qt.LeftButton):
    at = QPointF(x, y)
    held = Qt.NoButton if kind == QEvent.MouseButtonRelease else button
    qa.sendEvent(wave, QMouseEvent(kind, at, wave.mapToGlobal(at), button, held, Qt.NoModifier))


def drag(a, b, y=60):
    mouse(QEvent.MouseButtonPress, a, y)
    mouse(QEvent.MouseMove, b, y)
    mouse(QEvent.MouseButtonRelease, b, y)


def scroll(dx, dy, keys=Qt.NoModifier, x=0):
    e = QWheelEvent(QPointF(x, 60), wave.mapToGlobal(QPointF(x, 60)), QPoint(), QPoint(dx, dy), Qt.NoButton, keys,
                    Qt.NoScrollPhase, False)
    qa.sendEvent(wave, e)


W = wave.width()
assert seen() == (0, 60) and len(wave.peaks) == 12800
assert wave.whole_btn.isHidden() and not wave.out_btn.isEnabled()
scroll(0, 120, Qt.ControlModifier, W / 2)
assert near(wave.view[1], 48) and near(wave.view[0] + wave.view[1] / 2, 30), 'the place under the mouse moved'
for _ in range(20):
    scroll(0, 120, Qt.ControlModifier, W / 2)
assert near(wave.view[1], 8) and near(wave.view[0], 26) and not wave.in_btn.isEnabled(), 'zoomed in too far'
assert not wave.grab().isNull()
scroll(-120, 0)
assert near(wave.view[0], 26.8) and near(wave.view[1], 8)
drag(W * 0.25, W * 0.5)
assert near(w.loop_a, 28.8) and near(w.loop_b, 30.8), (w.loop_a, w.loop_b)
drag(W * 0.75, W * 0.75)
assert near(p.position(), 32.8)
w._tick()
w._save_sections([{'t': 0, 'name': 'Verse'}, {'t': 28, 'name': 'Chorus'}])
wave.grab()
drag(W * 0.15 + 12, W * 0.4, 10)  # the marker is at 28 s
assert near(w._sections()[1]['t'], 30), w._sections()
# the view turns to the music, but not while the user looks at another part
w.set_loop(None, None, False)
p.seek(40)  # as if the music got there
until(lambda: near(wave.view[0], 39.36))
drag(wave._free * 0.05, wave._free * 0.05, wave.height() - 8)  # the strip with the whole song
until(lambda: near(wave.view[0], 0, 0.01))
p.seek(41)
wait(0.3)
assert near(wave.view[0], 0, 0.01), 'the view left the part the user looks at'
w.seek(50)
w._tick()
until(lambda: near(wave.view[0], 49.36))
w.set_loop(10, 30, True)
wave.zoom(8 / 21.6)
p.seek(15)  # the loop fits, so all of it comes into view
until(lambda: near(wave.view[1], 21.6) and near(wave.view[0], 9.2))
at = lambda t: t / 60 * wave._free
low = wave.height() - 8
drag(at(9.2), at(20), low)  # an edge of the frame in the strip: the other edge stays
assert near(wave.view[0], 20) and near(sum(wave.view), 30.8), seen()
drag(at(30.8), at(5), low)
assert near(wave.view[0], 20) and near(wave.view[1], 8), 'the frame got too small'
mouse(QEvent.MouseButtonPress, at(20), low)
mouse(QEvent.MouseMove, at(-5), low)
mouse(QEvent.MouseMove, at(6.4), low)
mouse(QEvent.MouseButtonRelease, at(6.4), low)
assert near(wave.view[0], 6.4) and near(sum(wave.view), 28), seen()
w._keep_settings = True
open_song(third)  # what happens after splitting: the view stays
assert near(wave.view[1], 21.6)
mouse(QEvent.MouseButtonPress, W / 2)  # a loop that goes on past the edge
mouse(QEvent.MouseMove, W + 80)
until(lambda: wave.view[0] + wave.view[1] > 40)
mouse(QEvent.MouseButtonRelease, W + 80)
assert near(w.loop_a, 17.2) and w.loop_b > 40, (w.loop_a, w.loop_b)
wave.whole_btn.click()
until(lambda: seen() == (0, 60))
at = QPointF(W / 2, 60)
qa.sendEvent(wave, QNativeGestureEvent(Qt.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(), 2, at, at, at, 0.25,
                                       QPointF()))
assert near(wave.view[1], 48), 'pinching does not zoom'
wave.zoom_reset()
assert wave.whole_btn.isHidden()
wave.in_btn.click()
wave.in_btn.click()
until(lambda: near(wave.view[1], 15))
open_song(first)
assert near(wave.view[1], 4) and not wave.in_btn.isEnabled(), 'another song starts with the whole song in view'
print('zoom: all right')

# a song that is gone, or is not music, gives a message instead of trouble
broken = os.path.join(WORK, 'songs', 'Broken.mp3')
with open(broken, 'w') as f:
    f.write('not music')
sid = w.lib.add_file(broken)
w.open_song(sid)
until(lambda: 'Could not open' in w.sub_lbl.text())
os.remove(broken)
w.open_song(sid)
assert 'moved or deleted' in boxes.pop()
open_song(first)
w.close()
print('splitting, mixer, export and sections: all right')
shutil.rmtree(WORK, ignore_errors=True)
sys.stdout.flush()
os._exit(0)
