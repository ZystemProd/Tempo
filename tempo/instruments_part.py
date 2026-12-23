"""Splitting a song into instruments, the mixer, and making older instruments smaller."""
import json
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
                               QPushButton, QSlider)

from . import addons, audio, updater
from .folders import data_dir, open_folder
from .look import STEM_LABELS, fmt, fmt_bytes, stem_names


class InstrumentsPart:
    """Part of the main window (see MainWindow in app.py)."""

    # ---------- instruments (stems) ----------
    def _stem_dir(self, sid):
        if self.sync:
            s = self.lib.get(sid)
            if s and s.get('uid'):
                return self.sync.stems_dir(s['uid'])
        return os.path.join(data_dir(), 'stems', str(sid))

    def _clear_stems_ui(self):
        while self.stems_lay.count():
            it = self.stems_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
            elif it.layout():
                lay = it.layout()
                while lay.count():
                    x = lay.takeAt(0)
                    if x.widget():
                        x.widget().deleteLater()

    def _build_stems_ui(self):
        self._clear_stems_ui()
        L = self.stems_lay
        if not self.song:
            L.addWidget(QLabel('Open a song to split it into instruments.', objectName='soft'))
            L.addStretch(1)
            return
        if not self.stems and self.stems_loading:
            L.addWidget(QLabel('Loading the separated instruments…', objectName='soft'))
            L.addStretch(1)
            return
        if not self.stems and not addons.installed(data_dir()):
            info = QLabel('Split songs into separate instruments (vocals, drums, bass, piano…), then mute, solo or '
                          'turn down any of them.\n\nThis is an optional add-on (%s download). '
                          'You only need to download it once.' % addons.SIZE_HINT)
            info.setWordWrap(True)
            L.addWidget(info)
            self.addon_btn = QPushButton('Download instrument splitter', objectName='accent',
                                         clicked=self.install_addon)
            L.addWidget(self.addon_btn, 0, Qt.AlignLeft)
            self.addon_bar = QProgressBar()
            self.addon_bar.setRange(0, 100)
            self.addon_bar.hide()
            L.addWidget(self.addon_bar)
            self.stem_status = QLabel('', objectName='soft')
            self.stem_status.setWordWrap(True)
            L.addWidget(self.stem_status)
            L.addStretch(1)
            return
        if not self.stems:
            sp = self._split
            if sp and sp['sid'] == self.song['id']:
                self.split_stage = QLabel('')
                self.split_stage.setStyleSheet('font-weight: 600;')
                self.split_stage.setWordWrap(True)
                L.addWidget(self.split_stage)
                self.split_bar = QProgressBar()
                self.split_bar.setRange(0, 100)
                self.split_bar.setFormat('%p%')
                self.split_bar.setMinimumHeight(22)
                L.addWidget(self.split_bar)
                self.split_dl = QProgressBar()
                self.split_dl.setRange(0, 100)
                self.split_dl.setFormat('Downloading the model (first time only)  %p%')
                self.split_dl.setMaximumHeight(16)
                self.split_dl.hide()
                L.addWidget(self.split_dl)
                row = QHBoxLayout()
                self.split_time = QLabel('', objectName='soft')
                row.addWidget(self.split_time, 1)
                row.addWidget(QPushButton('Cancel', clicked=self.cancel_split))
                L.addLayout(row)
                self.stem_status = QLabel('You can keep practising while it works.', objectName='soft')
                self.stem_status.setWordWrap(True)
                L.addWidget(self.stem_status)
                L.addStretch(1)
                self._render_split()
                return
            info = QLabel('Split this song into separate instruments, then mute, solo or turn down any of them. '
                          'Runs on your computer and takes a few minutes per song.')
            info.setWordWrap(True)
            L.addWidget(info)
            self.stem_model = QComboBox()
            self.stem_model.addItem('4 parts: vocals, drums, bass, other', 'htdemucs')
            self.stem_model.addItem('6 parts: adds piano and guitar', 'htdemucs_6s')
            L.addWidget(self.stem_model)
            b = QPushButton('Split into instruments', objectName='accent', clicked=self.split_stems)
            L.addWidget(b)
            if addons.outdated(data_dir()) and not sp:
                upd = QPushButton('Update the splitter (shows step-by-step progress)', clicked=self.update_addon)
                upd.setToolTip('Downloads the newest instrument splitter, %s.' % addons.SIZE_HINT)
                L.addWidget(upd, 0, Qt.AlignLeft)
            self.stem_status = QLabel('', objectName='soft')
            self.stem_status.setWordWrap(True)
            if sp:
                b.setEnabled(False)
                self.stem_status.setText('Another song is being split right now (%d%%). '
                                         'You can split this one when it is done.' % sp['pct'])
            L.addWidget(self.stem_status)
            L.addStretch(1)
            return
        self.use_stems = QCheckBox('Play the separated instruments')
        self.use_stems.setChecked(self.player.src.use_stems)
        self.use_stems.toggled.connect(self._apply_mix)
        L.addWidget(self.use_stems)
        self.stem_rows = {}
        grid = QGridLayout()
        for i, name in enumerate(self.stems):
            lab = QLabel(STEM_LABELS.get(name, name.title()))
            mute = QPushButton('Mute', checkable=True)
            solo = QPushButton('Solo', checkable=True)
            sl = QSlider(Qt.Horizontal, minimum=0, maximum=150, value=int(self.player.src.gains.get(name, 1) * 100))
            for wdg in (mute, solo):
                wdg.toggled.connect(self._stem_touched)
            sl.valueChanged.connect(self._stem_touched)
            grid.addWidget(lab, i, 0)
            grid.addWidget(mute, i, 1)
            grid.addWidget(solo, i, 2)
            grid.addWidget(sl, i, 3)
            self.stem_rows[name] = (mute, solo, sl)
        grid.setColumnStretch(3, 1)
        L.addLayout(grid)
        btns = QHBoxLayout()
        where = QPushButton('Open file location', clicked=self._open_stems_folder)
        where.setToolTip('Show the separated tracks (one audio file per instrument) in %s'
                         % ('Finder' if sys.platform == 'darwin' else 'Explorer'))
        btns.addWidget(where)
        btns.addWidget(QPushButton('Delete separated parts', clicked=self._delete_stems))
        btns.addStretch(1)
        L.addLayout(btns)
        self._add_shrink_ui(L)
        L.addStretch(1)

    def _open_stems_folder(self, sid=None):
        sid = sid or (self.song['id'] if self.song else None)
        if sid is None or not open_folder(self._stem_dir(sid)):
            self.status('The separated tracks for this song were not found.')

    def _stem_touched(self, *_):
        if not self.use_stems.isChecked():
            self.use_stems.blockSignals(True)
            self.use_stems.setChecked(True)
            self.use_stems.blockSignals(False)
        self._apply_mix()

    def _apply_mix(self, *_):
        solos = [n for n, (m, s, sl) in self.stem_rows.items() if s.isChecked()]
        gains = {}
        for n, (m, s, sl) in self.stem_rows.items():
            g = sl.value() / 100
            if m.isChecked() or (solos and n not in solos):
                g = 0.0
            gains[n] = g
        self.player.set_mix(self.use_stems.isChecked(), gains)

    def _delete_stems(self):
        if QMessageBox.question(self, 'Delete separated parts', 'Delete the separated instruments for this song? '
                                'You can split it again later.') != QMessageBox.Yes:
            return
        d = self._stem_dir(self.song['id'])
        for f in os.listdir(d) if os.path.isdir(d) else []:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass
        self.lib.update(self.song['id'], stems='')
        self._shrink_info = None
        self.song = self.lib.get(self.song['id'])
        self.stems = {}
        self.player.set_stems({})
        self._build_stems_ui()
        self._update_title()
        self.refresh()

    def install_addon(self):
        if getattr(self, '_addon_busy', False):
            return
        self._addon_busy = True
        self.addon_btn.setEnabled(False)
        self.addon_bar.show()
        self.addon_bar.setValue(0)
        dd = data_dir()

        def work():
            try:
                addons.install(dd, lambda f, t: self.bus.addon_progress.emit(f, t))
                self.bus.addon_done.emit('')
            except Exception as e:
                self.bus.addon_done.emit(str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def update_addon(self):
        addons.remove(data_dir())
        self._build_stems_ui()
        self.install_addon()

    def _on_addon_progress(self, f, text):
        try:
            self.addon_bar.setValue(int(f * 100))
            self.stem_status.setText(text)
        except Exception:
            pass

    def _on_addon_done(self, err):
        self._addon_busy = False
        if err:
            try:
                self.addon_btn.setEnabled(True)
                self.addon_bar.hide()
                self.stem_status.setText('Download failed. ' + err)
            except Exception:
                pass
            return
        self.status('Instrument splitter installed')
        self._build_stems_ui()

    SPLIT_STAGES = 5

    def split_stems(self):
        if not addons.installed(data_dir()):
            self._build_stems_ui()
            return
        if self.stem_proc:
            return
        sid = self.song['id']
        out = self._stem_dir(sid)
        # The splitter writes big WAVs; they go to a local folder first and only the finished small
        # files are moved into the library, so a sync app (Google Drive) never uploads the WAVs.
        work_dir = os.path.join(data_dir(), 'stems-work', str(sid))
        shutil.rmtree(work_dir, ignore_errors=True)
        model = self.stem_model.currentData()
        prog = os.path.join(data_dir(), 'stems-progress-%d.txt' % sid)
        try:
            os.remove(prog)
        except OSError:
            pass
        proc = QProcess(self)
        program, args = addons.command(data_dir(), [self.song['path'], work_dir, model, prog])
        proc.setProgram(program)
        proc.setArguments(args)
        proc.setWorkingDirectory(os.path.dirname(program) if updater.FROZEN else updater.APP_DIR)
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.setStandardErrorFile(QProcess.nullDevice())
        self._split = {'sid': sid, 'title': self.song['title'] or 'song', 'stage': 1,
                       'text': 'Starting the separation engine', 'pct': 0, 'download': None,
                       't0': time.time(), 'sep_t0': None, 'sep_p0': 0, 'result': None, 'off': 0,
                       'cancelled': False}
        sp = self._split

        def read():
            try:
                with open(prog, 'r', encoding='utf-8') as f:
                    f.seek(sp['off'])
                    chunk = f.read()
                    sp['off'] = f.tell()
            except OSError:
                chunk = ''
            for line in chunk.splitlines():
                self._split_line(sp, line.strip())
            self._render_split()

        def done(code, _status):
            poll.stop()
            read()
            self.stem_proc = None
            res = sp['result']
            if isinstance(res, list) and not sp['cancelled']:
                # Keep the progress showing while the WAVs from the splitter become small Opus files.
                sp['stage'], sp['text'], sp['pct'], sp['download'] = self.SPLIT_STAGES, 'Making the files smaller', 99, None
                self._render_split()

                def shrink():
                    def one(f):
                        try:
                            audio.compress_stem(f, out)
                        except Exception:  # keep the WAV: it still plays
                            try:
                                audio.move_stem_into(f, out)
                            except Exception:
                                pass

                    files = audio.wav_stems(work_dir)
                    with ThreadPoolExecutor(max_workers=max(1, min(len(files), os.cpu_count() or 2))) as ex:
                        list(ex.map(one, files))
                    shutil.rmtree(work_dir, ignore_errors=True)
                    self.bus.stems_saved.emit(sid, sp)

                threading.Thread(target=shrink, daemon=True).start()
                try:
                    os.remove(prog)
                except OSError:
                    pass
                return
            self._split = None
            if isinstance(res, list):
                for f in audio.wav_stems(work_dir):
                    try:
                        audio.move_stem_into(f, out)
                    except Exception:
                        pass
            shutil.rmtree(work_dir, ignore_errors=True)
            if isinstance(res, list):
                self.lib.update(sid, stems=json.dumps(res))
                mins = (time.time() - sp['t0']) / 60
                self.status('“%s” split into %d instruments in %d min' % (sp['title'], len(res), round(mins) or 1))
                if self.song and self.song['id'] == sid:
                    self._resume_after = (self.player.position(), self.player.playing)
                    self._keep_settings = True
                    self.open_song(sid, autoplay=False)
            else:
                if self.song and self.song['id'] == sid:
                    self._build_stems_ui()
                msg = 'Splitting was cancelled.' if sp['cancelled'] else \
                    'Separation failed. %s' % (res or 'Exit code %d' % code)
                self._stem_msg(msg)
            try:
                os.remove(prog)
            except OSError:
                pass

        poll = QTimer(self, interval=400, timeout=read)
        poll.start()
        proc.finished.connect(done)
        self.stem_proc = proc
        proc.start()
        self._build_stems_ui()

    def _on_stems_saved(self, sid, sp):
        self._split = None
        res = sp['result']
        self.lib.update(sid, stems=json.dumps(res))
        mins = (time.time() - sp['t0']) / 60
        self.status('“%s” split into %d instruments in %d min' % (sp['title'], len(res), round(mins) or 1))
        if self.song and self.song['id'] == sid:
            self._resume_after = (self.player.position(), self.player.playing)
            self._keep_settings = True
            self.open_song(sid, autoplay=False)
        self.refresh()

    # ---------- making older WAV instruments smaller ----------
    def _wav_stem_dirs(self):
        """[(folder, WAV files, bytes)] for every split song that still has WAV instruments."""
        found = []
        for r in self.lib.songs('all'):
            if not stem_names(r):
                continue
            d = self._stem_dir(r['id'])
            files = audio.wav_stems(d)
            if files:
                size = 0
                for f in files:
                    try:
                        size += os.path.getsize(f)
                    except OSError:
                        pass
                found.append((d, files, size))
        return found

    def _add_shrink_ui(self, L):
        if self._shrinking:
            L.addWidget(QLabel('Making separated instruments smaller… You can keep practising.', objectName='soft'))
            return
        if self._shrink_info is None:
            self._shrink_info = self._wav_stem_dirs()
        info = self._shrink_info
        if not info:
            return
        total = sum(x[2] for x in info)
        lab = QLabel('%d split song%s still use%s the large WAV format (%s). Converting %s to Opus saves about '
                     '90%% of the space and makes songs load faster, with no difference you will hear.'
                     % (len(info), '' if len(info) == 1 else 's', 's' if len(info) == 1 else '', fmt_bytes(total),
                        'it' if len(info) == 1 else 'them'),
                     objectName='soft')
        lab.setWordWrap(True)
        L.addWidget(lab)
        L.addWidget(QPushButton('Make all separated instruments smaller', clicked=self.shrink_all_stems),
                    0, Qt.AlignLeft)

    def shrink_all_stems(self):
        if self._shrinking:
            return
        info = self._wav_stem_dirs()
        if not info:
            self._shrink_info = []
            self._build_stems_ui()
            return
        self._shrinking = True
        self._build_stems_ui()

        def work():
            saved, failed, n = 0, 0, len(info)
            for i, (d, files, _size) in enumerate(info):
                self.bus.shrink_progress.emit('Making separated instruments smaller: song %d of %d…' % (i + 1, n))
                for f in files:
                    try:
                        saved += audio.compress_stem(f)[1]
                    except Exception:
                        failed += 1
            self.bus.shrink_done.emit(n, saved, '%d file%s could not be converted and were left as they are.'
                                      % (failed, '' if failed == 1 else 's') if failed else '')

        threading.Thread(target=work, daemon=True).start()

    def _on_shrink_done(self, n, saved, err):
        self._shrinking = False
        self._shrink_info = None
        self.status('Made the separated instruments of %d song%s smaller, freeing %s. %s'
                    % (n, '' if n == 1 else 's', fmt_bytes(saved), err))
        if self.song:
            self._build_stems_ui()

    def _split_line(self, sp, line):
        if line.startswith('STAGE '):
            parts = line.split(' ', 2)
            sp['stage'] = int(parts[1])
            sp['text'] = parts[2] if len(parts) > 2 else ''
            sp['download'] = None
            if sp['stage'] == 4:
                sp['sep_t0'], sp['sep_p0'] = time.time(), sp['pct']
        elif line.startswith('STATUS '):  # splitter add-on from Tempo 1.3
            sp['text'] = line[7:]
        elif line.startswith('PROGRESS '):
            try:
                sp['pct'] = max(sp['pct'], min(100, int(float(line.split()[1]))))
            except ValueError:
                pass
            if sp['sep_t0'] is None and sp['pct'] > 5 and 'Separat' in sp['text']:
                sp['sep_t0'], sp['sep_p0'] = time.time(), sp['pct']
        elif line.startswith('DOWNLOAD '):
            try:
                sp['download'] = int(float(line.split()[1]))
            except ValueError:
                pass
        elif line.startswith('DONE '):
            sp['result'] = json.loads(line[5:])
        elif line.startswith('ERROR'):
            sp['result'] = line[6:]

    def _render_split(self):
        sp = self._split
        if not sp:
            return
        elapsed = time.time() - sp['t0']
        eta = ''
        if sp['sep_t0'] and sp['pct'] < 96:
            done_frac = (sp['pct'] - sp['sep_p0']) / max(1, 100 - sp['sep_p0'])
            run = time.time() - sp['sep_t0']
            if done_frac > 0.04 and run > 5:
                left = run * (1 - done_frac) / done_frac
                eta = ' · about %s left' % (('%d min' % round(left / 60)) if left >= 90 else '%d s' % max(5, round(left / 5) * 5))
        try:
            self.split_stage.setText('Step %d of %d: %s…' % (sp['stage'], self.SPLIT_STAGES, sp['text']))
            self.split_bar.setValue(sp['pct'])
            self.split_time.setText('%s elapsed%s' % (fmt(elapsed), eta))
            if sp['download'] is not None and sp['download'] < 100:
                self.split_dl.show()
                self.split_dl.setValue(sp['download'])
            else:
                self.split_dl.hide()
        except (AttributeError, RuntimeError):
            pass
        if not (self.song and self.song['id'] == sp['sid']):
            self.status('Splitting “%s”: %d%%%s' % (sp['title'], sp['pct'], eta))

    def cancel_split(self):
        if self.stem_proc and self._split:
            if QMessageBox.question(self, 'Cancel splitting', 'Stop splitting this song?') == QMessageBox.Yes:
                self._split['cancelled'] = True
                self.stem_proc.kill()

    def _stem_msg(self, text):
        try:
            self.stem_status.setText(text)
        except Exception:
            pass
        self.status(text)
