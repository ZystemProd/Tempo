"""Checks that work is never lost or mixed up: syncing between two computers, lyrics, removed songs and
collections. Part of check.py; also runs on its own. No sound card or screen needed."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp()
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

from tempo import audio  # noqa: E402
from tempo.library import Library  # noqa: E402
from tempo.sync import SyncFolder  # noqa: E402


def wav(name, folder=os.path.join(WORK, 'songs')):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name + '.wav')
    audio.write_wav(path, np.full((44100, 2), 0.01 * (1 + len(name)), dtype=np.float32), 44100)
    return path


class Computer:
    """A library with its own copy of the sync folder, as Google Drive keeps one on every computer."""

    def __init__(self, name):
        self.folder = os.path.join(WORK, name, 'Tempo Library')
        self.lib = Library(os.path.join(WORK, name, 'library.sqlite'), SyncFolder(self.folder))

    def read(self):
        return self.lib.apply_remote(*self.lib.sync.changed())

    def upload(self, other):
        """The sync app brings this computer's files to the other one."""
        shutil.copytree(self.folder, other.folder, dirs_exist_ok=True, copy_function=shutil.copy)

    def song(self, uid):
        return next((s for s in self.lib.songs() if s['uid'] == uid), None)


def pair(n):
    a, b = Computer('mac%d' % n), Computer('windows%d' % n)
    uid = a.lib.get(a.lib.add_file(wav('Song %d' % n)))['uid']
    a.upload(b)
    b.read()
    a.read()
    return a, b, uid


def settled(a, b, uid):
    """Both computers read each other's files until nothing changes any more."""
    for _ in range(4):
        a.upload(b)
        b.read()
        b.upload(a)
        a.read()
    a.upload(b)
    assert not b.read() and not a.read(), 'the computers keep changing each other'
    x, y = a.song(uid), b.song(uid)
    for k in ('title', 'lyrics', 'leadsheet', 'sections', 'tags', 'bpm', 'play_count', 'last_played', 'favorite'):
        assert x[k] == y[k], (k, x[k], y[k])
    return x


# corrections on one computer, the same song only played on the other, whichever file arrives first
for n, first in ((1, 'mac'), (2, 'windows')):
    a, b, uid = pair(n)
    a.lib.update(a.song(uid)['id'], leadsheet='chords', lyrics='typed', tags='exam')
    time.sleep(0.01)
    b.lib.mark_played(b.song(uid)['id'])
    if first == 'windows':
        b.upload(a)  # replaces the file with the corrections
        a.read()
        assert a.song(uid)['leadsheet'] == 'chords', 'playing the song on another computer erased the corrections'
    s = settled(a, b, uid)
    assert (s['leadsheet'], s['lyrics'], s['tags'], s['play_count']) == ('chords', 'typed', 'exam', 1), s

# the same thing changed twice: the latest one; what Tempo finds by itself gives way to what was typed
a, b, uid = pair(3)
a.lib.update(a.song(uid)['id'], title='First', lyrics='typed', bpm=90.0)
time.sleep(0.01)
b.lib.update(b.song(uid)['id'], title='Second')
b.lib.update(b.song(uid)['id'], ('lyrics', 'bpm'), lyrics='found', bpm=180.0)
s = settled(a, b, uid)
assert (s['title'], s['lyrics'], s['bpm']) == ('Second', 'typed', 90.0), s

# emptying a field is a change too, and removing a song reaches the other computer
b.lib.update(b.song(uid)['id'], lyrics='')
assert settled(a, b, uid)['lyrics'] == ''
a.lib.remove([a.song(uid)['id']])
a.upload(b)
b.read()
assert a.song(uid) is None and b.song(uid) is None

# files from Tempo 1.15 and older have no times for every field
a, b, uid = pair(4)
name = os.path.join('data', 'songs', uid + '.json')
with open(os.path.join(b.folder, name), encoding='utf-8') as f:
    rec = json.load(f)
del rec['changed']
rec.update(notes='', lyrics='from 1.15', modified=time.time() + 1)
with open(os.path.join(b.folder, name), 'w', encoding='utf-8') as f:
    json.dump(rec, f)
b.upload(a)
a.read()
assert a.song(uid)['lyrics'] == 'from 1.15'

# a library made by 1.15 keeps its songs
old = os.path.join(WORK, 'old', 'library.sqlite')
lib = Library(old)
sid = lib.add_file(wav('Old'))
lib.db.executescript("DROP TRIGGER keep_last_removed; DROP TABLE last_removed; ALTER TABLE songs DROP COLUMN changed;")
lib.db.close()
lib = Library(old)
lib.update(sid, lyrics='kept')
assert lib.get(sid)['lyrics'] == 'kept' and json.loads(lib.get(sid)['changed'])['lyrics'] > 0

