"""Tempo desktop: song library + high-quality practice player."""
import bisect
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import (QObject, QProcess, QSettings, QSize, QSortFilterProxyModel, QStandardPaths, QTimer, QUrl,
                            Qt, Signal)
from PySide6.QtGui import QColor, QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
                               QProgressDialog, QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSlider,
                               QSplitter, QStyleFactory, QTabWidget, QToolBar, QVBoxLayout, QWidget)

from . import (__version__, addons, analysis, audio, devices, leadsheet, lyrics, progress, sections as sections_mod,
               updater)
from .analyzer import Analyzer
from .dialogs import InfoDialog, SyncDialog, cloud_start_dir
from .leadsheet_view import LeadSheetWindow
from .library import Library
from .look import (ACC, INK, LOOP, QSS, SOFT, STEM_LABELS, _size, app_icon, dark_palette, fmt, fmt_bytes, make_icon,
                   stem_list_text, stem_names)
from .melody_editor import MelodyEditor
from .player import Player, render_offline
from .songlist import Sidebar, SongModel, SongTable
from .stretch import engine_problem
from .sync import SyncFolder, resolve_root
from .waveform import Waveform

APP = 'Tempo'
INTERVALS = ['original key', 'half step', 'whole step', 'minor 3rd', 'major 3rd', 'perfect 4th', 'tritone',
             'perfect 5th', 'minor 6th', 'major 6th', 'minor 7th', 'major 7th', 'octave']


def data_dir():
    d = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    os.makedirs(d, exist_ok=True)
    return d


def reveal(path):
    try:
        if sys.platform == 'win32':
            subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', path])
        else:
            subprocess.Popen(['xdg-open', os.path.dirname(path)])
    except Exception:
        pass


