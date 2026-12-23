"""The lead sheet in the main window: making it, showing it and keeping corrections."""
import json
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QRadioButton, QVBoxLayout)

from . import audio, chord_names, leadsheet, progress, sections as sections_mod, sheet_changes, singing
from .leadsheet_view import LeadSheetWindow
from .look import stem_names
from .melody_editor import MelodyEditor


class SheetPart:
    """Part of the main window (see MainWindow in app.py)."""

    def open_lead_sheet(self):
        if not self.song:
            return
        if not self.sheet_win:
            w = self.sheet_win = LeadSheetWindow(self)
            w.compact.setChecked(self.settings.value('sheet_compact', 'false') in (True, 'true'))
            w.words.setChecked(self.settings.value('sheet_words', 'true') in (True, 'true'))
            w.melody.setChecked(self.settings.value('sheet_melody', 'true') in (True, 'true'))
            w.play_btn.clicked.connect(self.toggle)
            w.split_wanted.connect(self._sheet_split)
            w.setting.connect(self._sheet_setting)
            w.redo.clicked.connect(self._sheet_redo_ask)
            w.view.bar_clicked.connect(self._sheet_play)
            w.view.bar_edit.connect(self._sheet_edit)
            w.view.bar_menu.connect(self._sheet_menu)
            for key, fn in ((Qt.Key_Space, self.toggle), (Qt.Key_Left, lambda: self.seek_rel(-5)),
                            (Qt.Key_Right, lambda: self.seek_rel(5)), (Qt.Key_L, self.toggle_loop),
                            (Qt.Key_BracketLeft, lambda: self.nudge_speed(-5)),
                            (Qt.Key_BracketRight, lambda: self.nudge_speed(5))):
                QShortcut(QKeySequence(key), w, activated=fn)
            g = self.settings.value('sheet_geometry')
            if g:
                w.restoreGeometry(g)
            w.closed.connect(lambda: self.settings.setValue('sheet_geometry', w.saveGeometry()))
        self._sheet_error.pop(self.song['id'], None)  # try again after a failure
        self.sheet_win.show()
        self.sheet_win.raise_()
        self.sheet_win.activateWindow()
        self._refresh_sheet()

    def _refresh_sheet(self):
        """Fill the lead sheet window for the open song; find the chords first if that hasn't been done.
        The waveform gets the bar lines, also when the window is closed."""
        self.wave.set_bars(self._bar_lines())
        w = self.sheet_win
        if not w or not w.isVisible():
            return
        s = self.song
        self.sheet = None
        self._update_sheet_bar()
        if not s:
            w.show_message('Open a song to see its lead sheet.')
            return
        a = self._analysis_of(s) or {}
        data = a.get('sheet') or {}
        stems = self._stem_dir(s['id']) if stem_names(s) else ''
        old = data.get('version') != leadsheet.VERSION
        split = 'melody' not in data and stems and audio.find_stem(stems, 'vocals')  # since the last time: hear the melody
        if old or s['id'] in self._sheet_redo or (split and not self._sheet_error.get(s['id'])):
            if self._sheet_error.get(s['id']):
                w.show_message('Could not make a lead sheet: %s.' % self._sheet_error[s['id']])
                return
            self._show_sheet_progress(True)
            if s['id'] not in self._sheet_busy:
                self._sheet_busy.add(s['id'])
                self.analyzer.add(s['id'], s['path'], urgent=True, sections=True, sheet=True, stems=stems,
                                  song={'key': s['key'] or '', 'lyrics': self._timed_lyrics()})
            return
        mine = sheet_changes.stored(s)
        self.sheet = leadsheet.build(data, self._sections(), self.wave.sec_source, mine, self.player.duration)
        if not self.sheet['bars']:
            w.show_message('No bars found in this song.')
            return
        lines = self._timed_lyrics()
        timed = singing.timed_words(lines, 0.0, self.sheet['bars']) if lines else None
        w.show_sheet(self.sheet, data['meter'], mine, chord_names.note_names(s['key'], self.whole), self.whole, timed,
                     can_split=not stems, sung=singing.sung_words(lines, self.sheet) if lines else None)
        w.view.set_pos(self.player.position())

    def _bar_lines(self):
        """When each bar of the open song starts; empty without a lead sheet."""
        s = self.song
        data = ((self._analysis_of(s) or {}).get('sheet') or {}) if s else {}
        if data.get('version') != leadsheet.VERSION:
            return []
        return [b['t'] for b in leadsheet.build(data, [], '', sheet_changes.stored(s), self.player.duration)['bars']]

    def _timed_lyrics(self):
        """[(seconds, line), ...] of the open song; empty when its lyrics are not timed."""
        if self.ly_song != self.song['id'] or not self.ly_synced:
            return []
        return [(t + self.ly_offset, text) for t, text in self.ly_lines if t is not None]

    def _show_sheet_progress(self, fresh=False):
        """The progress bar, the time left and the unfinished lead sheet of the open song.
        fresh: also draw what was there before, in another key for example."""
        w, s = self.sheet_win, self.song
        at = self.analyzer.progress(s['id'])
        if at:
            _, _, began, split = self.analyzer.now
            if self._sheet_left[0] != began:
                speed = float(self.settings.value('sheet_speed_split' if split else 'sheet_speed', 0) or 0)
                self._sheet_left = (began, progress.TimeLeft(speed * (s['duration'] or 0) or None))
            left = self._sheet_left[1].seconds(at[0], time.monotonic() - began) if began else None
            w.show_progress(*at, progress.time_text(left))
        elif fresh:
            w.show_progress(0.0, 'Starting…')
        new = self.analyzer.draft(s['id'], None if fresh else self._sheet_draft)
        if new:
            self._sheet_draft, data = new
            try:
                mine = sheet_changes.stored(s) if self._sheet_redo.get(s['id'], (True,))[0] else {}
                sheet = leadsheet.build(data, [], 'audio', mine, self.player.duration)
                w.show_draft(sheet, chord_names.note_names(s['key'], self.whole), self.whole, data['heard'])
            except (KeyError, IndexError, TypeError, ValueError):
                pass  # only a preview
        elif fresh:
            w.show_draft(None)

    def _update_sheet_bar(self):
        w = self.sheet_win
        if not w or not w.isVisible():
            return
        s, p = self.song, self.player
        w.play_btn.setText('Pause' if p.playing else 'Play')
        w.play_btn.setEnabled(s is not None)
        w.title.setText((s['title'] or 'Untitled') if s else '')
        bits, info = [], {}
        if s:
            key = s['key'] or ''
            if key and self.whole:
                m = key.split(' ', 1)
                names = chord_names.note_names(key, self.whole)
                key = ' '.join([chord_names.display(m[0], names, self.whole)] + m[1:])
            bits = [s['artist'], key, '%g BPM' % round(s['bpm'] * p.speed, 1) if s['bpm'] else '',
                    'pitch %+d' % self.whole if self.whole else '']
            info = {'title': s['title'] or 'Untitled', 'artist': s['artist'] or '', 'key': key, 'pitch': bits[3],
                    'bpm': '%d' % round(s['bpm'] * p.speed) if s['bpm'] else ''}
        w.sub.setText('  ·  '.join(b for b in bits if b))
        if self.sheet and w.view.sheet is self.sheet and w.view.semis != self.whole:
            w.view.names = chord_names.note_names(s['key'], self.whole)
            w.view.semis = self.whole
            w.view.update()
        w.view.set_info(info)
        w.draft.set_info(info)

    def _save_sheet(self, **changes):
        d = dict(sheet_changes.stored(self.song), **changes)
        d = {k: v for k, v in d.items() if v}
        self.lib.update(self.song['id'], leadsheet=json.dumps(d) if d else '')
        self.song = self.lib.get(self.song['id'])
        self._refresh_sheet()

    def _sheet_setting(self, name, value):
        if name == 'compact':  # how you like to read, so the same for all songs
            self.settings.setValue('sheet_compact', 'true' if value else 'false')
            return
        if name == 'words':
            self.settings.setValue('sheet_words', 'true' if value else 'false')
            return
        if name == 'show_melody':
            self.settings.setValue('sheet_melody', 'true' if value else 'false')
            return
        if not self.song or not self.sheet:
            return
        if name == 'shift':
            value = ((sheet_changes.stored(self.song).get('shift') or 0) + value) % self.sheet['meter']
        self._save_sheet(**{name: value})

    def _sheet_redo_ask(self):
        """Make the lead sheet again. Nothing of the old one changes until the new one is ready."""
        if not self.song or not self.sheet:
            return
        s = self.song
        mine, before = sheet_changes.corrections(s), sheet_changes.stored(s).get('before')
        d = QDialog(self.sheet_win)
        d.setWindowTitle('Redo lead sheet')
        v = QVBoxLayout(d)
        v.setSpacing(10)

        def text(words, soft=False):
            lbl = QLabel(words, objectName='soft' if soft else '')
            lbl.setWordWrap(True)
            lbl.setMinimumWidth(440)
            v.addWidget(lbl)
        text('Tempo listens to the whole song again and makes a new lead sheet. This takes a minute or two.')
        text('The chords usually come out the same, unless you have split the song into instruments '
             'or updated Tempo since the last time.', True)
        keep = QRadioButton('Keep my corrections')
        fresh = QRadioButton('Start over without my corrections')
        keep.setChecked(True)
        if mine:
            text('You have corrected: %s.' % sheet_changes.describe(mine))
            v.addWidget(keep)
            v.addWidget(fresh)
            text('If you start over, your corrections are put aside. You can bring them back from this window.', True)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        bb.addButton('Redo', QDialogButtonBox.AcceptRole).setDefault(True)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        back = []
        if before:
            text('Put aside earlier: %s.' % sheet_changes.describe(before))
            b = QPushButton('Bring back these corrections', autoDefault=False)
            if mine:
                b.setToolTip('The corrections you have now are put aside instead')
            b.clicked.connect(lambda: (back.append(True), d.reject()))
            v.addWidget(b, 0, Qt.AlignLeft)
        v.addWidget(bb)
        ok = d.exec()
        if back:
            self.lib.update(s['id'], **sheet_changes.swap_corrections(self.lib.get(s['id']), before))
            if self.song and self.song['id'] == s['id']:
                self.song = self.lib.get(s['id'])
                self._refresh_sections()
        elif ok:
            self._sheet_error.pop(s['id'], None)
            self._sheet_redo[s['id']] = (keep.isChecked(), self.sheet['lost'] if self.sheet else 0)
            self._refresh_sheet()

    def _sheet_redone(self, sid, problem, lost=0):
        """Tell what the user would not see by themselves after making the lead sheet again."""
        w = self.sheet_win
        if problem:
            text = 'Could not redo the lead sheet: %s.\n\nYour old lead sheet is still there.' % problem
        elif lost:
            text = ('The new bar lines are in other places, so %d of the bars you corrected no longer fit and '
                    'don’t show. They are still saved: try moving the bar lines with ◂ ▸.' % lost)
        else:
            return
        if w and w.isVisible() and self.song and self.song['id'] == sid:
            QTimer.singleShot(0, lambda: QMessageBox.information(w, 'Redo lead sheet', text))
        else:
            self.status(text.replace('\n\n', ' '))

    def _sheet_play(self, i):
        if self.sheet and i < len(self.sheet['bars']):
            self.seek(self.sheet['bars'][i]['t'])
            if not self.player.playing:
                self.toggle()

    def _sheet_section(self, i):
        return next(k for k, s in enumerate(self.sheet['sections']) if s['a'] <= i < s['b'])

    def _sheet_same_bars(self, i):
        """This bar and the bars at the same place in the other sections with this name and length."""
        secs = self.sheet['sections']
        s = secs[self._sheet_section(i)]
        return [x['a'] + i - s['a'] for x in secs
                if x is s or (s['name'] and x['name'] == s['name'] and x['b'] - x['a'] == s['b'] - s['a'])]

    def _sheet_edit(self, i):
        if not self.sheet:
            return
        names = chord_names.note_names(self.song['key'], self.whole)
        bar = self.sheet['bars'][i]
        old = '  '.join(chord_names.display(c, names, self.whole) for _, c in bar['chords'])
        here = self.sheet_win.view.same_place(i)  # compact: every time this written bar is played
        same = {k: self._sheet_same_bars(k) for k in here}
        others = {x for k in here for x in same[k]} - set(here)
        sec = self.sheet['sections'][self._sheet_section(i)]
        d = QDialog(self.sheet_win)
        d.setWindowTitle('Chords in bar %d' % (i + 1))
        v = QVBoxLayout(d)
        v.addWidget(QLabel('Chords, with a space between them. For example:  G  A/C#  or  Bm7'))
        box = QLineEdit(old)
        box.selectAll()
        v.addWidget(box)
        numbers = [str(k + 1) for k in here]
        repeats = QCheckBox('Change it every time it is played (bars %s and %s)' % (', '.join(numbers[:-1]), numbers[-1]))
        repeats.setChecked(True)
        repeats.setVisible(len(here) > 1)
        v.addWidget(repeats)
        every = QCheckBox('Also change this bar in the other “%s” sections (%d)' % (sec['name'], len(others)))
        every.setChecked(True)
        every.setVisible(bool(others))
        v.addWidget(every)
        note = QLabel('', objectName='soft')
        v.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        v.addWidget(bb)

        def save():
            text = chord_names.typed(box.text(), self.whole)
            if not text:
                note.setText('Write chords like C, F#m7, Bb/D or N.C. (no chord).')
                return
            d.accept()
            change = here if repeats.isChecked() else [i]
            if others and every.isChecked():
                change = sorted({x for k in change for x in same[k] if x in others or x in change})
            self._sheet_set_chords(change, text)
        bb.accepted.connect(save)
        bb.rejected.connect(d.reject)
        d.exec()

    def _sheet_set_chords(self, bars, text):
        """Store the chords for these bars; None goes back to the recognised ones."""
        times = [self.sheet['bars'][k] for k in bars]
        keep = [c for c in sheet_changes.stored(self.song).get('chords') or []
                if not any(abs(c[0] - b['t']) < 0.3 * (b['end'] - b['t']) for b in times)]
        if text is not None:
            keep += [[round(b['t'], 2), text] for b in times]
        self._save_sheet(chords=sorted(keep))

    def _sheet_split(self):
        """The melody comes from the separated vocals: show where a song is split."""
        self._show_instruments()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self.status('Split the song here. The lead sheet then gets the sung melody.')

    def _sheet_edit_melody(self, i):
        """Correct the notes of bar i, or write some where Tempo heard nothing."""
        view, bars = self.sheet_win.view, self.sheet['bars']
        same = [k for k in self._sheet_same_bars(i) if k != i and bars[k]['beats'] == bars[i]['beats']]
        d = MelodyEditor(self.sheet_win, i + 1, bars[i], self.sheet['meter'] == 6, view.info.get('key'), view.sign, view.up,
                         len(same), self.sheet['sections'][self._sheet_section(i)]['name'], lambda: self._sheet_play(i))
        if d.exec() and (d.view.undo or d.every.isChecked()):
            self._sheet_set_melody([i] + (same if d.every.isChecked() else []), d.notes())

    def _sheet_set_melody(self, bars, notes):
        """Store the melody for these bars; None goes back to the recognised one."""
        times = [self.sheet['bars'][k] for k in bars]
        keep = [c for c in sheet_changes.stored(self.song).get('melody') or []
                if not any(abs(c[0] - b['t']) < 0.3 * (b['end'] - b['t']) for b in times)]
        if notes is not None:
            keep += [[round(b['t'], 2), notes] for b in times]
        self._save_sheet(melody=sorted(keep))

    def _sheet_save_sections(self, change):
        """Save the sections as the sheet shows them, after change(items) edited the list."""
        items = [{'t': 0.0 if s['a'] == 0 else self.sheet['bars'][s['a']]['t'], 'name': s['name']}
                 for s in self.sheet['sections'] if s['name']]
        self._save_sections(change(items))

    def _sheet_menu(self, i, pos):
        if not self.sheet:
            return
        bars, secs = self.sheet['bars'], self.sheet['sections']
        k = self._sheet_section(i)
        s = secs[k]
        t = bars[i]['t'] if i else 0.0
        end = bars[s['b'] - 1]['end']
        at = lambda x: 0.0 if x['a'] == 0 else bars[x['a']]['t']
        m = QMenu(self.sheet_win)
        here = self.sheet_win.view.same_place(i)
        for n in here:
            m.addAction('Play from bar %d' % (n + 1), lambda n=n: self._sheet_play(n))
        if s['name']:
            def loop():
                self.set_loop(bars[s['a']]['t'], end, True, jump=True)
                if not self.player.playing:
                    self.toggle()
            m.addAction('Loop %s' % s['name'], loop)
        m.addSeparator()
        m.addAction('Change chords…', lambda: self._sheet_edit(i))
        if any(bars[n]['edited'] for n in here):
            m.addAction('Use the recognised chords', lambda: self._sheet_set_chords(here, None))
        cell = self.sheet_win.view.cells[self.sheet_win.view.where[i]][1]
        sung = singing.sung_bar(self.sheet, cell)  # compact: the bar whose notes are written there
        m.addAction('Change melody…' if bars[sung]['notes'] else 'Write a melody…', lambda: self._sheet_edit_melody(sung))
        if any(bars[n]['sung_edited'] for n in here):
            m.addAction('Use the recognised melody', lambda: self._sheet_set_melody(here, None))
        m.addSeparator()
        if s['name']:
            def rename(every):
                name = self._ask_section_name('Rename section', s['name'])
                if name:
                    self._sheet_save_sections(lambda items: [
                        dict(x, name=name) if x['name'] == s['name'] and (every or x['t'] == at(s)) else x for x in items])
            if sum(x['name'] == s['name'] for x in secs) > 1:
                m.addAction('Rename every “%s”…' % s['name'], lambda: rename(True))
                if len({self._sheet_section(n) for n in here}) == 1:
                    m.addAction('Rename only this one…', lambda: rename(False))
            else:
                m.addAction('Rename %s…' % s['name'], lambda: rename(False))
        if len(here) > 1:  # sections and bar lines belong to one of the times it is played
            m.addAction('Turn off Compact to change sections or bar lines here',
                        lambda: self.sheet_win.compact.setChecked(False))
            m.exec(pos)
            return

        def move(sec):
            self._sheet_save_sections(lambda items: [dict(x, t=t) if x['t'] == at(sec) else x for x in items])
        if i > s['a'] or not s['name']:
            def add():
                name = self._ask_section_name('New section from bar %d' % (i + 1))
                if name:
                    self._sheet_save_sections(lambda items: [x for x in items if x['t'] != t] + [{'t': t, 'name': name}])
            m.addAction('Start a new section here…', add)
        if i > s['a']:
            if s['name'] and k > 0:
                m.addAction('Let %s start here' % s['name'], lambda: move(s))
            if k + 1 < len(secs):
                m.addAction('Let the next section (%s) start here' % secs[k + 1]['name'], lambda: move(secs[k + 1]))
        elif k > 0 and s['name']:
            m.addAction('Join with the section before',
                        lambda: self._sheet_save_sections(lambda items: [x for x in items if x['t'] != at(s)]))
        if sections_mod.stored(self.song) is not None:
            m.addAction('Reset to automatic sections', self._section_reset)
        m.addSeparator()
        mine = sheet_changes.stored(self.song)
        lines = list(mine.get('bar_lines') or [])
        length = (bars[i]['end'] - bars[i]['t']) / max(1, bars[i]['beats'])
        if bars[i]['beats'] > 1:
            m.addAction('Start this bar one beat later (from here on)', lambda: self._save_sheet(
                bar_lines=sorted([x for x in lines if abs(x - bars[i]['t']) > 0.3 * length] +
                                 [round(bars[i]['t'] + length, 2)])))
        if lines:
            m.addAction('Remove moved bar lines', lambda: self._save_sheet(bar_lines=[]))
        m.exec(pos)