# the number of a removed song is not given to the next one
lib.remove([sid])
assert lib.add_file(wav('Next')) > sid

# two collections can't have the same name, and trying does not lock the library
one, two = lib.create_collection('Emma'), lib.create_collection('Oskar')
assert lib.rename_collection(two, 'Emma') is False and not lib.db.in_transaction
assert lib.rename_collection(two, 'Oskar B') and lib.rename_collection(two, 'Oskar B')
assert [c['name'] for c in lib.collections()] == ['Emma', 'Oskar B']

# many changes from two threads at once
sid = lib.add_file(wav('Busy'))


def many(field):
    mine = Library(old)
    for i in range(40):
        mine.update(sid, **{field: str(i)})


threads = [threading.Thread(target=many, args=(k,)) for k in ('tags', 'notes')]
for x in threads:
    x.start()
for x in threads:
    x.join()
s = lib.get(sid)
assert s['tags'] == s['notes'] == '39' and {'tags', 'notes'} <= set(json.loads(s['changed'])), s
print('library and sync: all right')

# ---------------------------------------------------------------- the window
os.environ['HOME'] = os.path.join(WORK, 'home')  # a library of its own
from PySide6.QtCore import QStandardPaths  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

QStandardPaths.setTestModeEnabled(True)
sys.excepthook = lambda *e: (sys.__excepthook__(*e), os._exit(1))  # also errors inside Qt's own calls


class _Stream:
    latency = 0.0
    active = True

    def __init__(self, **k):
        pass

    start = stop = close = abort = lambda self: None


_sd = types.ModuleType('sounddevice')
_sd.query_devices = lambda kind=None: {'default_samplerate': 44100.0}
_sd.OutputStream = _Stream
sys.modules['sounddevice'] = _sd

from tempo import app as tapp  # noqa: E402

QApplication.setApplicationName('Tempo')
qa = QApplication([])
go = threading.Event()


def search(query, title='', artist='', duration=None):
    go.wait(20)
    return [{'trackName': title, 'plainLyrics': 'words of ' + title}]


tapp.lyrics.search = search
tapp.updater.find_update = lambda: {'tag_name': 'v0'}
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
told = []
QMessageBox.information = staticmethod(lambda *a, **k: told.append(a[2]))
w = tapp.MainWindow()
w.analyzer.add = lambda *a, **k: None
w.show()
w.ly_btn.setChecked(True)


def until(ready, seconds=20):
    end = time.time() + seconds
    while not ready():
        assert time.time() < end, 'took too long'
        qa.processEvents()
        time.sleep(0.005)


def wait(seconds):
    end = time.time() + seconds
    until(lambda: time.time() > end)


def open_song(sid):
    w.open_song(sid, autoplay=False)
    until(lambda: w.song and w.song['id'] == sid)


def words():
    return [w.ly_list.item(i).text() for i in range(w.ly_list.count())]


one, two, three = (w.lib.add_file(wav(n)) for n in ('One', 'Two', 'Three'))
typed = json.dumps({'plainLyrics': 'my own words'})
w.lib.update(two, lyrics=typed)
open_song(one)
open_song(two)  # while the lyrics of One are still being looked for
go.set()
wait(0.5)
assert w.lib.get(two)['lyrics'] == typed and words() == ['my own words'], 'the lyrics of another song were saved'
open_song(one)
until(lambda: words() == ['words of One'])
assert 'words of One' in w.lib.get(one)['lyrics']

w.open_lead_sheet()
w._save_sections([{'t': 0, 'name': 'Verse 1'}])
w.remove_songs([one])
assert w.song is None and not words() and not w.wave.sections and not w.player.duration
w.toggle()  # Space opens the first song in the list when none is open
until(lambda: w.song is not None)
w.remove_songs([three])
new = w.lib.add_file(wav('New'))
assert new > three
open_song(new)
assert not w.wave.sections and not w.lib.get(new)['sections']
w.open_song(two)
w.remove_songs([two])  # while it loads
wait(0.5)
assert w.song is None and w.title_lbl.text() == 'No song loaded'

a, b = w.lib.create_collection('A'), w.lib.create_collection('B')
tapp.QInputDialog.getText = staticmethod(lambda *x, **k: ('A', True))
w._rename_collection(b, 'B')
assert len(told) == 1 and w.lib.add_file(wav('After'))
w.close()
shutil.rmtree(WORK, ignore_errors=True)
print('lyrics, removed songs and collections: all right')
sys.stdout.flush()
os._exit(0)