def open_folder(path):
    """Open a folder in Explorer (Windows) or Finder (Mac)."""
    if path and os.path.isdir(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        return True
    return False


class Bus(QObject):
    """Signals used to hand results from worker threads back to the window."""
    loaded = Signal(int, object, object, object)
    load_failed = Signal(int, str)
    added = Signal(int)
    progress = Signal(float)
    exported = Signal(str, str)
    lyrics = Signal(int, object, str)
    update_info = Signal(object, str, bool)
    update_done = Signal(str, str)
    analyzed = Signal(int, object, str)
    synced = Signal(int, str)
    joined = Signal(str)
    join_progress = Signal(int, int, str)
    addon_progress = Signal(float, str)
    addon_done = Signal(str)
    stems_loaded = Signal(int, object)
    stems_saved = Signal(int, object)
    shrink_progress = Signal(str)
    shrink_done = Signal(int, int, str)
    output = Signal(object, object)


class MainWindow(QMainWindow):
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
        self.bus.added.connect(lambda n: (self.refresh_sidebar(), self.refresh(),
                                          self.status('Added %d song%s' % (n, '' if n == 1 else 's')),
                                          self._queue_analysis()))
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

    # ---------- lyrics ----------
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

    # ---------- sync ----------
    def _update_sync_btn(self):
        if self._sync_missing:
            self.sync_btn.setText('Sync ⚠')
            self.sync_btn.setToolTip('The sync folder can\'t be found. Is Google Drive (or your sync app) running?')
        elif self.sync:
            self.sync_btn.setText('Synced')
            when = time.strftime('%H:%M', time.localtime(self._last_sync)) if self._last_sync else 'not yet'
            self.sync_btn.setToolTip('Syncing with %s\nLast checked: %s' % (self.sync.root, when))
        else:
            self.sync_btn.setText('Sync')
            self.sync_btn.setToolTip('Keep your library on all your computers')

    def open_sync(self):
        root = self.sync.root if self.sync else ''
        if self._sync_missing:
            root = self.settings.value('sync_folder', '')
        d = SyncDialog(self, root)
        if not d.exec():
            return
        if d.action == 'off':
            if QMessageBox.question(self, 'Turn off sync', 'Stop syncing this computer? Your songs and library '
                                    'stay as they are; changes are just no longer shared.') == QMessageBox.Yes:
                self.sync = None
                self.lib.sync = None
                self._sync_missing = False
                self.settings.remove('sync_folder')
                self._update_sync_btn()
                self.status('Sync turned off')
        elif d.action == 'choose':
            chosen = QFileDialog.getExistingDirectory(self, 'Choose the folder to sync through '
                                                      '(for example in Google Drive)', cloud_start_dir())
            if chosen:
                self._start_sync(chosen)

    def _start_sync(self, chosen):
        root = resolve_root(chosen)
        existing = os.path.isdir(os.path.join(root, 'data', 'songs'))
        try:
            sync = SyncFolder(root)
        except OSError as e:
            QMessageBox.warning(self, 'Sync', 'Tempo can\'t use that folder:\n%s' % e)
            return
        probe = Library(self.db_path, sync)
        n, size = probe.to_copy()
        msg = ('Tempo will sync your library through:\n%s\n\n' % root)
        if existing:
            msg += 'This folder already has a Tempo library. It will be combined with the one on this computer.\n\n'
        if n:
            msg += ('%d song%s (%s) will be copied into the folder so your other computers can play them. '
                    'The original files stay where they are.' % (n, '' if n == 1 else 's', _size(size)))
        else:
            msg += 'All your songs are already in the folder.'
        if QMessageBox.question(self, 'Start syncing', msg) != QMessageBox.Yes:
            return
        dlg = QProgressDialog('Setting up sync…', None, 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self._join_dlg = dlg
        self._join_sync = sync
        db, old = self.db_path, lambda row: os.path.join(data_dir(), 'stems', str(row['id']))

        def work():
            try:
                lib = Library(db, sync)
                lib.join(old, lambda i, total, title: self.bus.join_progress.emit(i, total, title))
                self.bus.joined.emit('')
            except Exception as e:
                self.bus.joined.emit(str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_join_progress(self, i, total, title):
        try:
            self._join_dlg.setMaximum(max(1, total))
            self._join_dlg.setValue(i)
            self._join_dlg.setLabelText('Copying songs into the sync folder…\n%s' % title if title else 'Finishing…')
        except Exception:
            pass

    def _on_joined(self, err):
        try:
            self._join_dlg.close()
        except Exception:
            pass
        if err:
            QMessageBox.warning(self, 'Sync', 'Setting up sync did not finish:\n%s\n\nYou can try again; '
                                'nothing is lost.' % err)
            return
        self.sync = self._join_sync
        self.lib.sync = self.sync
        self._sync_missing = False
        self.settings.setValue('sync_folder', self.sync.root)
        self._last_sync = time.time()
        self._update_sync_btn()
        self.refresh_sidebar()
        self.refresh()
        if self.song:
            self.song = self.lib.get(self.song['id']) or self.song
        self.status('Sync is on. Your other computers can now choose the same folder.')

    def _poll_sync(self):
        if self._sync_missing and not self.sync:
            root = self.settings.value('sync_folder', '')
            if root and os.path.isdir(root):  # the drive came back
                try:
                    self.sync = SyncFolder(root)
                    self.lib.sync = self.sync
                    self._sync_missing = False
                    self._update_sync_btn()
                except OSError:
                    pass
        if not self.sync or self._sync_busy:
            return
        self._sync_busy = True
        sync, db = self.sync, self.db_path

        def work():
            try:
                lib = Library(db, sync)
                n = lib.apply_remote(*sync.changed())
                n += lib.scan_new()
                self.bus.synced.emit(n, '')
            except Exception as e:
                self.bus.synced.emit(0, str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_synced(self, n, err):
        self._sync_busy = False
        if err:
            self.statusBar().showMessage('Sync problem: ' + err, 5000)
            return
        self._last_sync = time.time()
        self._update_sync_btn()
        if n:
            self.refresh_sidebar()
            self.refresh()
            if self.song:
                fresh = self.lib.get(self.song['id'])
                if fresh:
                    self.song = fresh
                    self._update_title()
                else:  # removed on another computer
                    self._close_song()
            self._queue_analysis()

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
        notes = (rel.get('body') or '').strip()
        if len(notes) > 700:
            notes = notes[:700] + '…'
        size = updater.size_of(rel, kind)
        how = {'code': 'A quick update (%s). Tempo restarts by itself in a few seconds.',
               'source': 'Download: %s. Tempo updates itself and restarts.',
               'full': 'This version includes new built-in parts, so the whole app is downloaded (%s). '
                       'Tempo then replaces itself and restarts.'}[kind] % _size(size)
        msg = 'Tempo %s is available (you have %s).\n\n%s%s\n\nYour library is kept. Update now?' % (
            tag, __version__, (notes + '\n\n') if notes else '', how)
        if QMessageBox.question(self, 'Update Tempo', msg) != QMessageBox.Yes:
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

    # ---------- lead sheet ----------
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
        """Fill the lead sheet window for the open song; find the chords first if that hasn't been done."""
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
        mine = leadsheet.stored(s)
        self.sheet = leadsheet.build(data, self._sections(), self.wave.sec_source, mine, self.player.duration)
        if not self.sheet['bars']:
            w.show_message('No bars found in this song.')
            return
        lines = self._timed_lyrics()
        timed = leadsheet.timed_words(lines, 0.0, self.sheet['bars']) if lines else None
        w.show_sheet(self.sheet, data['meter'], mine, leadsheet.note_names(s['key'], self.whole), self.whole, timed,
                     can_split=not stems, sung=leadsheet.sung_words(lines, self.sheet) if lines else None)
        w.view.set_pos(self.player.position())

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
                mine = leadsheet.stored(s) if self._sheet_redo.get(s['id'], (True,))[0] else {}
                sheet = leadsheet.build(data, [], 'audio', mine, self.player.duration)
                w.show_draft(sheet, leadsheet.note_names(s['key'], self.whole), self.whole, data['heard'])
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
                names = leadsheet.note_names(key, self.whole)
                key = ' '.join([leadsheet.display(m[0], names, self.whole)] + m[1:])
            bits = [s['artist'], key, '%g BPM' % round(s['bpm'] * p.speed, 1) if s['bpm'] else '',
                    'pitch %+d' % self.whole if self.whole else '']
            info = {'title': s['title'] or 'Untitled', 'artist': s['artist'] or '', 'key': key, 'pitch': bits[3],
                    'bpm': '%d' % round(s['bpm'] * p.speed) if s['bpm'] else ''}
        w.sub.setText('  ·  '.join(b for b in bits if b))
        if self.sheet and w.view.sheet is self.sheet and w.view.semis != self.whole:
            w.view.names = leadsheet.note_names(s['key'], self.whole)
            w.view.semis = self.whole
            w.view.update()
        w.view.set_info(info)
        w.draft.set_info(info)

    def _save_sheet(self, **changes):
        d = dict(leadsheet.stored(self.song), **changes)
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
            value = ((leadsheet.stored(self.song).get('shift') or 0) + value) % self.sheet['meter']
        self._save_sheet(**{name: value})

    def _sheet_redo_ask(self):
        """Make the lead sheet again. Nothing of the old one changes until the new one is ready."""
        if not self.song or not self.sheet:
            return
        s = self.song
        mine, before = leadsheet.corrections(s), leadsheet.stored(s).get('before')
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
            text('You have corrected: %s.' % leadsheet.describe(mine))
            v.addWidget(keep)
            v.addWidget(fresh)
            text('If you start over, your corrections are put aside. You can bring them back from this window.', True)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        bb.addButton('Redo', QDialogButtonBox.AcceptRole).setDefault(True)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        back = []
        if before:
            text('Put aside earlier: %s.' % leadsheet.describe(before))
            b = QPushButton('Bring back these corrections', autoDefault=False)
            if mine:
                b.setToolTip('The corrections you have now are put aside instead')
            b.clicked.connect(lambda: (back.append(True), d.reject()))
            v.addWidget(b, 0, Qt.AlignLeft)
        v.addWidget(bb)
        ok = d.exec()
        if back:
            self.lib.update(s['id'], **leadsheet.swap_corrections(self.lib.get(s['id']), before))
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
        names = leadsheet.note_names(self.song['key'], self.whole)
        bar = self.sheet['bars'][i]
        old = '  '.join(leadsheet.display(c, names, self.whole) for _, c in bar['chords'])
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
            text = leadsheet.typed(box.text(), self.whole)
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
        keep = [c for c in leadsheet.stored(self.song).get('chords') or []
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
        keep = [c for c in leadsheet.stored(self.song).get('melody') or []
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
        sung = leadsheet.sung_bar(self.sheet, cell)  # compact: the bar whose notes are written there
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
        mine = leadsheet.stored(self.song)
        lines = list(mine.get('bar_lines') or [])
        length = (bars[i]['end'] - bars[i]['t']) / max(1, bars[i]['beats'])
        if bars[i]['beats'] > 1:
            m.addAction('Start this bar one beat later (from here on)', lambda: self._save_sheet(
                bar_lines=sorted([x for x in lines if abs(x - bars[i]['t']) > 0.3 * length] +
                                 [round(bars[i]['t'] + length, 2)])))
        if lines:
            m.addAction('Remove moved bar lines', lambda: self._save_sheet(bar_lines=[]))
        m.exec(pos)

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
            fields.update(leadsheet.swap_corrections(s, {}))
        elif made and not failed and (old.get('sheet') or {}).get('bar1') is not None:
            mine = leadsheet.stored(s)
            if mine.get('shift'):
                mine['shift'] = leadsheet.same_shift(old.get('sheet') or {}, res['sheet'], mine)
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
            lib = Library(db_path, sync)
            ids = lib.add_paths(paths)
            if target.startswith('collection:') and ids:
                lib.add_to_collection(int(target.split(':')[1]), ids)
            self.bus.added.emit(len(ids))

        threading.Thread(target=work, daemon=True).start()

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
                self.bus.loaded.emit(tok, a, {}, audio.peaks(a))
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
        self.wave.set_data(peaks, self.player.duration)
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
