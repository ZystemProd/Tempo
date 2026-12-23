"""Song library stored in SQLite: songs, collections, tags and per-song data.

With a SyncFolder attached, every change is also written to the sync folder, and
apply_remote() merges changes made on other computers (see sync.py).
"""
import errno
import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager

from .audio import AUDIO_EXTS, is_audio, read_tags
from .sync import SONG_FIELDS, new_uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs(
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE NOT NULL,
  title TEXT, artist TEXT, album TEXT,
  duration REAL,
  added REAL, last_played REAL, play_count INTEGER DEFAULT 0,
  favorite INTEGER DEFAULT 0,
  bpm REAL, key TEXT, tags TEXT DEFAULT '', notes TEXT DEFAULT '',
  speed REAL DEFAULT 1.0, semis REAL DEFAULT 0.0,
  loops TEXT DEFAULT '{}',
  stems TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS collections(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, created REAL
);
CREATE TABLE IF NOT EXISTS ignored(
  rel TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS collection_songs(
  collection_id INTEGER, song_id INTEGER, pos REAL,
  PRIMARY KEY(collection_id, song_id)
);
CREATE TABLE IF NOT EXISTS last_removed(
  one INTEGER PRIMARY KEY, id INTEGER  -- highest id of a removed song: ids are never used again
);
CREATE TRIGGER IF NOT EXISTS keep_last_removed AFTER DELETE ON songs BEGIN
  INSERT OR REPLACE INTO last_removed VALUES(1, max(old.id, coalesce((SELECT id FROM last_removed), 0)));
END;
"""

EDITABLE = {'title', 'artist', 'album', 'duration', 'favorite', 'bpm', 'key', 'tags', 'notes',
            'speed', 'semis', 'loops', 'stems', 'lyrics', 'analysis', 'sections', 'leadsheet', 'last_played', 'play_count', 'path'}


def field_times(row):
    """When each field of a song (a row of the library or a record from the sync folder) last changed:
    {field: time, '': time of the fields that are not named}."""
    d = row['changed'] if 'changed' in row.keys() else None
    if isinstance(d, str):
        try:
            d = json.loads(d or '{}')
        except ValueError:
            d = None
    if d and isinstance(d, dict):
        return d
    return {'': row['modified'] if 'modified' in row.keys() and row['modified'] else 0}  # from an older Tempo


def time_of(times, field):
    return times.get(field, times.get('', 0))


NUMBERS = {'modified', 'duration', 'favorite', 'bpm', 'added', 'last_played', 'play_count'}


def check_record(rec):
    """Raise ValueError when a record from the sync folder is damaged: it would also damage the library."""
    times = rec.get('changed')
    values = [(rec.get(k), (int, float) if k in NUMBERS else str)
              for k in ('uid', 'modified', 'name', 'rel_path', 'abs_path', *SONG_FIELDS)]
    values += [(times, dict), (rec.get('songs'), list)]
    values += [(t, (int, float)) for t in (times.values() if isinstance(times, dict) else ())]
    values += [(u, str) for u in (rec.get('songs') or ())]
    for value, kind in values:
        if value is not None and not isinstance(value, kind):
            raise ValueError('damaged record')


class Library:
    def __init__(self, db_path, sync=None):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db = sqlite3.connect(db_path, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute('PRAGMA table_info(songs)')}
        for col, decl in (('lyrics', "TEXT DEFAULT ''"), ('analysis', "TEXT DEFAULT ''"),
                          ('uid', 'TEXT'), ('modified', 'REAL DEFAULT 0'), ('sections', "TEXT DEFAULT ''"),
                          ('leadsheet', "TEXT DEFAULT ''"), ('changed', "TEXT DEFAULT ''")):
            if col not in cols:
                self.db.execute('ALTER TABLE songs ADD COLUMN %s %s' % (col, decl))
        ccols = {r[1] for r in self.db.execute('PRAGMA table_info(collections)')}
        for col, decl in (('uid', 'TEXT'), ('modified', 'REAL DEFAULT 0')):
            if col not in ccols:
                self.db.execute('ALTER TABLE collections ADD COLUMN %s %s' % (col, decl))
        for table in ('songs', 'collections'):
            for (rid,) in self.db.execute('SELECT id FROM %s WHERE uid IS NULL' % table).fetchall():
                self.db.execute('UPDATE %s SET uid=? WHERE id=?' % table, (new_uid(), rid))
        self.db.commit()
        self.sync = sync
        self.damaged = 0  # see apply_remote()

    @contextmanager
    def _writing(self):
        """Read and change the library as one step: other threads wait, and an error undoes all of it."""
        if not self.db.in_transaction:
            self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _new_id(self):
        return self.db.execute('SELECT 1 + max(coalesce((SELECT max(id) FROM songs), 0), '
                               'coalesce((SELECT id FROM last_removed), 0))').fetchone()[0]

    # ---------- sync helpers ----------
    def _export_song(self, sid):
        if self.sync:
            with self.sync.writing:  # so that another thread can't write an older version after this one
                row = self.get(sid)
                if row:
                    try:
                        self.sync.write_song(dict(row, changed=field_times(row)))
                    except OSError:
                        pass

    def _export_collection(self, cid):
        if not self.sync:
            return
        c = self.db.execute('SELECT * FROM collections WHERE id=?', (cid,)).fetchone()
        if not c:
            return
        uids = [r[0] for r in self.db.execute(
            'SELECT s.uid FROM collection_songs cs JOIN songs s ON s.id=cs.song_id '
            'WHERE cs.collection_id=? ORDER BY cs.pos', (cid,))]
        try:
            self.sync.write_collection(c['uid'], c['name'], uids, c['modified'] or 0)
        except OSError:
            pass

    def _touch_collection(self, cid):
        self.db.execute('UPDATE collections SET modified=? WHERE id=?', (time.time(), cid))
        self.db.commit()
        self._export_collection(cid)

    # ---------- songs ----------
    def add_file(self, path, sub=''):
        path = os.path.abspath(path)
        if not is_audio(path) or not os.path.isfile(path):
            return None
        if self.sync and not self.sync.contains(path):
            row = self.db.execute('SELECT id FROM songs WHERE path=?', (path,)).fetchone()
            if row:
                return row['id']
            path = self.sync.copy_in(path, sub)
        row = self.db.execute('SELECT id FROM songs WHERE path=?', (path,)).fetchone()
        if row:
            return row['id']
        t = read_tags(path)
        now = time.time()
        with self._writing():
            if self.sync and self.sync.rel(path):
                self.db.execute('DELETE FROM ignored WHERE rel=?', (self.sync.rel(path),))
            row = self.db.execute('SELECT id FROM songs WHERE path=?', (path,)).fetchone()
            if row:  # added by another thread in the meantime
                return row['id']
            sid = self._new_id()
            self.db.execute('INSERT INTO songs(id,path,title,artist,album,duration,added,uid,modified,changed) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?)',
                            (sid, path, t['title'], t['artist'], t['album'], t['duration'], now, new_uid(), now,
                             json.dumps({'': now})))
        self._export_song(sid)
        return sid

    def add_paths(self, paths, progress=None):
        """Add files and folders (folders are scanned recursively). Returns (list of song ids, what could not be
        added as a list of (name, error)).
        With sync on, files from outside the sync folder are copied into it (keeping folder names)."""
        files, failed = [], []
        for p in paths:
            if os.path.isdir(p):
                base = os.path.dirname(os.path.abspath(p))
                for root, dirs, names in os.walk(p, onerror=lambda e: failed.append((e.filename, e))):
                    dirs[:] = [d for d in dirs if not d.startswith('.')]
                    sub = os.path.relpath(root, base)
                    files += [(os.path.join(root, n), sub) for n in sorted(names)
                              if is_audio(n) and not n.startswith('._')]
            elif is_audio(p):
                files.append((p, ''))
        ids = []
        for i, (f, sub) in enumerate(files):
            try:
                sid = self.add_file(f, sub)
                if not sid:
                    raise FileNotFoundError(errno.ENOENT, 'the file was not found')
                ids.append(sid)
            except OSError as e:  # the others can still be added
                failed.append((f, e))
            except sqlite3.Error as e:  # the library itself: the others would fail too
                failed += [(rest, e) for rest, _ in files[i:]]
                break
            if progress:
                progress(i + 1, len(files))
        return ids, failed

    def get(self, sid):
        r = self.db.execute('SELECT * FROM songs WHERE id=?', (sid,)).fetchone()
        return dict(r) if r else None

    def update(self, sid, auto=(), **fields):
        """auto: the names of fields Tempo filled in by itself. Between computers these give way to
        what the user typed."""
        with self._writing():
            row = self.get(sid)
            fields = {k: v for k, v in fields.items() if k in EDITABLE and row and row[k] != v}
            if not fields:
                return
            now, times = time.time(), field_times(row)
            times.update({k: time_of(times, k) + 0.001 if k in auto else now for k in fields if k in SONG_FIELDS})
            fields.update(modified=now, changed=json.dumps(times))
            cols = ', '.join('%s=?' % k for k in fields)
            self.db.execute('UPDATE songs SET %s WHERE id=?' % cols, list(fields.values()) + [sid])
        self._export_song(sid)

    def mark_played(self, sid):
        row = self.get(sid)
        if row:
            self.update(sid, last_played=time.time(), play_count=(row['play_count'] or 0) + 1)

    def remove(self, sids):
        touched = set()
        for sid in sids:
            row = self.get(sid)
            touched.update(r[0] for r in self.db.execute(
                'SELECT collection_id FROM collection_songs WHERE song_id=?', (sid,)))
            self.db.execute('DELETE FROM songs WHERE id=?', (sid,))
            self.db.execute('DELETE FROM collection_songs WHERE song_id=?', (sid,))
            if row and self.sync:
                rel = self.sync.rel(row['path'])
                if rel:  # the file stays in the sync folder: don't pick it up again
                    self.db.execute('INSERT OR IGNORE INTO ignored VALUES(?)', (rel,))
                try:
                    self.sync.delete_song(row['uid'], time.time(), rel)
                except OSError:
                    pass
        self.db.commit()
        for cid in touched:
            self._touch_collection(cid)

    def songs(self, view='all', search=''):
        """view: 'all' | 'favorites' | 'recent' | 'collection:<id>'"""
        q = 'SELECT s.* FROM songs s'
        args = []
        where = []
        order = 's.title COLLATE NOCASE'
        if view == 'favorites':
            where.append('s.favorite=1')
        elif view == 'recent':
            where.append('s.last_played IS NOT NULL')
            order = 's.last_played DESC'
        elif view.startswith('collection:'):
            q += ' JOIN collection_songs c ON c.song_id=s.id'
            where.append('c.collection_id=?')
            args.append(int(view.split(':', 1)[1]))
            order = 'c.pos'
        for word in search.split():
            like = '%' + word + '%'
            where.append('(s.title LIKE ? OR s.artist LIKE ? OR s.album LIKE ? OR s.tags LIKE ? OR s.key LIKE ?)')
            args += [like] * 5
        if where:
            q += ' WHERE ' + ' AND '.join(where)
        q += ' ORDER BY ' + order
        if view == 'recent':
            q += ' LIMIT 50'
        return [dict(r) for r in self.db.execute(q, args)]

    def all_tags(self):
        tags = set()
        for (t,) in self.db.execute("SELECT tags FROM songs WHERE tags<>''"):
            tags.update(x.strip() for x in t.split(',') if x.strip())
        return sorted(tags, key=str.lower)

    # ---------- per-song practice state ----------
    def loops(self, sid):
        s = self.get(sid)
        try:
            d = json.loads(s['loops'] or '{}') if s else {}
        except ValueError:
            d = {}
        if isinstance(d, list):
            d = {'saved': d}
        d.setdefault('saved', [])
        d.setdefault('current', None)
        return d

    def set_loops(self, sid, data):
        self.update(sid, loops=json.dumps(data))

    # ---------- collections ----------
    def collections(self):
        return [dict(r) for r in self.db.execute(
            'SELECT c.id, c.name, COUNT(cs.song_id) AS n FROM collections c '
            'LEFT JOIN collection_songs cs ON cs.collection_id=c.id GROUP BY c.id ORDER BY c.name COLLATE NOCASE')]

    def create_collection(self, name):
        name = name.strip()
        if not name:
            return None
        now = time.time()
        cur = self.db.execute('INSERT OR IGNORE INTO collections(name, created, uid, modified) VALUES(?,?,?,?)',
                              (name, now, new_uid(), now))
        self.db.commit()
        cid = self.db.execute('SELECT id FROM collections WHERE name=?', (name,)).fetchone()['id']
        if cur.rowcount:
            self._export_collection(cid)
        return cid

    def rename_collection(self, cid, name):
        """Returns False when another collection already has this name."""
        name = name.strip()
        if self._free_name(name, cid) != name:
            return False
        with self._writing():
            self.db.execute('UPDATE collections SET name=? WHERE id=?', (name, cid))
        self._touch_collection(cid)
        return True

    def delete_collection(self, cid):
        c = self.db.execute('SELECT uid FROM collections WHERE id=?', (cid,)).fetchone()
        self.db.execute('DELETE FROM collections WHERE id=?', (cid,))
        self.db.execute('DELETE FROM collection_songs WHERE collection_id=?', (cid,))
        self.db.commit()
        if c and self.sync:
            try:
                self.sync.delete_collection(c['uid'], time.time())
            except OSError:
                pass

    def add_to_collection(self, cid, sids):
        mx = self.db.execute('SELECT COALESCE(MAX(pos),0) FROM collection_songs WHERE collection_id=?', (cid,)).fetchone()[0]
        for i, sid in enumerate(sids):
            self.db.execute('INSERT OR IGNORE INTO collection_songs VALUES(?,?,?)', (cid, sid, mx + i + 1))
        self._touch_collection(cid)

    def remove_from_collection(self, cid, sids):
        for sid in sids:
            self.db.execute('DELETE FROM collection_songs WHERE collection_id=? AND song_id=?', (cid, sid))
        self._touch_collection(cid)

    def move_in_collection(self, cid, sid, delta):
        rows = [r[0] for r in self.db.execute('SELECT song_id FROM collection_songs WHERE collection_id=? ORDER BY pos', (cid,))]
        if sid not in rows:
            return
        i = rows.index(sid)
        j = max(0, min(len(rows) - 1, i + delta))
        rows.insert(j, rows.pop(i))
        for k, s in enumerate(rows):
            self.db.execute('UPDATE collection_songs SET pos=? WHERE collection_id=? AND song_id=?', (k, cid, s))
        self._touch_collection(cid)

    # ---------- sync: merging changes from other computers ----------
    def apply_remote(self, songs, collections):
        """Merge records read from the sync folder. The newest change of every field wins, so playing a song
        here never undoes a correction made on another computer. Returns the number of changes.
        Damaged records are left out until their file changes; their number is in self.damaged."""
        n = self.damaged = 0
        try:
            for recs, merge, export in ((songs, self._merge_song, self._export_song),
                                        (collections, self._merge_collection, self._export_collection)):
                for rec in recs:
                    try:
                        check_record(rec)
                        with self._writing():
                            changed, ours = merge(rec)
                    except (sqlite3.OperationalError, OSError):
                        raise
                    except Exception:  # the others must still get through
                        self.damaged += 1
                        continue
                    n += changed
                    if ours:  # not while the library is locked: the sync folder can be slow
                        export(ours)
        except Exception:  # the library is busy or the disk is full: read everything again next time
            self.sync.forget_all()
            raise
        return n

    def _merge_collection(self, rec):
        """Merge one collection record. Returns (whether something changed here, the id of the collection when this
        computer has a newer version, else None)."""
        uid, mod = rec['uid'], rec.get('modified') or 0
        row = self.db.execute('SELECT * FROM collections WHERE uid=?', (uid,)).fetchone()
        if rec.get('deleted'):
            if row and (row['modified'] or 0) <= mod:
                self.db.execute('DELETE FROM collection_songs WHERE collection_id=?', (row['id'],))
                self.db.execute('DELETE FROM collections WHERE id=?', (row['id'],))
                return True, None
            return False, None
        name = (rec.get('name') or 'Collection').strip()
        if row is None:
            same = self.db.execute('SELECT * FROM collections WHERE name=?', (name,)).fetchone()
            if same:  # same name made on both computers: merge into one
                self.db.execute('UPDATE collections SET uid=? WHERE id=?', (uid, same['id']))
                row = self.db.execute('SELECT * FROM collections WHERE id=?', (same['id'],)).fetchone()
                mine = [r[0] for r in self.db.execute(
                    'SELECT s.uid FROM collection_songs cs JOIN songs s ON s.id=cs.song_id '
                    'WHERE cs.collection_id=? ORDER BY cs.pos', (row['id'],))]
                rec = dict(rec, songs=list(rec.get('songs') or []) + [u for u in mine if u not in (rec.get('songs') or [])])
                mod = max(mod, row['modified'] or 0) + 0.001  # the merge is a new change
            else:
                self.db.execute('INSERT INTO collections(name, created, uid, modified) VALUES(?,?,?,?)',
                                (self._free_name(name), time.time(), uid, mod))
                row = self.db.execute('SELECT * FROM collections WHERE uid=?', (uid,)).fetchone()
        elif (row['modified'] or 0) > mod:  # ours is newer (equal: apply again, e.g. a song arrived late)
            return False, row['id']
        cid = row['id']
        if row['name'] != name:
            self.db.execute('UPDATE collections SET name=? WHERE id=?', (self._free_name(name, cid), cid))
        self.db.execute('DELETE FROM collection_songs WHERE collection_id=?', (cid,))
        for pos, su in enumerate(rec.get('songs') or []):
            srow = self.db.execute('SELECT id FROM songs WHERE uid=?', (su,)).fetchone()
            if srow:
                self.db.execute('INSERT OR IGNORE INTO collection_songs VALUES(?,?,?)', (cid, srow['id'], pos))
            else:  # a song has not arrived yet: read this collection again next time
                self.sync.forget_collection(uid)
        self.db.execute('UPDATE collections SET modified=? WHERE id=?', (mod, cid))
        return True, cid if mod > (rec.get('modified') or 0) else None

    def _merge_song(self, rec):
        """Merge one song record, field by field. Returns (whether something changed here, the id of the song
        when the folder lacks something this computer has, else None)."""
        uid, mod = rec['uid'], rec.get('modified') or 0
        row = self.db.execute('SELECT * FROM songs WHERE uid=?', (uid,)).fetchone()
        if rec.get('deleted'):
            if rec.get('rel_path'):
                self.db.execute('INSERT OR IGNORE INTO ignored VALUES(?)', (rec['rel_path'],))
            if row and (row['modified'] or 0) <= mod:
                self.db.execute('DELETE FROM collection_songs WHERE song_id=?', (row['id'],))
                self.db.execute('DELETE FROM songs WHERE id=?', (row['id'],))
                return True, None
            return False, None
        path = self.sync.abs(rec['rel_path']) if rec.get('rel_path') else rec.get('abs_path')
        if not path:
            return False, None
        same = None
        if row is None:
            same = self.db.execute('SELECT * FROM songs WHERE path=?', (path,)).fetchone()
            if not same:
                vals = {k: rec.get(k) for k in SONG_FIELDS}
                vals.update(id=self._new_id(), path=path, uid=uid, modified=mod, changed=json.dumps(field_times(rec)))
                vals['play_count'] = vals['play_count'] or 0
                vals['favorite'] = vals['favorite'] or 0
                self.db.execute('INSERT INTO songs(%s) VALUES(%s)' % (', '.join(vals), ','.join('?' * len(vals))),
                                list(vals.values()))
                return True, None
            # the same file was added on both computers: keep one identity
            self.db.execute('UPDATE songs SET uid=? WHERE id=?', (uid, same['id']))
            row = same
        mine, theirs = field_times(row), field_times(rec)
        vals, times, ours = {}, {}, False
        for k in SONG_FIELDS:
            here, there = time_of(mine, k), time_of(theirs, k)
            if k not in rec:  # an older Tempo doesn't know this field: keep ours
                there = -1
            elif same and bool(row[k]) != bool(rec[k]):  # first meeting: something wins over nothing
                here, there = (max(here, there), -1) if row[k] else (-1, max(here, there))
            times[k] = max(here, there)
            if there > here:
                vals[k] = rec[k]
            elif here > there and k in rec:
                ours = True
        for k in ('play_count', 'favorite'):
            if k in vals:
                vals[k] = vals[k] or 0
        old = row['modified'] or 0
        if mod > old and path != row['path'] and not self.db.execute(
                'SELECT id FROM songs WHERE path=? AND id<>?', (path, row['id'])).fetchone():
            vals['path'] = path
        if not vals and not ours and mod == old:
            return False, None
        # a merge is a new change, so that Tempo 1.15 and older, which compare whole songs, take it too
        new = max(mod, old) + (0.001 if ours else 0)
        self.db.execute('UPDATE songs SET %s WHERE id=?' % ', '.join('%s=?' % k for k in [*vals, 'modified', 'changed']),
                        [*vals.values(), new, json.dumps(times), row['id']])
        return bool(vals), row['id'] if ours else None

    def scan_new(self, settle=5.0):
        """Add audio files that appeared in the sync folder's Songs/ (dropped in with Explorer or Finder).
        Skips files removed from the library on purpose and files still being copied."""
        sync = self.sync
        known = {r[0] for r in self.db.execute('SELECT path FROM songs')}
        ignored = {r[0] for r in self.db.execute('SELECT rel FROM ignored')}
        now = time.time()
        added = 0
        for root, dirs, names in os.walk(sync.songs_dir):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for name in names:
                if name.startswith(('.', '~')) or os.path.splitext(name)[1].lower() not in AUDIO_EXTS:
                    continue
                path = os.path.join(root, name)
                if path in known:
                    continue
                rel = sync.rel(path)
                if not rel or rel in ignored:
                    continue
                try:
                    if now - os.path.getmtime(path) < settle or os.path.getsize(path) == 0:
                        continue  # still being copied or downloaded
                except OSError:
                    continue
                try:
                    added += bool(self.add_file(path))
                except OSError:
                    continue  # can't be read now: try again next time
        return added

    def _free_name(self, name, cid=None):
        cand, k = name, 2
        while True:
            r = self.db.execute('SELECT id FROM collections WHERE name=?', (cand,)).fetchone()
            if not r or r['id'] == cid:
                return cand
            cand = '%s (%d)' % (name, k)
            k += 1

    def to_copy(self):
        """Songs whose files are outside the sync folder: (count, total bytes)."""
        n = size = 0
        for r in self.db.execute('SELECT path FROM songs'):
            if not self.sync.contains(r[0]) and os.path.isfile(r[0]):
                n += 1
                size += os.path.getsize(r[0])
        return n, size

    def join(self, old_stems_dir, progress=None):
        """Start syncing: merge what is already in the folder, then copy this computer's songs and
        separated instruments in and write all records. old_stems_dir(row) -> local stems folder."""
        sync = self.sync
        self.apply_remote(*sync.changed(everything=True))
        rows = [dict(r) for r in self.db.execute('SELECT * FROM songs')]
        for i, row in enumerate(rows):
            if progress:
                progress(i, len(rows), row['title'] or os.path.basename(row['path']))
            if not sync.contains(row['path']) and os.path.isfile(row['path']):
                new = sync.copy_in(row['path'])
                taken = self.db.execute('SELECT id FROM songs WHERE path=? AND id<>?', (new, row['id'])).fetchone()
                if taken:  # the same file is already in the library through the folder
                    continue
                self.db.execute('UPDATE songs SET path=? WHERE id=?', (new, row['id']))
                self.db.commit()
            src = old_stems_dir(row)
            dst = sync.stems_dir(row['uid'])
            if src and os.path.isdir(src) and not os.path.isdir(dst) and os.listdir(src):
                shutil.copytree(src, dst)
            self._export_song(row['id'])
        for c in self.db.execute('SELECT id FROM collections').fetchall():
            self._export_collection(c[0])
        if progress:
            progress(len(rows), len(rows), '')
