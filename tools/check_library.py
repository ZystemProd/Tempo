"""Checks that work is never lost or mixed up: syncing between two computers, lyrics, removed songs and
collections. Part of check.py; also runs on its own. No sound card or screen needed."""
import errno
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time

WORK = tempfile.mkdtemp()

import numpy as np  # noqa: E402

import sandbox  # noqa: E402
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

# a damaged file from the other computer doesn't hold up the rest, and is read again once it is whole
a, b, _ = pair(5)
uids = [a.lib.get(a.lib.add_file(wav('Part %d' % i)))['uid'] for i in range(3)]
cols = [a.lib.create_collection(name) for name in ('Mon', 'Tue')]
for cid in cols:
    a.lib.add_to_collection(cid, [a.song(u)['id'] for u in uids])
a.upload(b)
songs, lists = b.lib.sync.changed()
whole = sorted((r for r in songs if r['uid'] in uids), key=lambda r: uids.index(r['uid']))
for damage in ({'title': {'x': 1}}, {'modified': 'soon'}, {'rel_path': 5}, {'changed': {'title': 'x'}}, {'uid': ['x']}):
    assert b.lib.apply_remote([dict(whole[0], **damage)], [dict(lists[0], songs=5)]) == 0 and b.lib.damaged == 2, damage
    assert b.song(uids[0]) is None and not b.lib.db.in_transaction
assert b.lib.apply_remote([dict(whole[0], title=[]), *whole[1:]], [dict(lists[0], name=1), lists[1]]) == 3
assert [b.song(u) is not None for u in uids] == [False, True, True] and len(b.lib.collections()) == 1
assert b.lib.apply_remote(whole[:1], lists) == 3 and b.lib.damaged == 0
assert len(b.lib.collections()) == 2 and len(b.lib.songs('collection:%d' % b.lib.collections()[0]['id'])) == 3

# while the library can't be written, nothing counts as read
a.lib.update(a.song(uids[0])['id'], title='Later')
a.upload(b)
busy = sqlite3.connect(os.path.join(WORK, 'windows5', 'library.sqlite'))
busy.execute('BEGIN IMMEDIATE')
b.lib.db.execute('PRAGMA busy_timeout=50')
try:
    b.read()
    raise SystemExit('changed a library that was locked')
except sqlite3.OperationalError:
    busy.rollback()
b.read()
assert b.song(uids[0])['title'] == 'Later'

# songs that can't be added: the others are, nothing half copied stays, and the reasons come back
real = shutil.copy2


def full(src, dst, **k):
    if 'Bad' in src:
        with open(dst, 'wb') as f:
            f.write(b'half')
        raise OSError(errno.ENOSPC, 'No space left on device')
    return real(src, dst, **k)


shutil.copy2 = full
ids, failed = a.lib.add_paths([wav('Bad'), wav('Good'), os.path.join(WORK, 'gone.wav')])
shutil.copy2 = real
assert len(ids) == 1 and [os.path.basename(p) for p, _ in failed] == ['Bad.wav', 'gone.wav'], failed
assert sorted(n for n in os.listdir(a.lib.sync.songs_dir) if 'Bad' in n or n.startswith('.')) == []
assert len(a.lib.add_paths([wav('Bad')])[0]) == 1  # once there is room again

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
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

sys.excepthook = lambda *e: (sys.__excepthook__(*e), os._exit(1))  # also errors inside Qt's own calls


from tempo import app as tapp, lyrics  # noqa: E402

sandbox.separate(tapp, os.path.join(WORK, 'window'))

QApplication.setApplicationName('Tempo')
qa = QApplication([])
go = threading.Event()


def search(query, title='', artist='', duration=None):
    go.wait(20)
    return [{'trackName': title, 'plainLyrics': 'words of ' + title}]


lyrics.search = search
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

# the window says so when songs can't be added, whatever goes wrong
warned = []
QMessageBox.warning = staticmethod(lambda *x, **k: warned.append(x[2]))
w._add_paths([wav('Here'), os.path.join(WORK, 'not there.wav')])
until(lambda: warned)
assert 'not there.wav' in warned[0] and 'Here' not in warned[0], warned
assert 'Here' in [s['title'] for s in w.lib.songs()]
Library.add_paths = lambda *x: 1 / 0
w._add_paths([wav('Broken')])
until(lambda: len(warned) == 2)
assert 'division' in warned[1], warned
w._sync_busy = True
w._on_synced(0, 2, '')
assert '2 files' in w.statusBar().currentMessage() and not w._sync_busy
w.close()
shutil.rmtree(WORK, ignore_errors=True)
print('lyrics, removed songs and collections: all right')
sys.stdout.flush()
os._exit(0)
