"""The lead sheet window: sections with their bars and chords, following the music."""
import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import leadsheet
from . import sections as sections_mod

INK, BG, CELL, BAR_LINE, LINE, SOFT = '#f1ece2', '#151311', '#1f1c1a', '#6d645a', '#34302d', '#a59d91'
_SPLIT = re.compile(r'^([A-G])([#b]?)([^/]*)(/.*)?$')


class SheetView(QWidget):
    """Paints the sheet made by leadsheet.build()."""
    bar_clicked = Signal(int)
    bar_edit = Signal(int)
    bar_menu = Signal(int, object)
    row_changed = Signal(int, int)  # top and height of the row that is playing

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.sheet = None
        self.names = leadsheet.note_names('')
        self.semis = 0
        self.cur = -1
        self.hover = -1
        self.cells = []   # QRectF per bar
        self.heads = []   # (QRectF, section) per section

    def set_sheet(self, sheet, names, semis):
        self.sheet, self.names, self.semis = sheet, names, semis
        self.cur = self.hover = -1
        self._arrange()

    def resizeEvent(self, e):
        self._arrange()

    def _arrange(self):
        self.cells, self.heads = [], []
        if not self.sheet or not self.sheet['bars']:
            self.setMinimumHeight(0)
            self.update()
            return
        W = self.width()
        left = max(96, min(170, W * 0.14))
        cw = (W - left - 28) / self.sheet['per_row']
        self.rh = max(44.0, min(92.0, cw * 0.36))
        y = 8.0
        for s in self.sheet['sections']:
            rows = (s['b'] - s['a'] + self.sheet['per_row'] - 1) // self.sheet['per_row']
            self.heads.append((QRectF(12, y, left - 16, rows * self.rh), s))
            for k in range(s['b'] - s['a']):
                r, c = divmod(k, self.sheet['per_row'])
                self.cells.append(QRectF(left + 8 + c * cw, y + r * self.rh, cw, self.rh))
            y += rows * self.rh + 14
        self.setMinimumHeight(int(y + 6))
        self.update()

    def set_pos(self, t):
        """Light up the bar at t seconds."""
        if not self.sheet:
            return
        bars = self.sheet['bars']
        i = self.cur
        if not (0 <= i < len(bars) and bars[i]['t'] - 0.02 <= t < bars[i]['end'] - 0.02):
            i = next((k for k, b in enumerate(bars) if b['t'] - 0.02 <= t < b['end'] - 0.02), -1)
        if i != self.cur:
            old, self.cur = self.cur, i
            for k in (old, i):
                if 0 <= k < len(self.cells):
                    self.update(self.cells[k].toAlignedRect().adjusted(-3, -3, 3, 3))
            if i >= 0 and (old < 0 or self.cells[old].top() != self.cells[i].top()):
                self.row_changed.emit(int(self.cells[i].top()), int(self.cells[i].height()))

    def _bar_at(self, p):
        return next((k for k, r in enumerate(self.cells) if r.contains(p)), -1)

    def mousePressEvent(self, e):
        i = self._bar_at(e.position())
        if i >= 0 and e.button() == Qt.LeftButton:
            self.bar_clicked.emit(i)

    def mouseDoubleClickEvent(self, e):
        i = self._bar_at(e.position())
        if i >= 0 and e.button() == Qt.LeftButton:
            self.bar_edit.emit(i)

    def contextMenuEvent(self, e):
        p = QPointF(e.pos())
        i = self._bar_at(p)
        if i < 0:
            i = next((s['a'] for r, s in self.heads if r.contains(p)), -1)
        if i >= 0:
            self.bar_menu.emit(i, e.globalPos())

    def mouseMoveEvent(self, e):
        i = self._bar_at(e.position())
        if i != self.hover:
            self.hover = i
            self.setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def _chord(self, p, text, box, color, size):
        """One chord, centred in box: a big root with a smaller quality, made smaller when it is long."""
        m = _SPLIT.match(text)
        while True:
            big, small, bass = QFont(self.font()), QFont(self.font()), QFont(self.font())
            big.setPixelSize(int(size))
            big.setWeight(QFont.DemiBold)
            small.setPixelSize(max(9, int(size * 0.66)))
            bass.setPixelSize(max(9, int(size * 0.85)))
            if m:
                parts = [(m.group(1) + m.group(2).replace('#', '♯').replace('b', '♭'), big),
                         (re.sub(r'b(?=\d)', '♭', m.group(3)).replace('#', '♯'), small),
                         ((m.group(4) or '').replace('#', '♯').replace('b', '♭'), bass)]
            else:
                parts = [(text, small)]
            parts = [(x, f, QFontMetricsF(f).horizontalAdvance(x)) for x, f in parts if x]
            w = sum(x[2] for x in parts)
            if w <= box.width() - 6 or size <= 11:
                break
            size *= 0.9
        x = box.center().x() - w / 2
        y = box.center().y() + size * 0.36
        p.setPen(QColor(color))
        for s, f, a in parts:
            p.setFont(f)
            p.drawText(QPointF(x, y), s)
            x += a

    def paintEvent(self, e):
        if not self.sheet:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        clip = QRectF(e.rect())
        f = QFont(self.font())
        for r, s in self.heads:
            if not r.intersects(clip):
                continue
            col = QColor(sections_mod.color_for(s['name'])) if s['name'] else QColor(SOFT)
            p.fillRect(QRectF(r.left(), r.top(), 4, r.height()), col)
            f.setWeight(QFont.DemiBold)
            for px in (16, 15, 14, 13, 12):
                f.setPixelSize(px)
                if QFontMetricsF(f).horizontalAdvance(s['name']) <= r.width() - 14:
                    break
            p.setFont(f)
            p.setPen(col)
            name = QFontMetricsF(f).elidedText(s['name'] or 'Start', Qt.ElideRight, r.width() - 14)
            p.drawText(QPointF(r.left() + 14, r.top() + 19), name)
            f.setPixelSize(12)
            f.setWeight(QFont.Normal)
            p.setFont(f)
            p.setPen(QColor(SOFT))
            n = s['b'] - s['a']
            p.drawText(QPointF(r.left() + 14, r.top() + 36), '%d bar%s' % (n, '' if n == 1 else 's'))
        size = min(30.0, self.rh * 0.42)
        for s in self.sheet['sections']:
            col = sections_mod.color_for(s['name']) if s['name'] else SOFT
            for i in range(s['a'], s['b']):
                r, b = self.cells[i], self.sheet['bars'][i]
                if not r.adjusted(-3, -3, 3, 3).intersects(clip):
                    continue
                now = i == self.cur
                p.fillRect(r, QColor(col) if now else QColor('#2a2624') if i == self.hover else QColor(CELL))
                p.setPen(QPen(QColor(LINE), 1))
                p.drawLine(r.bottomLeft(), r.bottomRight())
                p.setPen(QPen(QColor(BAR_LINE), 2))
                p.drawLine(r.topLeft(), r.bottomLeft())
                p.drawLine(r.topRight(), r.bottomRight())
                f.setPixelSize(10)
                p.setFont(f)
                p.setPen(QColor(BG if now else SOFT))
                p.drawText(QPointF(r.left() + 6, r.top() + 12), str(i + 1))
                inner = r.adjusted(4, 5, -4, 3)
                ch = b['chords']
                for k, (at, label) in enumerate(ch):
                    end = ch[k + 1][0] if k + 1 < len(ch) else b['beats']
                    box = QRectF(inner.left() + inner.width() * at / b['beats'], inner.top(),
                                 inner.width() * (end - at) / b['beats'], inner.height())
                    text = leadsheet.display(label, self.names, self.semis)
                    self._chord(p, text, box, BG if now else SOFT if text == 'N.C.' else INK, size)
        p.end()


