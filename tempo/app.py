"""Tempo desktop: song library + high-quality practice player."""
import errno
import json
import os
import sys
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QSettings, QSize, QSortFilterProxyModel, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QBoxLayout, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressDialog, QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QSplitter, QStyleFactory, QTabWidget, QToolBar, QVBoxLayout, QWidget)

from . import __version__, analysis, audio, devices, sections as sections_mod, sheet_changes, updater, waveform
from .analyzer import Analyzer
from .dialogs import InfoDialog, UpdateDialog
from .folders import data_dir, reveal
from .instruments_part import InstrumentsPart
from .library import Library
from .look import (ACC, APP, INK, LOOP, QSS, SOFT, _size, app_icon, dark_palette, fmt, make_icon, stem_list_text,
                   stem_names)
from .lyrics_part import LyricsPart
from .player import Player, render_offline
from .sheet_part import SheetPart
from .songlist import Sidebar, SongModel, SongTable
from .stretch import engine_problem
from .sync import SyncFolder
from .sync_part import SyncPart
from .waveform import Waveform

INTERVALS = ['original key', 'half step', 'whole step', 'minor 3rd', 'major 3rd', 'perfect 4th', 'tritone',
             'perfect 5th', 'minor 6th', 'major 6th', 'minor 7th', 'major 7th', 'octave']


class Bus(QObject):
    """Signals used to hand results from worker threads back to the window."""
    loaded = Signal(int, object, object, object)
    load_failed = Signal(int, str)
    added = Signal(int, object)
    progress = Signal(float)
    exported = Signal(str, str)
    lyrics = Signal(int, object, str)
    update_info = Signal(object, str, bool)
    update_done = Signal(str, str)
    analyzed = Signal(int, object, str)
    synced = Signal(int, int, str)
    joined = Signal(str)
    join_progress = Signal(int, int, str)
    addon_progress = Signal(float, str)
    addon_done = Signal(str)
    stems_loaded = Signal(int, object)
    stems_saved = Signal(int, object)
    shrink_progress = Signal(str)
    shrink_done = Signal(int, int, str)
    output = Signal(object, object)


