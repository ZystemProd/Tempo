"""The lyrics beside the song: finding, showing, timing and pasting them."""
import bisect
import json
import threading

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
                               QVBoxLayout, QWidget)

from . import lyrics
from .look import INK, SOFT, fmt


class LyricsPart:
    """Part of the main window (see MainWindow in app.py)."""

    def _build_lyrics(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        r = QHBoxLayout()
        self.ly_query = QLineEdit()
        self.ly_query.setPlaceholderText('Song title and artist')
        self.ly_query.returnPressed.connect(lambda: self.search_lyrics(manual=True))
        r.addWidget(self.ly_query, 1)
        r.addWidget(QPushButton('Search', clicked=lambda: self.search_lyrics(manual=True)))
        v.addLayout(r)
        self.ly_pick = QComboBox()
        self.ly_pick.setToolTip('Other versions found')
        self.ly_pick.activated.connect(self._show_lyrics_result)
        self.ly_pick.hide()
        v.addWidget(self.ly_pick)
        self.ly_list = QListWidget(objectName='lyrics')
        self.ly_list.setWordWrap(True)
        self.ly_list.setFocusPolicy(Qt.NoFocus)
        self.ly_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.ly_list.itemClicked.connect(self._lyric_clicked)
        v.addWidget(self.ly_list, 1)
        self.ly_status = QLabel('Open a song to see its lyrics.', objectName='soft')
        self.ly_status.setWordWrap(True)
        v.addWidget(self.ly_status)
        t = QHBoxLayout()
        self.ly_timing_lbl = QLabel('Timing')
        t.addWidget(self.ly_timing_lbl)
        self.ly_earlier = QPushButton('Earlier', clicked=lambda: self._nudge_lyrics(-0.25))
        self.ly_earlier.setToolTip('Highlight lines a quarter second sooner')
        self.ly_later = QPushButton('Later', clicked=lambda: self._nudge_lyrics(0.25))
        self.ly_later.setToolTip('Highlight lines a quarter second later')
        self.ly_off_lbl = QLabel('0.0 s')
        self.ly_off_lbl.setMinimumWidth(48)
        self.ly_off_lbl.setAlignment(Qt.AlignCenter)
        self.ly_sync = QPushButton('Sync', checkable=True)
        self.ly_sync.setToolTip('Click Sync, then click the line that is being sung right now. '
                                'Everything lines up from there.')
        self.ly_sync.toggled.connect(self._sync_mode)
        for x in (self.ly_earlier, self.ly_off_lbl, self.ly_later, self.ly_sync):
            t.addWidget(x)
        t.addStretch(1)
        v.addLayout(t)
        self.ly_timing = [self.ly_timing_lbl, self.ly_earlier, self.ly_later, self.ly_sync, self.ly_off_lbl]
        for x in self.ly_timing:
            x.hide()
        b = QHBoxLayout()
        self.ly_follow = QCheckBox('Auto-scroll')
        self.ly_follow.setToolTip('Keep the current line in view')
        self.ly_follow.setChecked(True)
        b.addWidget(self.ly_follow)
        b.addStretch(1)
        b.addWidget(QPushButton('Paste lyrics…', clicked=self._paste_lyrics))
        v.addLayout(b)
        return w

    def _toggle_lyrics(self, on):
        self.ly_panel.setVisible(on)
        self.settings.setValue('lyrics', 'true' if on else 'false')
        if on and self.song and self.ly_song != self.song['id']:
            self._lyrics_for_song()

    def _lyrics_for_song(self):
        s = self.song
        if not s:
            return
        self.ly_song = s['id']
        self.ly_token += 1  # a search that is still going on was for another song
        self.ly_pick.hide()
        self.ly_query.setText(' '.join(x for x in (s['title'], s['artist']) if x))
        cached = s.get('lyrics') or ''
        if cached:
            try:
                rec = json.loads(cached)
                self._show_lyrics(*lyrics.parse(rec), rec)
                return
            except ValueError:
                pass
        self._show_lyrics([], False, None)
        if self.ly_panel.isVisible():
            self.search_lyrics()

    def search_lyrics(self, manual=False):
        q = self.ly_query.text().strip()
        if not q:
            return
        s = self.song or {}
        title, artist = ('', '') if manual else (s.get('title') or '', s.get('artist') or '')
        dur = s.get('duration')
        self.ly_token += 1
        tok = self.ly_token
        self._ly_auto = not manual
        self.ly_status.setText('Searching for lyrics…')

        def work():
            try:
                self.bus.lyrics.emit(tok, lyrics.search(q, title, artist, dur), '')
            except Exception as e:
                self.bus.lyrics.emit(tok, [], str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_lyrics(self, tok, results, err):
        if tok != self.ly_token:
            return
        self.ly_results = results
        if err:
            self.ly_status.setText('Could not reach the lyrics service. Check your internet connection. (%s)' % err)
            return
        if not results:
            self._show_lyrics([], False, None)
            self.ly_status.setText('No lyrics found. Try other words in the search box, or paste them yourself.')
            return
        self.ly_pick.clear()
        for r in results:
            tag = 'synced' if r.get('syncedLyrics') else ('instrumental' if r.get('instrumental') else 'text only')
            self.ly_pick.addItem('%s – %s  (%s, %s)' % (r.get('trackName') or '?', r.get('artistName') or '?',
                                                        fmt(r.get('duration') or 0), tag))
        self.ly_pick.setVisible(len(results) > 1)
        self.ly_pick.setCurrentIndex(0)
        self._show_lyrics_result(0, auto=self._ly_auto)

    def _show_lyrics_result(self, i, auto=False):
        if not (0 <= i < len(self.ly_results)):
            return
        now = self.lib.get(self.song['id']) if auto and self.song else None
        if now and now['lyrics']:  # came in from another computer during the search
            self.song = now
            self._lyrics_for_song()
            return
        r = self.ly_results[i]
        rec = {k: r.get(k) for k in ('trackName', 'artistName', 'plainLyrics', 'syncedLyrics', 'instrumental')}
        rec['offset'] = 0.0
        self._cache_lyrics(rec, auto)
        self._show_lyrics(*lyrics.parse(rec), rec)

    def _cache_lyrics(self, rec, auto=False):
        if self.song:
            data = json.dumps(rec)
            self.lib.update(self.song['id'], ('lyrics',) if auto else (), lyrics=data)
            self.song['lyrics'] = data

    def _show_lyrics(self, lines, synced, rec):
        self.ly_list.clear()
        self.ly_rec = rec
        self.ly_lines, self.ly_synced, self.ly_cur = lines, synced, -1
        try:
            off = float((rec or {}).get('offset') or 0.0)
        except (TypeError, ValueError):
            off = 0.0
        self.ly_offset = off
        self.ly_off_lbl.setText('%+.1f s' % off if abs(off) >= 0.05 else '0.0 s')
        self.ly_sync.setChecked(False)
        for x in self.ly_timing:
            x.setVisible(bool(synced))
        self.ly_times = [t for t, _ in lines] if synced else []
        for t, text in lines:
            it = QListWidgetItem(text or ' ')
            if synced:
                it.setForeground(QColor(SOFT))
                it.setToolTip('Jump to %s' % fmt(t))
            self.ly_list.addItem(it)
        self._lyrics_status()
        self._refresh_sections()

    def _lyrics_status(self):
        rec, src = self.ly_rec, ''
        if rec and rec.get('trackName'):
            src = ' Lyrics from LRCLIB.'
        if not self.ly_lines:
            self.ly_status.setText('')
        elif self.ly_synced:
            self.ly_status.setText('')
        else:
            self.ly_status.setText('These lyrics have no timing, so they don’t follow the music.' + src)

    def _lyric_clicked(self, it):
        i = self.ly_list.row(it)
        if not (self.ly_synced and 0 <= i < len(self.ly_times) and self.song):
            return
        if self.ly_sync.isChecked():
            self._set_lyrics_offset(self.player.position() - self.ly_times[i])
            self.ly_sync.setChecked(False)
            self.status('Lyrics synced: that line starts now.')
            return
        self.seek(max(0.0, self.ly_times[i] + self.ly_offset - 0.3))

    def _sync_mode(self, on):
        if on:
            self.ly_status.setText('Now click the line that is being sung right now.')
            if self.song and not self.player.playing:
                self.toggle()
        else:
            self._lyrics_status()

    def _nudge_lyrics(self, d):
        self._set_lyrics_offset(self.ly_offset + d)

    def _set_lyrics_offset(self, off):
        self.ly_offset = round(max(-60.0, min(60.0, off)), 2)
        self.ly_off_lbl.setText('%+.1f s' % self.ly_offset if abs(self.ly_offset) >= 0.05 else '0.0 s')
        if 0 <= self.ly_cur < self.ly_list.count():
            old = self.ly_list.item(self.ly_cur)
            old.setFont(QFont())
            old.setForeground(QColor(SOFT))
        self.ly_cur = -1
        if self.ly_rec is not None:
            self.ly_rec['offset'] = self.ly_offset
            self._cache_lyrics(self.ly_rec)
        self._refresh_sections()

    def _paste_lyrics(self):
        if not self.song:
            self.ly_status.setText('Open a song first.')
            return
        d = QDialog(self)
        d.setWindowTitle('Lyrics for ' + (self.song['title'] or 'this song'))
        d.resize(460, 560)
        v = QVBoxLayout(d)
        v.addWidget(QLabel('Paste or type the lyrics. Lines starting with a time like [01:23.45] will follow the music.'))
        ed = QPlainTextEdit('\n'.join(t for _, t in self.ly_lines))
        v.addWidget(ed, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if d.exec():
            text = ed.toPlainText().strip()
            lines, synced = lyrics.parse_text(text)
            rec = {'syncedLyrics': text} if synced else {'plainLyrics': text}
            self._cache_lyrics(rec)
            self.ly_pick.hide()
            self._show_lyrics(lines, synced, rec)

    def _tick_lyrics(self, pos):
        if not self.ly_synced or not self.ly_times:
            return
        i = bisect.bisect_right(self.ly_times, pos - self.ly_offset + 0.15) - 1
        if i == self.ly_cur:
            return
        bold = QFont()
        bold.setBold(True)
        bold.setPixelSize(19)
        if 0 <= self.ly_cur < self.ly_list.count():
            old = self.ly_list.item(self.ly_cur)
            old.setFont(QFont())
            old.setForeground(QColor(SOFT))
        self.ly_cur = i
        if i >= 0:
            it = self.ly_list.item(i)
            it.setFont(bold)
            it.setForeground(QColor(INK))
            if self.ly_follow.isChecked():
                self.ly_list.scrollToItem(it, QAbstractItemView.PositionAtCenter)