class LeadSheetWindow(QWidget):
    """Toolbar and sheet. The main window fills it and handles what the user does in it."""
    setting = Signal(str, object)
    closed = Signal()

    def __init__(self, parent, icon=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName('root')
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle('Lead sheet')
        self.setStyleSheet('QWidget#root { background: %s; }' % BG)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 6, 8)
        top = QHBoxLayout()
        self.play_btn = QPushButton('Play')
        self.play_btn.setToolTip('Play / pause (Space)')
        self.play_btn.setMinimumWidth(64)
        top.addWidget(self.play_btn)
        names = QVBoxLayout()
        names.setSpacing(0)
        self.title = QLabel('')
        self.title.setStyleSheet('font-size: 20px; font-weight: 700;')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.sub = QLabel('', objectName='soft')
        self.sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        names.addWidget(self.title)
        names.addWidget(self.sub)
        top.addSpacing(6)
        top.addLayout(names, 1)
        self.meter = QComboBox()
        self.meter.setToolTip('How many beats each bar has')
        self.meter.activated.connect(lambda i: self.setting.emit('meter', self.meter.itemData(i)))
        self.per_row = QComboBox()
        self.per_row.setToolTip('How many bars each row has')
        self.per_row.activated.connect(lambda i: self.setting.emit('per_row', self.per_row.itemData(i)))
        self.earlier = QPushButton('◂', clicked=lambda: self.setting.emit('shift', -1))
        self.later = QPushButton('▸', clicked=lambda: self.setting.emit('shift', 1))
        self.earlier.setToolTip('All bars start one beat earlier')
        self.later.setToolTip('All bars start one beat later')
        self.tools = QWidget()
        t = QHBoxLayout(self.tools)
        t.setContentsMargins(0, 0, 8, 0)
        for label, ws in (('Beats per bar', (self.meter,)), ('Move bar lines', (self.earlier, self.later)),
                          ('Bars per row', (self.per_row,))):
            t.addSpacing(8)
            t.addWidget(QLabel(label, objectName='soft'))
            for w in ws:
                t.addWidget(w)
        top.addWidget(self.tools)
        v.addLayout(top)
        self.message = QLabel('', objectName='soft')
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        v.addWidget(self.message, 1)
        self.busy = QWidget()
        b = QVBoxLayout(self.busy)
        b.setSpacing(10)
        self.busy_text = QLabel('')
        self.busy_bar = QProgressBar()
        self.busy_bar.setFixedWidth(360)
        self.busy_bar.setRange(0, 1000)
        self.busy_bar.setFormat('%p%')
        note = QLabel('This takes a minute or so the first time. You can keep playing.', objectName='soft')
        b.addStretch(1)
        for x in (self.busy_text, self.busy_bar, note):
            b.addWidget(x, 0, Qt.AlignCenter)
        b.addStretch(1)
        v.addWidget(self.busy, 1)
        self.view = SheetView()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setWidget(self.view)
        self.view.row_changed.connect(self._follow)
        v.addWidget(self.scroll, 1)
        self.hint = QLabel('Click a bar to play from it. Double-click to change its chords. Right-click for more.',
                           objectName='soft')
        v.addWidget(self.hint)
        QShortcut(QKeySequence(Qt.Key_F11), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.showFullScreen())
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.close())
        self.resize(1000, 720)
        self.show_message('')

    def _follow(self, top, height):
        """Keep the row that is playing, and the next one, in view."""
        bar = self.scroll.verticalScrollBar()
        H = self.scroll.viewport().height()
        if top < bar.value() or top + 2.3 * height > bar.value() + H:
            bar.setValue(max(0, int(top - 0.25 * H)))

    def show_message(self, text):
        self.message.setText(text)
        self._show(self.message)
        self.view.set_sheet(None, self.view.names, 0)

    def show_progress(self, done, text):
        """While the lead sheet is being made. done: 0..1."""
        self.busy_text.setText(text)
        self.busy_bar.setValue(int(1000 * min(1.0, max(0.0, done))))
        if self.busy.isHidden():
            self._show(self.busy)
            self.view.set_sheet(None, self.view.names, 0)

    def _show(self, what):
        """Show the message, the progress bar or the sheet."""
        self.message.setVisible(what is self.message)
        self.busy.setVisible(what is self.busy)
        for w in (self.scroll, self.tools, self.hint):
            w.setVisible(what is self.scroll)

    def show_sheet(self, sheet, auto_meter, mine, names, semis):
        keep = self.scroll.verticalScrollBar().value()
        self._show(self.scroll)
        for box, values, auto, chosen in ((self.meter, leadsheet.METERS, auto_meter, mine.get('meter')),
                                          (self.per_row, (2, 3, 4, 5, 6, 8), sheet['auto_per_row'], mine.get('per_row'))):
            box.clear()
            box.addItem('Auto (%d)' % auto, 0)
            for n in values:
                box.addItem(str(n), n)
            box.setCurrentIndex(max(0, box.findData(chosen or 0)))
        self.view.set_sheet(sheet, names, semis)
        self.scroll.verticalScrollBar().setValue(keep)

    def closeEvent(self, e):
        self.closed.emit()
        super().closeEvent(e)