class MainWindow(LyricsPart, SyncPart, SheetPart, InstrumentsPart, QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP)
        self.settings = QSettings(APP, APP)
        self.db_path = os.path.join(data_dir(), 'library.sqlite')
        self.sync = None
        root = self.settings.value('sync_folder', '') or ''
        self._sync_missing = False
        if root:
            if os.path.isdir(root):
                try:
                    self.sync = SyncFolder(root)
                except OSError:
                    self._sync_missing = True
            else:
                self._sync_missing = True
        self.lib = Library(self.db_path, self.sync)
        self._sync_busy = False
        self._last_sync = None
        self.bus = Bus()
        self.bus.loaded.connect(self._on_loaded)
        self.bus.load_failed.connect(self._on_load_failed)
        self.bus.lyrics.connect(self._on_lyrics)
        self.bus.update_info.connect(self._on_update_info)
        self.bus.update_done.connect(self._on_update_done)
        self.bus.addon_progress.connect(self._on_addon_progress)
        self.bus.addon_done.connect(self._on_addon_done)
        self.bus.stems_loaded.connect(self._on_stems_loaded)
        self.bus.stems_saved.connect(self._on_stems_saved)
        self.bus.shrink_progress.connect(self.status)
        self.bus.shrink_done.connect(self._on_shrink_done)
        self._shrinking = False
        self._shrink_info = None
        self.update_rel = None
        self._split = None
        self.ly_lines, self.ly_times, self.ly_synced, self.ly_cur = [], [], False, -1
        self.ly_results, self.ly_token, self.ly_song = [], 0, None
        self.ly_rec, self.ly_offset = None, 0.0
        self.bus.added.connect(self._on_added)
        self.bus.analyzed.connect(self._on_analyzed)
        self.bus.synced.connect(self._on_synced)
        self.bus.joined.connect(self._on_joined)
        self.bus.join_progress.connect(self._on_join_progress)
        self.analyzer = Analyzer(self.bus)
        self.sheet_win = None
        self.sheet = None
        self._sheet_busy = set()
        self._sheet_error = {}
        self._sheet_redo = {}  # song whose lead sheet is made again: (keep the corrections, how many didn't fit before)
        self._sheet_read = 0.0  # when the progress was last looked at
        self._sheet_left = (None, None)  # when the analysis began, and progress.TimeLeft for it
        self._sheet_draft = None  # stamp of the unfinished lead sheet in the window
        self._refresh_later = QTimer(self, singleShot=True, interval=600, timeout=self.refresh)
        self.player = Player()
        self.song = None
        self.main_audio = None
        self.stems = {}
        self.load_token = 0
        self._pending = None  # (song, play it) while it loads
        self.loop_a = self.loop_b = None
        self.loop_on = False
        self.loop_count = 0
        self.last_pos = 0.0
        self.stem_proc = None
        self.stems_loading = False
        self.view = 'all'
        self.whole = 0
        self._resume_after = None
        self._keep_settings = False
        self._build()
        self.refresh_sidebar()
        self.refresh()
        g = self.settings.value('geometry')
        if g:
            self.restoreGeometry(g)
        else:
            scr = QApplication.primaryScreen().availableGeometry()
            self.resize(min(1280, scr.width() - 40), min(860, scr.height() - 30))
        s = self.settings.value('splitter')
        if s:
            self.vsplit.restoreState(s)
        self.timer = QTimer(self, interval=33, timeout=self._tick)
        self.timer.start()
        self.status('Engine: ' + self.player.engine_name + ('' if 'Rubber' in self.player.engine_name else
                    '  (Rubber Band unavailable: %s)' % engine_problem()))
        self.engine_lbl.setText(self.player.engine_name)
        self.setWindowTitle('%s %s' % (APP, __version__))
        self.ver_lbl = QLabel('Tempo %s' % __version__, objectName='soft')
        self.ver_lbl.setContentsMargins(0, 0, 10, 0)
        self.ver_lbl.setToolTip('Click Updates to check for a newer version')
        self.statusBar().addPermanentWidget(self.ver_lbl)
        self.click_btn.setChecked(self.settings.value('click', 'false') in (True, 'true'))
        self._set_countin(int(self.settings.value('countin', 0) or 0))
        QTimer.singleShot(2500, self._queue_analysis)
        self._update_sync_btn()
        self.sync_timer = QTimer(self, interval=10000, timeout=self._poll_sync)
        self.sync_timer.start()
        QTimer.singleShot(1200, self._poll_sync)
        if self._sync_missing:
            self.status('Sync folder not found. Is Google Drive (or your sync app) running? Working offline for now.')
        last = float(self.settings.value('update_check', 0) or 0)
        if time.time() - last > 20 * 3600:
            QTimer.singleShot(4000, lambda: self.check_updates(manual=False))
        self._build_stems_ui()
        self._update_player_ui()
        self._output_box = None  # the open "switch output?" question
        self._output_asked = self._output_kept = None  # the output it is about / the one last turned down
        self.bus.output.connect(self._on_output)
        self.output_watch = devices.Watcher(lambda: self.player.device, self.bus.output.emit)

    # ---------- layout ----------
    def _build(self):
        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)
        logo = QLabel('  Tempo  ')
        logo.setStyleSheet('font-size: 24px; font-weight: 800;')
        tb.addWidget(logo)
        for text, fn in (('Add songs…', self.add_files), ('Add folder…', self.add_folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            tb.addWidget(b)
        sp = QWidget()
        sp.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(sp)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search title, artist, tags…')
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(300)
        self.search.textChanged.connect(lambda: self.refresh())
        tb.addWidget(self.search)
        self.ly_btn = QPushButton('Side panel', checkable=True)
        self.ly_btn.setToolTip('Show or hide lyrics and instruments')
        self.ly_btn.toggled.connect(self._toggle_lyrics)
        tb.addWidget(self.ly_btn)
        self.sync_btn = QPushButton('Sync')
        self.sync_btn.clicked.connect(self.open_sync)
        tb.addWidget(self.sync_btn)
        self.upd_btn = QPushButton('Updates')
        self.upd_btn.setToolTip('Tempo %s. Check for a newer version.' % __version__)
        self.upd_btn.clicked.connect(lambda: self.check_updates(manual=True))
        tb.addWidget(self.upd_btn)

        root = QWidget(objectName='root')
        self.setCentralWidget(root)
        lay = QHBoxLayout(root)
        lay.setContentsMargins(20, 14, 20, 16)
        hsplit = QSplitter(Qt.Horizontal)
        lay.addWidget(hsplit)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        self.sidebar = Sidebar()
        self.sidebar.currentItemChanged.connect(self._view_changed)
        self.sidebar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self._sidebar_menu)
        self.sidebar.dropped.connect(lambda cid, ids: (self.lib.add_to_collection(cid, ids), self.refresh_sidebar(),
                                                       self.status('Added to collection')))
        self.sidebar.files_dropped.connect(lambda cid, paths: self._add_paths(
            paths, 'collection:%d' % cid if cid is not None else 'all'))
        sl.addWidget(self.sidebar)
        nb = QPushButton('+ New collection')
        nb.clicked.connect(self.new_collection)
        sl.addWidget(nb)
        side.setMinimumWidth(190)
        hsplit.addWidget(side)

        self.vsplit = QSplitter(Qt.Vertical)
        hsplit.addWidget(self.vsplit)
        self.side_tabs = QTabWidget()
        self.side_tabs.setMinimumWidth(240)
        self.side_tabs.addTab(self._build_lyrics(), 'Lyrics')
        inst = QWidget()
        self.stems_lay = QVBoxLayout(inst)
        self.stems_lay.setContentsMargins(12, 12, 12, 12)
        self.side_tabs.addTab(inst, 'Instruments')
        self.side_tabs.setCurrentIndex(int(self.settings.value('side_tab', 0) or 0))
        self.side_tabs.currentChanged.connect(lambda i: self.settings.setValue('side_tab', i))
        self.ly_panel = self.side_tabs
        hsplit.addWidget(self.side_tabs)
        hsplit.setStretchFactor(1, 1)
        hsplit.setStretchFactor(2, 0)
        scr_w = QApplication.primaryScreen().availableGeometry().width()
        hsplit.setSizes([190, 1000, 300 if scr_w >= 1400 else 260])
        show = self.settings.value('lyrics', 'true') in (True, 'true')
        self.ly_btn.setChecked(show)
        self.ly_panel.setVisible(show)

        self.model = SongModel()
        self.proxy = QSortFilterProxyModel()
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(Qt.UserRole)
        self.table = SongTable()
        self.table.setModel(self.proxy)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QAbstractItemView.DragOnly)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)
        h.setStretchLastSection(False)
        for c, w in enumerate([34, 300, 130, 64, 50, 64, 110, 96]):
            self.table.setColumnWidth(c, w)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.setMinimumSectionSize(30)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.doubleClicked.connect(lambda i: self.open_song(self._row(i)['id']))
        self.table.clicked.connect(self._table_clicked)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.empty = QLabel('Your library is empty.\nClick “Add songs…” or “Add folder…”, or drop audio files here.')
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName('soft')
        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.table)
        tl.addWidget(self.empty)
        self.vsplit.addWidget(tw)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self._build_player())
        self.vsplit.addWidget(scroll)
        scr_h = QApplication.primaryScreen().availableGeometry().height()
        self.vsplit.setSizes([230, 490] if scr_h >= 880 else [150, 500])
        self.setAcceptDrops(True)

        for key, fn in ((Qt.Key_Space, self.toggle), (Qt.Key_Left, lambda: self.seek_rel(-5)),
                        (Qt.Key_Right, lambda: self.seek_rel(5)), (Qt.Key_BracketLeft, lambda: self.nudge_speed(-5)),
                        (Qt.Key_BracketRight, lambda: self.nudge_speed(5)), (Qt.Key_A, self.set_a),
                        (Qt.Key_B, self.set_b), (Qt.Key_L, self.toggle_loop)):
            QShortcut(QKeySequence(key), self, activated=fn)
        QShortcut(QKeySequence.Find, self, activated=self.search.setFocus)
        QShortcut(QKeySequence(Qt.Key_PageDown), self, activated=lambda: self.jump_section(1))
        QShortcut(QKeySequence(Qt.Key_PageUp), self, activated=lambda: self.jump_section(-1))
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self, activated=self._enter_pressed)

    def _build_player(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 6, 12, 4)
        v.setSpacing(8)
        head = QHBoxLayout()
        tv = QVBoxLayout()
        tv.setSpacing(0)
        trow = QHBoxLayout()
        trow.setSpacing(10)
        self.title_lbl = QLabel('No song loaded', objectName='title')
        trow.addWidget(self.title_lbl)
        self.stems_badge = QPushButton(objectName='badge')
        self.stems_badge.setIcon(make_icon('stems', LOOP, 16))
        self.stems_badge.setIconSize(QSize(14, 14))
        self.stems_badge.setCursor(Qt.PointingHandCursor)
        self.stems_badge.clicked.connect(self._show_instruments)
        self.stems_badge.hide()
        trow.addWidget(self.stems_badge, 0, Qt.AlignVCenter)
        trow.addStretch(1)
        self.sub_lbl = QLabel('Double-click a song to open it.', objectName='soft')
        tv.addLayout(trow)
        tv.addWidget(self.sub_lbl)
        head.addLayout(tv, 1)
        self.engine_lbl = QLabel('', objectName='soft')
        head.addWidget(self.engine_lbl, 0, Qt.AlignRight | Qt.AlignTop)
        v.addLayout(head)

        self.wave = Waveform()
        self.wave.seek.connect(self.seek)
        self.wave.loop_selected.connect(lambda a, b: self.set_loop(a, b, True, jump=True))
        self.wave.section_clicked.connect(self._section_play)
        self.wave.section_loop.connect(self._section_loop)
        self.wave.section_moved.connect(self._section_move)
        self.wave.section_menu.connect(self._section_menu)
        self.wave.find_sections.connect(self.find_sections)
        v.addWidget(self.wave)

        tr = QHBoxLayout()
        self.icons = {k: make_icon(k, '#ffffff' if k in ('play', 'pause') else INK) for k in ('play', 'pause', 'back', 'fwd')}
        self.back_btn = QPushButton(objectName='round', clicked=lambda: self.seek_rel(-5))
        self.play_btn = QPushButton(objectName='play', clicked=self.toggle)
        self.fwd_btn = QPushButton(objectName='round', clicked=lambda: self.seek_rel(5))
        self._shown_playing = None
        for b, k, px in ((self.back_btn, 'back', 30), (self.play_btn, 'play', 30), (self.fwd_btn, 'fwd', 30)):
            b.setIcon(self.icons[k])
            b.setIconSize(QSize(px, px))
        self.back_btn.setToolTip('Back 5 s (←)')
        self.fwd_btn.setToolTip('Forward 5 s (→)')
        self.play_btn.setToolTip('Play / pause (Space)')
        self.time_lbl = QLabel('0:00 / 0:00', objectName='time')
        for x in (self.back_btn, self.play_btn, self.fwd_btn):
            tr.addWidget(x)
        tr.addSpacing(8)
        tr.addWidget(self.time_lbl)
        tr.addSpacing(12)
        self.click_btn = QPushButton('Click', checkable=True)
        self.click_btn.setToolTip('Metronome click on every beat of the song, in time at any speed')
        self.click_btn.toggled.connect(self._toggle_click)
        tr.addWidget(self.click_btn)
        self.countin_btn = QPushButton('Count-in', checkable=True)
        self.countin_btn.setToolTip('One bar of clicks before the music starts')
        m = QMenu(self.countin_btn)
        self.countin_actions = []
        for i, label in enumerate(('Off', 'Before playing', 'Before playing and every loop repeat')):
            act = m.addAction(label)
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, i=i: self._set_countin(i))
            self.countin_actions.append(act)
        self.countin_btn.setMenu(m)
        tr.addWidget(self.countin_btn)
        tr.addStretch(1)
        self.vol = QSlider(Qt.Horizontal, minimum=0, maximum=100, value=90)
        self.vol.setToolTip('Volume')
        self.vol.setFixedWidth(110)
        self.vol.valueChanged.connect(lambda x: setattr(self.player, 'volume', x / 100))
        tr.addWidget(self.vol)
        self.export_btn = QPushButton('Export…', clicked=self.export)
        self.export_btn.setToolTip('Export the song as an audio file with your speed, pitch and instrument mix')
        self.sheet_btn = QPushButton('Lead sheet', clicked=self.open_lead_sheet)
        self.sheet_btn.setToolTip('The bars and chords of every section, following the music')
        tr.addSpacing(10)
        tr.addWidget(self.sheet_btn)
        tr.addWidget(self.export_btn)
        v.addLayout(tr)

        self.ctl_row = QBoxLayout(QBoxLayout.LeftToRight)
        self.ctl_row.setSpacing(12)
        self.ctl_row.addWidget(self._speed_box(), 1, Qt.AlignTop)
        mid = QVBoxLayout()
        mid.setSpacing(10)
        mid.addWidget(self._pitch_box())
        mid.addWidget(self._loop_box())
        mid.addStretch(1)
        self.ctl_row.addLayout(mid, 1)
        v.addLayout(self.ctl_row)
        v.addStretch(1)
        w.installEventFilter(self)
        self._player_w = w
        return w

    def eventFilter(self, obj, ev):
        if obj is getattr(self, '_player_w', None) and ev.type() == ev.Type.Resize:
            want = QBoxLayout.TopToBottom if obj.width() < 600 else QBoxLayout.LeftToRight
            if self.ctl_row.direction() != want:
                self.ctl_row.setDirection(want)
        return super().eventFilter(obj, ev)

    def _speed_box(self):
        g = QGroupBox('Speed')
        v = QVBoxLayout(g)
        top = QHBoxLayout()
        self.speed_lbl = QLabel('100%', objectName='big')
        top.addWidget(self.speed_lbl)
        top.addStretch(1)
        self.bpm_lbl = QLabel('', objectName='soft')
        top.addWidget(self.bpm_lbl, 0, Qt.AlignBottom)
        v.addLayout(top)
        self.speed_sl = QSlider(Qt.Horizontal, minimum=25, maximum=200, value=100)
        self.speed_sl.valueChanged.connect(lambda x: self.set_speed(x / 100, from_slider=True))
        v.addWidget(self.speed_sl)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.preset_btns = {}
        for i, p in enumerate([50, 60, 70, 75, 80, 90, 100, 110, 125, 150]):
            b = QPushButton('%d%%' % p, checkable=True)
            b.clicked.connect(lambda _=False, p=p: self.set_speed(p / 100))
            self.preset_btns[p] = b
            grid.addWidget(b, i // 5, i % 5)
        v.addLayout(grid)
        v.addStretch(1)
        return g

    def _pitch_box(self):
        g = QGroupBox('Pitch')
        v = QVBoxLayout(g)
        r = QHBoxLayout()
        self.p_down = QPushButton('−1', clicked=lambda: self._step_pitch(-1))
        self.p_val = QLabel('0')
        self.p_val.setStyleSheet('font-size: 24px; font-weight: 700; min-width: 44px;')
        self.p_val.setAlignment(Qt.AlignCenter)
        self.p_up = QPushButton('+1', clicked=lambda: self._step_pitch(1))
        self.p_name = QLabel('original key', objectName='soft')
        for x in (self.p_down, self.p_val, self.p_up, self.p_name):
            r.addWidget(x)
        r.addStretch(1)
        v.addLayout(r)
        c = QHBoxLayout()
        c.addWidget(QLabel('Fine'))
        self.cents = QSlider(Qt.Horizontal, minimum=-50, maximum=50, value=0)
        self.cents.valueChanged.connect(lambda x: self.set_pitch(self.whole + x / 100))
        self.cents_lbl = QLabel('0 ¢')
        self.cents_lbl.setMinimumWidth(44)
        c.addWidget(self.cents, 1)
        c.addWidget(self.cents_lbl)
        rb = QPushButton('Reset', clicked=self._reset_pitch)
        c.addWidget(rb)
        v.addLayout(c)
        return g

    def _cents(self):
        return self.cents.value() / 100

    def _step_pitch(self, d):
        self.whole = max(-12, min(12, self.whole + d))
        self.set_pitch(self.whole + self._cents())

    def _reset_pitch(self):
        self.whole = 0
        self.cents.blockSignals(True)
        self.cents.setValue(0)
        self.cents.blockSignals(False)
        self.set_pitch(0)

    def _loop_box(self):
        g = QGroupBox('Loop')
        v = QVBoxLayout(g)
        r = QHBoxLayout()
        self.a_btn = QPushButton('Set A', clicked=self.set_a)
        self.b_btn = QPushButton('Set B', clicked=self.set_b)
        self.loop_btn = QPushButton('Loop off', objectName='loopOn', checkable=True, clicked=self.toggle_loop)
        self.toa_btn = QPushButton('To A', clicked=lambda: self.seek(self.loop_a or 0))
        self.toa_btn.setToolTip('Back to the start of the loop')
        clr = QPushButton('Clear', clicked=lambda: self.set_loop(None, None, False))
        for x in (self.a_btn, self.b_btn):
            r.addWidget(x, 1)
        r2 = QHBoxLayout()
        for x in (self.loop_btn, self.toa_btn, clr):
            r2.addWidget(x, 1)
        v.addLayout(r)
        v.addLayout(r2)
        return g

    # ---------- updates ----------
    def check_updates(self, manual=True):
        if self.update_rel and manual:
            self._offer_update(self.update_rel)
            return
        if manual:
            self.status('Checking for updates…')

        def work():
            try:
                rel = updater.find_update()
                self.bus.update_info.emit(rel, '', manual)
            except Exception as e:
                self.bus.update_info.emit(None, str(e) or type(e).__name__, manual)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_info(self, rel, err, manual):
        if err:
            if manual:
                QMessageBox.information(self, 'Updates', 'Could not check for updates.\n\n' + err)
            return
        self.settings.setValue('update_check', time.time())
        tag = rel.get('tag_name', '')
        if not updater.is_newer(tag):
            if manual:
                QMessageBox.information(self, 'Updates', 'You have the latest version (%s).' % __version__)
            return
        if not rel.get('_plan'):
            if manual:
                QMessageBox.information(self, 'Updates', 'Tempo %s is out, but it is not available for this type of '
                                        'computer yet. You can keep using %s.' % (tag.lstrip('v'), __version__))
            return
        self.update_rel = rel
        self.upd_btn.setText('Update available')
        self.upd_btn.setStyleSheet('background: %s; border-color: %s; color: white;' % (ACC, ACC))
        self.status('Tempo %s is available. Click “Update available” to install it.' % tag.lstrip('v'))
        if manual:
            self._offer_update(rel)

    def _offer_update(self, rel):
        tag = rel.get('tag_name', '').lstrip('v')
        kind = rel['_plan']
        size = updater.size_of(rel, kind)
        how = {'code': 'A quick update (%s). Tempo restarts by itself in a few seconds.',
               'source': 'Download: %s. Tempo updates itself and restarts.',
               'full': 'This version includes new built-in parts, so the whole app is downloaded (%s). '
                       'Tempo then replaces itself and restarts.'}[kind] % _size(size)
        if UpdateDialog(self, tag, __version__, rel.get('_changes') or [], how).exec() != QDialog.Accepted:
            return
        dlg = QProgressDialog('Updating to Tempo %s…' % tag, None, 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self._upd_dlg = dlg
        bus = Bus(self)
        bus.progress.connect(lambda f: dlg.setValue(int(f * 100)))
        self._upd_bus = bus

        def work():
            try:
                if kind == 'code':
                    updater.install_code_update(rel, bus.progress.emit)
                    self.bus.update_done.emit('restart', '')
                elif kind == 'source':
                    updater.install_source_update(rel, bus.progress.emit)
                    self.bus.update_done.emit('restart', '')
                else:
                    cmd = updater.prepare_full_update(rel, bus.progress.emit)
                    self.bus.update_done.emit('full:' + json.dumps(cmd), '')
            except Exception as e:
                self.bus.update_done.emit('', str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_done(self, what, err):
        try:
            self._upd_dlg.close()
        except Exception:
            pass
        if err:
            QMessageBox.warning(self, 'Update failed', err + '\n\nYou can also download it from ' + updater.RELEASES)
            return
        self.status('Restarting with the new version…')
        QApplication.processEvents()
        if what.startswith('full:'):
            updater.launch_detached(json.loads(what[5:]))
            self.close()
        elif what == 'restart':
            self.close()
            updater.restart()

    # ---------- song sections ----------
    SECTION_NAMES = ['Intro', 'Verse 1', 'Verse 2', 'Verse 3', 'Pre-chorus', 'Chorus', 'Bridge', 'Solo',
                     'Instrumental', 'Outro']

    def _sections(self):
        return list(self.wave.sections)

    def _refresh_sections(self):
        s = self.song
        if not s:
            self.wave.set_sections([], '')
            self._refresh_sheet()
            return
        if self.wave.finding and getattr(self, '_finding_sid', None) != s['id']:
            self.wave.set_finding(False)
        self._finding_sid = s['id']
        mine = self.ly_song == s['id']
        items, src = sections_mod.for_song(
            s, self.ly_lines if mine else None, self.ly_synced if mine else False,
            self.ly_offset if mine else 0.0, self._analysis_of(s), self.player.duration)
        self.wave.set_sections(items, src)
        self._refresh_sheet()

    def _save_sections(self, items):
        if not self.song:
            return
        items = sorted(({'t': round(max(0.0, float(i['t'])), 2), 'name': i['name']} for i in items),
                       key=lambda d: d['t'])
        self.lib.update(self.song['id'], sections=json.dumps({'edited': True, 'items': items}))
        self.song = self.lib.get(self.song['id'])
        self._refresh_sections()

    def _section_bounds(self, i):
        secs = self._sections()
        a = secs[i]['t']
        b = secs[i + 1]['t'] if i + 1 < len(secs) else self.player.duration
        return a, b

    def _section_play(self, i):
        if 0 <= i < len(self._sections()):
            self.seek(self._sections()[i]['t'])
            if not self.player.playing:
                self.toggle()

    def _section_loop(self, i):
        if 0 <= i < len(self._sections()):
            a, b = self._section_bounds(i)
            self.set_loop(a, b, True, jump=True)
            if not self.player.playing:
                self.toggle()
            self.status('Looping %s' % self._sections()[i]['name'])

    def _section_move(self, i, t):
        secs = self._sections()
        if 0 <= i < len(secs):
            secs[i] = dict(secs[i], t=t)
            self._save_sections(secs)

    def _section_menu(self, i, t, pos):
        secs = self._sections()
        m = QMenu(self)
        if 0 <= i < len(secs):
            name = secs[i]['name']
            m.addAction('Play from %s' % name, lambda: self._section_play(i))
            m.addAction('Loop %s' % name, lambda: self._section_loop(i))
            m.addSeparator()
            m.addAction('Rename…', lambda: self._section_rename(i))
            m.addAction('Delete marker', lambda: self._save_sections([x for k, x in enumerate(secs) if k != i]))
            m.addSeparator()
        m.addAction('Add marker at %s' % fmt(t), lambda: self._section_add(t))
        if self.wave.sec_source in ('', 'audio'):
            m.addAction('Find sections in the music' if not secs else 'Find sections again', self.find_sections)
        if sections_mod.stored(self.song) is not None:
            m.addAction('Reset to automatic sections', self._section_reset)
        m.exec(pos)

    def find_sections(self):
        if not self.song:
            return
        self.wave.set_finding(True)
        self.analyzer.add(self.song['id'], self.song['path'], urgent=True, sections=True)
        self.status('Finding the sections of “%s”…' % (self.song['title'] or 'this song'))

    def _ask_section_name(self, title, current=''):
        names = list(self.SECTION_NAMES)
        if current and current not in names:
            names.insert(0, current)
        name, ok = QInputDialog.getItem(self, title, 'Name', names, names.index(current) if current in names else 0,
                                        True)
        return name.strip() if ok and name.strip() else None

    def _section_rename(self, i):
        secs = self._sections()
        name = self._ask_section_name('Rename section', secs[i]['name'])
        if name:
            secs[i] = dict(secs[i], name=name)
            self._save_sections(secs)

    def _section_add(self, t):
        name = self._ask_section_name('Add a section marker')
        if name:
            self._save_sections(self._sections() + [{'t': t, 'name': name}])

    def _section_reset(self):
        if self.song:
            self.lib.update(self.song['id'], sections='')
            self.song = self.lib.get(self.song['id'])
            self._refresh_sections()
            self.status('Sections are automatic again')

    def jump_section(self, d):
        secs = self._sections()
        if not secs or not self.song:
            return
        pos = self.player.position()
        starts = [x['t'] for x in secs]
        if d > 0:
            nxt = [t for t in starts if t > pos + 0.5]
            if nxt:
                self.seek(nxt[0])
        else:
            prev = [t for t in starts if t < pos - 1.5]
            self.seek(prev[-1] if prev else 0.0)

    # ---------- beat, tempo and key ----------
    def _analysis_of(self, song):
        try:
            a = json.loads(song.get('analysis') or '{}')
        except ValueError:
            a = {}
        return a if (a.get('version') or 0) >= analysis.VERSION else None

    def _queue_analysis(self):
        for r in self.lib.songs('all'):
            if not self._analysis_of(r) and os.path.exists(r['path']):
                self.analyzer.add(r['id'], r['path'])

    def _apply_analysis(self):
        s = self.song
        a = self._analysis_of(s) if s else None
        if not a:
            self.player.set_beats([], 0, s.get('bpm') if s else None)
            if s:
                self.analyzer.add(s['id'], s['path'], urgent=True)
                self.status('Finding the beat and key of “%s”…' % (s['title'] or 'this song'))
            return
        beats, down = analysis.beats_for(a, s.get('bpm'))
        self.player.set_beats(beats, down, s.get('bpm') or a.get('bpm'))

    def _on_analyzed(self, sid, res, err):
        if not res:
            if sid in self._sheet_busy:
                self._sheet_busy.discard(sid)
                self._sheet_error[sid] = err
                redo = self._sheet_redo.pop(sid, None)
                self._refresh_sheet()
                if redo:
                    self._sheet_redone(sid, err)
                    return
            if self.song and self.song['id'] == sid:
                self.status('Could not find the beat: ' + err)
            return
        s = self.lib.get(sid)
        if not s:
            return
        try:
            old = json.loads(s.get('analysis') or '{}')
        except ValueError:
            old = {}
        if 'segments' not in res and old.get('segments'):
            res = dict(res, segments=old['segments'])
        failed = res.pop('sheet_error', None)
        redo, made = None, 'sheet' in res
        if 'sheet' in res or failed:
            self._sheet_busy.discard(sid)
            self._sheet_error[sid] = failed
            redo = self._sheet_redo.pop(sid, None)
            took = self.analyzer.took.pop(sid, None)
            if took and s['duration']:  # for the time left of the next song
                self.settings.setValue('sheet_speed_split' if took[1] else 'sheet_speed', took[0] / s['duration'])
        if 'sheet' not in res and old.get('sheet'):  # its tempo and beats go with the lead sheet
            res = dict(res, **{k: old[k] for k in ('sheet', 'bpm', 'beats', 'downbeat') if k in old})
        fields = {'analysis': json.dumps(res)}
        if redo and not redo[0] and not failed:
            fields.update(sheet_changes.swap_corrections(s, {}))
        elif made and not failed and (old.get('sheet') or {}).get('bar1') is not None:
            mine = sheet_changes.stored(s)
            if mine.get('shift'):
                mine['shift'] = sheet_changes.same_shift(old.get('sheet') or {}, res['sheet'], mine)
                fields['leadsheet'] = json.dumps(mine)
        if res.get('bpm') and (not s['bpm'] or s['bpm'] == old.get('bpm')):  # not a tempo you typed yourself
            fields['bpm'] = res['bpm']
        if not (s['key'] or '').strip() and res.get('key'):
            fields['key'] = res['key']
        self.lib.update(sid, ('bpm', 'key'), **fields)
        if self.song and self.song['id'] == sid:
            self.song = self.lib.get(sid)
            self._apply_analysis()
            self._update_title()
            self._refresh_sections()
            if 'segments' in res and self.wave.finding:
                self.wave.set_finding(False)
                self.status('Found %d sections' % len(res['segments']) if res['segments'] else
                            'No clear sections found in this song')
            else:
                self.status('“%s”: %s, %g BPM' % (self.song['title'] or 'Song', self.song['key'] or '?',
                                                    self.song['bpm'] or 0))
        if redo:
            lost = self.sheet['lost'] if redo[0] and self.sheet and self.song and self.song['id'] == sid else 0
            self._sheet_redone(sid, failed, lost if lost > redo[1] else 0)
        self._refresh_later.start()

    def _toggle_click(self, on):
        self.player.set_click(on)
        self.settings.setValue('click', 'true' if on else 'false')
        if on and not len(self.player.beats) and self.song:
            self.status('Still finding the beat… the click starts as soon as it is found.')

    def _set_countin(self, mode):
        self.player.set_countin(mode)
        self.settings.setValue('countin', mode)
        for i, act in enumerate(self.countin_actions):
            act.setChecked(i == mode)
        self.countin_btn.setChecked(mode > 0)
        self.countin_btn.setToolTip(('One bar of clicks before the music starts (off)',
                                     'One bar of clicks before playing',
                                     'One bar of clicks before playing and before every loop repeat')[mode])

    # ---------- status ----------
    def status(self, text):
        self.statusBar().showMessage(text, 8000)

    # ---------- library views ----------
    def refresh_sidebar(self):
        cur = self.view
        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        for label, key in (('All songs', 'all'), ('Favorites', 'favorites'), ('Recently played', 'recent')):
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, key)
            self.sidebar.addItem(it)
        hdr = QListWidgetItem('Collections')
        hdr.setFlags(Qt.NoItemFlags)
        hdr.setForeground(QColor(SOFT))
        f = QFont()
        f.setBold(True)
        hdr.setFont(f)
        self.sidebar.addItem(hdr)
        for c in self.lib.collections():
            it = QListWidgetItem('%s   %d' % (c['name'], c['n']))
            it.setData(Qt.UserRole, 'collection:%d' % c['id'])
            it.setToolTip('Drag songs here to add them')
            self.sidebar.addItem(it)
        for i in range(self.sidebar.count()):
            if self.sidebar.item(i).data(Qt.UserRole) == cur:
                self.sidebar.setCurrentRow(i)
                break
        else:
            self.sidebar.setCurrentRow(0)
            self.view = 'all'
        self.sidebar.blockSignals(False)

    def _view_changed(self, it, _prev=None):
        if it and it.data(Qt.UserRole):
            self.view = it.data(Qt.UserRole)
            self.refresh()

    def refresh(self):
        rows = self.lib.songs(self.view, self.search.text())
        self.model.playing_id = self.song['id'] if self.song else None
        self.model.set_rows(rows)
        if self.view.startswith('collection:') or self.view == 'recent':
            self.proxy.sort(-1)
        has = bool(rows) or bool(self.search.text()) or self.view != 'all'
        self.table.setVisible(has)
        self.empty.setVisible(not has)

    def _row(self, proxy_idx):
        return self.model.rows[self.proxy.mapToSource(proxy_idx).row()]

    def _selected(self):
        return [self._row(i) for i in self.table.selectionModel().selectedRows()]

    def _table_clicked(self, idx):
        if idx.column() == 0:
            r = self._row(idx)
            self.lib.update(r['id'], favorite=0 if r['favorite'] else 1)
            self.refresh()

    def _table_menu(self, pt):
        rows = self._selected()
        if not rows:
            return
        ids = [r['id'] for r in rows]
        m = QMenu(self)
        m.addAction('Open', lambda: self.open_song(ids[0]))
        if len(rows) == 1:
            m.addAction('Edit details…', lambda: self.edit_song(ids[0]))
        fav = not all(r['favorite'] for r in rows)
        m.addAction('Add to favorites' if fav else 'Remove from favorites',
                    lambda: ([self.lib.update(i, favorite=int(fav)) for i in ids], self.refresh()))
        cm = m.addMenu('Add to collection')
        for c in self.lib.collections():
            cm.addAction(c['name'], lambda cid=c['id']: (self.lib.add_to_collection(cid, ids), self.refresh_sidebar()))
        cm.addSeparator()
        cm.addAction('New collection…', lambda: self.new_collection(ids))
        if self.view.startswith('collection:'):
            cid = int(self.view.split(':')[1])
            m.addAction('Remove from this collection',
                        lambda: (self.lib.remove_from_collection(cid, ids), self.refresh_sidebar(), self.refresh()))
            if len(ids) == 1:
                m.addAction('Move up', lambda: (self.lib.move_in_collection(cid, ids[0], -1), self.refresh()))
                m.addAction('Move down', lambda: (self.lib.move_in_collection(cid, ids[0], 1), self.refresh()))
        m.addSeparator()
        if len(rows) == 1:
            m.addAction('Show file in folder', lambda: reveal(rows[0]['path']))
            if stem_names(rows[0]):
                m.addAction('Show separated instruments', lambda: self._open_stems_folder(ids[0]))
        m.addAction('Remove from library', lambda: self.remove_songs(ids))
        m.exec(self.table.viewport().mapToGlobal(pt))

    def _sidebar_menu(self, pt):
        it = self.sidebar.itemAt(pt)
        key = it.data(Qt.UserRole) if it else None
        if not key or not str(key).startswith('collection:'):
            return
        cid = int(key.split(':')[1])
        name = it.text().rsplit('   ', 1)[0]
        m = QMenu(self)
        m.addAction('Rename…', lambda: self._rename_collection(cid, name))
        m.addAction('Delete collection', lambda: self._delete_collection(cid, name))
        m.exec(self.sidebar.mapToGlobal(pt))

    def _rename_collection(self, cid, name):
        n, ok = QInputDialog.getText(self, 'Rename collection', 'Name', text=name)
        if ok and n.strip():
            if not self.lib.rename_collection(cid, n):
                QMessageBox.information(self, 'Rename collection', 'You already have a collection called “%s”. '
                                        'Choose another name.' % n.strip())
            self.refresh_sidebar()

    def _delete_collection(self, cid, name):
        if QMessageBox.question(self, 'Delete collection', 'Delete “%s”? The songs stay in your library.' % name) == QMessageBox.Yes:
            self.lib.delete_collection(cid)
            self.view = 'all'
            self.refresh_sidebar()
            self.refresh()

    def new_collection(self, ids=None):
        n, ok = QInputDialog.getText(self, 'New collection', 'Name (for example a student, a book or an exam)')
        if ok and n.strip():
            cid = self.lib.create_collection(n)
            if ids:
                self.lib.add_to_collection(cid, ids)
            self.refresh_sidebar()

    def edit_song(self, sid):
        s = self.lib.get(sid)
        d = InfoDialog(self, s, self.lib.all_tags())
        if d.exec():
            self.lib.update(sid, **d.values())
            if self.song and self.song['id'] == sid:
                self.song = self.lib.get(sid)
                self._update_title()
                self._apply_analysis()
            self.refresh()

    def remove_songs(self, ids):
        if QMessageBox.question(self, 'Remove from library',
                                'Remove %d song%s from the library? The files on your computer are not deleted%s.'
                                % (len(ids), '' if len(ids) == 1 else 's',
                                   ' (files in the sync folder stay there, and Tempo won\'t add them again)'
                                   if self.sync else '')) == QMessageBox.Yes:
            self.lib.remove(ids)
            loading = self._pending[0]['id'] if self._pending else None
            if loading in ids or (loading is None and self.song and self.song['id'] in ids):
                self._close_song()  # when another song is loading, that one takes its place
            self.refresh_sidebar()
            self.refresh()

    # ---------- adding songs ----------
    def add_files(self):
        exts = ' '.join('*' + e for e in sorted(audio.AUDIO_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, 'Add songs', self.settings.value('lastdir', ''), 'Audio (%s)' % exts)
        if files:
            self.settings.setValue('lastdir', os.path.dirname(files[0]))
            self._add_paths(files)

    def add_folder(self):
        d = QFileDialog.getExistingDirectory(self, 'Add a folder of songs', self.settings.value('lastdir', ''))
        if d:
            self.settings.setValue('lastdir', d)
            self._add_paths([d])

    def _add_paths(self, paths, target=None):
        self.status('Adding songs…')
        db_path = os.path.join(data_dir(), 'library.sqlite')
        target = target or self.view

        sync = self.sync
        if sync:
            self.status('Adding songs and copying them into your sync folder…')

        def work():
            ids, failed = [], []
            try:
                lib = Library(db_path, sync)
                ids, failed = lib.add_paths(paths)
                if target.startswith('collection:') and ids:
                    lib.add_to_collection(int(target.split(':')[1]), ids)
            except Exception as e:
                failed.append(('', e))
            self.bus.added.emit(len(ids), failed)

        threading.Thread(target=work, daemon=True).start()

    def _on_added(self, n, failed):
        self.refresh_sidebar()
        self.refresh()
        self.status('Added %d song%s' % (n, '' if n == 1 else 's'))
        self._queue_analysis()
        if failed:
            lines = []
            for path, e in failed[:8]:
                why = 'the disk is full' if getattr(e, 'errno', None) == errno.ENOSPC else getattr(e, 'strerror', None) or str(e)
                lines.append(': '.join(x for x in (os.path.basename(path), why or type(e).__name__) if x))
            if len(failed) > len(lines):
                lines.append('and %d more' % (len(failed) - len(lines)))
            QMessageBox.warning(self, 'Add songs', 'Some songs could not be added:\n\n' + '\n'.join(lines))

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._add_paths(paths)

    # ---------- loading ----------
    def open_song(self, sid, autoplay=True):
        s = self.lib.get(sid)
        if not s:
            return
        if not os.path.exists(s['path']):
            QMessageBox.warning(self, 'File not found', 'This file has been moved or deleted:\n' + s['path'])
            return
        self.player.pause()
        self.load_token += 1
        tok = self.load_token
        self.title_lbl.setText(s['title'] or 'Untitled')
        self.sub_lbl.setText('Loading…')
        sr = self.player.sr
        stem_dir = self._stem_dir(sid)
        stem_names = json.loads(s['stems']) if s['stems'] else []

        def work():
            # The song itself first, so it can play straight away; the separated instruments are read
            # afterwards (all at once, one ffmpeg each) and switched in when they are ready.
            try:
                a = audio.decode_compact(s['path'], sr)
                self.bus.loaded.emit(tok, a, {}, audio.peaks(a, waveform.columns(len(a) / sr)))
            except Exception as e:
                self.bus.load_failed.emit(tok, str(e))
                return
            files = [(n, audio.find_stem(stem_dir, n)) for n in stem_names]
            files = [(n, f) for n, f in files if f]
            stems = {}

            def one(n, f):
                try:
                    stems[n] = audio.decode_compact(f, sr)
                except Exception:
                    pass

            threads = [threading.Thread(target=one, args=nf, daemon=True) for nf in files]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.bus.stems_loaded.emit(tok, {n: stems[n] for n, _ in files if n in stems})

        self._pending = (s, autoplay)
        threading.Thread(target=work, daemon=True).start()

    def _close_song(self):
        """Back to an empty player: the open song is no longer in the library."""
        self.player.pause()
        self.load_token += 1
        self.ly_token += 1
        self.song = self.main_audio = self._pending = self.ly_song = None
        self.stems, self.stems_loading = {}, False
        self.player.load(np.zeros((0, 2), dtype=np.float32))
        self.player.set_beats([])
        self.wave.set_data(None, 0.0)
        self.set_loop(None, None, False)
        self.title_lbl.setText('No song loaded')
        self.sub_lbl.setText('Double-click a song to open it.')
        self.stems_badge.hide()
        self.ly_query.clear()
        self.ly_pick.hide()
        self._show_lyrics([], False, None)  # also empties the sections and the lead sheet
        self._build_stems_ui()
        self._update_player_ui()

    def _on_load_failed(self, tok, msg):
        if tok == self.load_token:
            self._pending = None
            self.sub_lbl.setText('Could not open this file: ' + msg)

    def _on_loaded(self, tok, a, stems, peaks):
        if tok != self.load_token:
            return
        (s, autoplay), self._pending = self._pending, None
        self.song = s
        self.main_audio = a
        self.stems = stems
        self.stems_loading = bool(stem_names(s)) and not stems
        self.player.load(a, stems)
        if s['duration'] is None or abs((s['duration'] or 0) - len(a) / self.player.sr) > 1:
            self.lib.update(s['id'], ('duration',), duration=len(a) / self.player.sr)
        self.wave.set_data(peaks, self.player.duration, keep_view=self._keep_settings)
        if not getattr(self, '_keep_settings', False):
            self.set_speed(1.0)
            self._reset_pitch()
            self.set_loop(None, None, False)
        self._keep_settings = False
        self._update_title()
        self._build_stems_ui()
        if self.ly_song != s['id']:
            self._lyrics_for_song()
        self._apply_analysis()
        self._refresh_sections()
        self.lib.mark_played(s['id'])
        self.refresh()
        resume, self._resume_after = self._resume_after, None
        if resume:
            self.player.seek(resume[0])
            autoplay = resume[1]
        if autoplay:
            if self.loop_on and self.loop_a is not None and not resume:
                self.player.seek(self.loop_a)
            self.player.play()
        self._update_player_ui()

    def _on_stems_loaded(self, tok, stems):
        if tok != self.load_token or not self.song:
            return
        self.stems_loading = False
        self.stems = stems
        self.player.set_stems(stems)
        self._build_stems_ui()
        self._update_title()

    def _update_title(self):
        s = self.song
        self.title_lbl.setText(s['title'] or 'Untitled')
        bits = [x for x in (s['artist'], s['key'], ('%g BPM' % s['bpm']) if s['bpm'] else '', s['tags']) if x]
        self.sub_lbl.setText('  ·  '.join(bits) or os.path.basename(s['path']))
        names = list(self.stems) if self.stems else stem_names(s)
        self.stems_badge.setVisible(bool(names))
        if names:
            self.stems_badge.setText('%d instruments' % len(names))
            self.stems_badge.setToolTip('Split into %s. Click to open the mixer.' % stem_list_text(names))
        self._update_player_ui()

    def _show_instruments(self):
        if not self.ly_btn.isChecked():
            self.ly_btn.setChecked(True)
        self.side_tabs.setCurrentIndex(1)

    # ---------- transport ----------
    def toggle(self):
        if not self.song:
            rows = self._selected() or (self.model.rows[:1] if self.model.rows else [])
            if rows:
                self.open_song(rows[0]['id'])
            return
        if self.player.playing:
            self.player.pause()
        else:
            try:
                self.player.play()
                self.wave.follow()
            except Exception as e:
                QMessageBox.warning(self, 'Sound problem', 'Could not start the sound output:\n%s' % e)
        self._update_player_ui()

    # ---------- sound output ----------
    def _on_output(self, now, gone):
        """Every second: the output the computer uses now, and Tempo's own if it was disconnected."""
        p = self.player
        if p.stream is None:  # nothing playing through the old one, so no need to ask
            if p.device is None or now.key != p.device.key:
                self._close_output_box()
                self._switch_output()
            return
        lost = p.stream_lost() or (gone is not None and p.device is not None and gone.key == p.device.key)
        if lost:  # stay paused: music should not suddenly come out of the speakers
            self._close_output_box()
            old = p.device.name if p.device else ''
            if self._switch_output(resume=False):
                self.status('%s was disconnected. Press play to go on through %s.' % (
                    old or 'The sound output', p.device.name if p.device and p.device.name else 'the current output'))
            return
        if p.device is None or now.key == p.device.key:
            self._output_kept = None
            self._close_output_box()
            return
        if now.key == self._output_kept:
            return
        if self._output_box is not None:
            if now.key == self._output_asked:
                return
            self._close_output_box()
        if QApplication.activeModalWidget() is None:  # else ask once that window is closed
            self._ask_output(now)

    def _ask_output(self, now):
        box = QMessageBox(self)
        box.setWindowTitle('Sound output changed')
        box.setIcon(QMessageBox.Question)
        box.setTextFormat(Qt.PlainText)
        box.setText('Your computer now plays sound through %s.' % (now.name or 'another output'))
        box.setInformativeText('Tempo still uses %s. Switch Tempo too?' % (self.player.device.name or 'the previous one'))
        switch = box.addButton('Switch', QMessageBox.AcceptRole)
        box.addButton('Keep', QMessageBox.RejectRole)
        box.setDefaultButton(switch)
        box.setModal(False)  # playing goes on, and so do Space and the other keys
        box.setAttribute(Qt.WA_ShowWithoutActivating)
        self._output_box, self._output_asked = box, now.key

        def answered(_):
            if self._output_box is not box:
                return
            yes = box.clickedButton() is switch
            self._close_output_box()
            if yes:
                self._switch_output()
            else:
                self._output_kept = now.key
        box.finished.connect(answered)
        box.show()

    def _close_output_box(self):
        box, self._output_box, self._output_asked = self._output_box, None, None
        if box is not None:
            box.close()
            box.deleteLater()

    def _switch_output(self, resume=True):
        p = self.player
        self._output_kept = None
        opened = p.stream is not None
        try:
            p.switch_output(resume)
        except Exception as e:
            self.status('Could not switch the sound output: %s. Press play to try again.' % e)
            return False
        if opened and p.device and p.device.name:
            self.status('Now playing through %s' % p.device.name)
        return True

    def seek(self, t):
        self.player.seek(t)
        self.last_pos = t
        self.wave.follow()

    def _enter_pressed(self):
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):  # keep Enter working in the search boxes
            fw.returnPressed.emit()
            return
        if isinstance(fw, QPlainTextEdit):
            fw.insertPlainText('\n')
            return
        if self.song:
            self.seek(0.0)

    def seek_rel(self, d):
        if self.song:
            self.seek(max(0, min(self.player.duration, self.player.position() + d)))

    def set_speed(self, s, from_slider=False):
        s = max(0.25, min(2.0, round(s, 2)))
        self.player.set_speed(s)
        if not from_slider:
            self.speed_sl.blockSignals(True)
            self.speed_sl.setValue(int(round(s * 100)))
            self.speed_sl.blockSignals(False)
        self._update_player_ui()

    def nudge_speed(self, d):
        self.set_speed(round(self.player.speed * 100 + d) / 100)

    def set_pitch(self, semis):
        semis = max(-12.0, min(12.0, round(semis, 2)))
        self.player.set_pitch(semis)
        self._update_player_ui()

    # ---------- loops ----------
    def set_loop(self, a, b, on, jump=False):
        if a is not None and b is not None and b < a:
            a, b = b, a
        if a is not None and b is not None and b - a < 0.2:
            b = None
        self.loop_a, self.loop_b = a, b
        self.loop_on = bool(on and a is not None and b is not None)
        self.loop_count = 0
        self.player.set_loop(a, b) if self.loop_on else self.player.set_loop(None, None)
        if jump and self.loop_on:
            self.seek(a)
        self.wave.set_loop(a, b, self.loop_on)
        self._update_player_ui()

    def set_a(self):
        if self.song:
            self.set_loop(self.player.position(), self.loop_b, self.loop_b is not None)

    def set_b(self):
        if self.song:
            self.set_loop(self.loop_a or 0.0, self.player.position(), True)

    def toggle_loop(self):
        if self.loop_a is None or self.loop_b is None:
            self.status('Set A and B first, or drag across the waveform.')
            self.loop_btn.setChecked(False)
            return
        self.set_loop(self.loop_a, self.loop_b, not self.loop_on)

    # ---------- periodic UI ----------
    def _tick(self):
        p = self.player
        if p.error:
            self.status('Playback stopped: ' + p.error)
            p.error = ''
        pos = p.position()
        if self.loop_on and p.playing and pos < self.last_pos - 0.05:
            self.loop_count += 1
        self.last_pos = pos
        self.wave.set_pos(pos)
        self._tick_lyrics(pos)
        if self.sheet_win and self.sheet_win.isVisible():
            self.sheet_win.view.set_pos(pos)
            if self.song and self.sheet_win.busy.isVisible() and time.monotonic() - self._sheet_read > 0.25:
                self._sheet_read = time.monotonic()
                self._show_sheet_progress()
        if p.counting_in():
            self.time_lbl.setText('Count-in…')
        else:
            self.time_lbl.setText('%s / %s' % (fmt(pos), fmt(p.duration)))
        if self._shown_playing != p.playing:
            self._update_player_ui()

    def _update_player_ui(self):
        p = self.player
        pct = int(round(p.speed * 100))
        self.speed_lbl.setText('%d%%' % pct)
        for k, b in self.preset_btns.items():
            b.setChecked(k == pct)
        bpm = self.song['bpm'] if self.song else None
        self.bpm_lbl.setText(('%g → %d BPM' % (bpm, round(bpm * p.speed))) if bpm else '')
        semis = p.semis
        whole = self.whole
        self.p_val.setText('%+d' % whole if whole else '0')
        name = INTERVALS[min(12, abs(whole))]
        self.p_name.setText(name if whole == 0 else ('up a ' if whole > 0 else 'down a ') + name)
        self.cents_lbl.setText('%+d ¢' % self.cents.value() if self.cents.value() else '0 ¢')
        self.a_btn.setText('A  ' + fmt(self.loop_a, True) if self.loop_a is not None else 'Set A')
        self.b_btn.setText('B  ' + fmt(self.loop_b, True) if self.loop_b is not None else 'Set B')
        self.loop_btn.setChecked(self.loop_on)
        self.loop_btn.setText('Loop on' if self.loop_on else 'Loop off')
        if self._shown_playing != p.playing:
            self._shown_playing = p.playing
            self.play_btn.setIcon(self.icons['pause' if p.playing else 'play'])
            self.play_btn.setToolTip('Pause (Space)' if p.playing else 'Play (Space)')
        has = self.song is not None
        for w in (self.export_btn, self.sheet_btn, self.back_btn, self.fwd_btn):
            w.setEnabled(has)
        self._update_sheet_bar()

    # ---------- export ----------
    def _mix_summary(self):
        """(long text, short file-name part) describing the instrument mix, or ('', '') for the plain song."""
        src = self.player.src
        if not (src.use_stems and src.stems and getattr(self, 'stem_rows', None)):
            return '', ''
        rows = {n: r for n, r in self.stem_rows.items() if n in src.stems}
        solos = [n for n, (m, so, sl) in rows.items() if so.isChecked()]
        if solos:
            names = ' + '.join(n.capitalize() for n in solos)
            return names + ' only (solo)', names + ' only'
        muted = [n.capitalize() for n, (m, so, sl) in rows.items() if m.isChecked() or sl.value() == 0]
        changed = ['%s %d%%' % (n.capitalize(), sl.value()) for n, (m, so, sl) in rows.items()
                   if not m.isChecked() and sl.value() not in (0, 100)]
        parts = (['Without ' + ', '.join(muted)] if muted else []) + (['Volume: ' + ', '.join(changed)] if changed else [])
        if not parts:
            return 'All instruments', ''
        return '; '.join(parts), ('no ' + ' '.join(muted)) if muted else 'custom mix'

    def export(self):
        if not self.song:
            return
        sp, semis = self.player.speed, self.player.semis
        mix_long, mix_short = self._mix_summary()
        dlg = QDialog(self)
        dlg.setWindowTitle('Export song')
        form = QFormLayout(dlg)
        form.setContentsMargins(18, 16, 18, 12)
        form.setVerticalSpacing(8)
        form.addRow('Speed:', QLabel('%d%%' % round(sp * 100)))
        form.addRow('Pitch:', QLabel('%+g semitones' % round(semis, 2) if semis else 'Original'))
        form.addRow('Instruments:', QLabel(mix_long or 'Original song'))
        length = QComboBox()
        length.addItem('Whole song')
        if self.loop_a is not None and self.loop_b is not None:
            length.addItem('Only the loop (%s–%s)' % (fmt(self.loop_a), fmt(self.loop_b)))
            length.setCurrentIndex(1 if self.loop_on else 0)
        form.addRow('Length:', length)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        bb.addButton('Export…', QDialogButtonBox.AcceptRole)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        use_loop = length.currentIndex() == 1
        name = '%s - %d%%%s%s%s' % (self.song['title'] or 'Song', round(sp * 100),
                                    (' %+gst' % round(semis, 2)) if semis else '',
                                    (' - ' + mix_short) if mix_short else '', ' loop' if use_loop else '')
        name = ''.join('_' if c in '\\/:*?"<>|' else c for c in name)
        start = os.path.join(self.settings.value('exportdir', os.path.expanduser('~')), name + '.mp3')
        path, _ = QFileDialog.getSaveFileName(self, 'Export song', start,
                                              'MP3 (*.mp3);;WAV, full quality (*.wav);;M4A (*.m4a);;FLAC (*.flac)')
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += '.mp3'
        self.settings.setValue('exportdir', os.path.dirname(path))
        a, b = (self.loop_a, self.loop_b) if use_loop else (0.0, self.player.duration)
        dlg = QProgressDialog('Exporting at %d%%…' % round(sp * 100), 'Cancel', 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        cancel = {'v': False}
        dlg.canceled.connect(lambda: cancel.__setitem__('v', True))
        src = self.player.src
        stems, gains, use = dict(src.stems), dict(src.gains), src.use_stems
        sr, main = self.player.sr, self.main_audio
        bus = Bus(self)
        bus.progress.connect(lambda f: dlg.setValue(int(f * 100)))

        def finished(p, err):
            dlg.close()
            if err:
                QMessageBox.warning(self, 'Could not save', err)
            elif p:
                self.status('Exported ' + p)
                reveal(p)

        bus.exported.connect(finished)

        def work():
            try:
                out = render_offline(main, stems, gains, use, sr, sp, semis, a, b,
                                     progress=lambda f: bus.progress.emit(f * 0.95), cancelled=lambda: cancel['v'])
                if out is None:
                    bus.exported.emit('', '')
                    return
                audio.export(path, out, sr)
                bus.exported.emit(path, '')
            except Exception as e:
                bus.exported.emit('', str(e))

        self._export_bus = bus
        threading.Thread(target=work, daemon=True).start()

    # ---------- shutdown ----------
    def closeEvent(self, e):
        self.settings.setValue('geometry', self.saveGeometry())
        self.settings.setValue('splitter', self.vsplit.saveState())
        if self.stem_proc:
            self.stem_proc.kill()
        if self.sheet_win:
            self.sheet_win.close()
        self.output_watch.stop()
        self.player.close()
        super().closeEvent(e)


def main():
    QApplication.setApplicationName(APP)
    QApplication.setOrganizationName(APP)
    # Started from the scripts, Windows would group Tempo with Python and show Python's icon in the
    # taskbar, so give it its own identity. The built Tempo.exe must not do this: its identity is
    # the exe itself, so its taskbar button uses the icon built into Tempo.exe and stays together
    # with a pinned Tempo instead of opening as a separate button with a different icon.
    if sys.platform == 'win32' and not getattr(sys, 'frozen', False):
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('ZystemProd.Tempo')
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    app.setStyle(QStyleFactory.create('Fusion'))
    app.setPalette(dark_palette())
    app.setStyleSheet(QSS)
    try:
        w = MainWindow()
    except Exception as e:
        QMessageBox.critical(None, APP, 'Tempo could not start:\n\n%s\n\nTry running the installer again.' % e)
        raise
    w.show()
    sys.exit(app.exec())
