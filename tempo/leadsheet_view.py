"""The lead sheet window: sections with their bars and chords, following the music."""
import re

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import leadsheet
from . import sections as sections_mod

INK, BG, CELL, BAR_LINE, LINE, SOFT = '#f1ece2', '#151311', '#1f1c1a', '#6d645a', '#34302d', '#a59d91'
HINT = 'Click a bar to play from it. Double-click to change its chords. Right-click for more.'
HINT_COMPACT = ('Click a bar to play from it. Double-click to change its chords every time it is played. '
                'Right-click to choose which time to play.')
BRACKET = 20  # room above a row for the brackets of 1st and 2nd endings
_SPLIT = re.compile(r'^([A-G])([#b]?)([^/]*)(/.*)?$')


class SheetView(QWidget):
    """Paints the sheet made by leadsheet.build(), with every bar written out or with repeat signs.
    In the compact sheet one written bar (a cell) stands for all the times it is played."""
    bar_clicked = Signal(int)
    bar_edit = Signal(int)
    bar_menu = Signal(int, object)
    row_changed = Signal(int, int)  # top and height of the row that is playing

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.sheet = None
        self.compact = False
        self.names = leadsheet.note_names('')
        self.semis = 0
        self.cur = -1     # the bar that is playing
        self.hover = -1   # the cell under the mouse
        self.blocks = []
        self.cells = []   # (QRectF, written bar)
        self.heads = []   # (QRectF, block)
        self.where = {}   # bar -> index of its cell

    def set_sheet(self, sheet, names, semis):
        self.sheet, self.names, self.semis = sheet, names, semis
        self.cur = self.hover = -1
        self._write()

    def set_compact(self, on):
        if on != self.compact:
            self.compact = on
            self.hover = -1
            self._write()

    def _write(self):
        self.blocks = (leadsheet.compact if self.compact else leadsheet.plain)(self.sheet) if self.sheet else []
        self._arrange()

    def resizeEvent(self, e):
        self._arrange()

    def _arrange(self):
        self.cells, self.heads, self.where = [], [], {}
        if not self.sheet or not self.sheet['bars']:
            self.setMinimumHeight(0)
            self.update()
            return
        W = self.width()
        per_row = self.sheet['per_row']
        left = max(96, min(170, W * 0.14))
        wide = W - left - 28
        cw = wide / per_row
        most = max(per_row, min(2 * per_row, int(wide / 110)))
        self.rh = max(44.0, min(92.0, cw * 0.36))
        y = 8.0
        for block in self.blocks:
            at, bracket_rows = self._places(block['runs'], per_row, most)
            tops, top = [], y
            for r in range(at[-1][0] + 1):
                top += BRACKET if r in bracket_rows else 0
                tops.append(top)
                top += self.rh
            self.heads.append((QRectF(12, tops[0], left - 16, top - tops[0]), block))
            for (r, c, n), cell in zip(at, (x for run in block['runs'] for x in run)):
                for i in cell['bars']:
                    self.where[i] = len(self.cells)
                self.cells.append((QRectF(left + 8 + c * wide / n, tops[r], wide / n, self.rh), cell))
            y = top + 14
        self.setMinimumHeight(int(y + 6))
        self.update()

    @staticmethod
    def _places(runs, per_row, most):
        """(row, column, columns in that row) of every written bar, and the rows that need room for a
        bracket above them. A run starts on a new row unless it fits in the rest of this one. All endings
        of a repeat share a row, with narrower bars when needed: up to `most`, then they go under it."""
        at, brackets, columns = [], set(), {}
        r = c = 0
        for run in runs:
            if c and c + len(run) > per_row:
                r, c = r + 1, 0
            first, limit = None, per_row
            for cell in run:
                if cell['first']:
                    n = cell['length']
                    if c + n > most or (first is None and c == per_row):
                        under = first if first is not None and first + n <= most else 0
                        r, c = r + 1, under
                        if under:
                            columns[r] = columns[r - 1]
                    if first is None:
                        first = c
                    limit = max(per_row, c + n) if c + n <= most else per_row
                elif c >= limit:
                    r, c = r + 1, 0
                if cell['ending'] is not None:
                    brackets.add(r)
                at.append((r, c))
                c += 1
                columns[r] = max(per_row, c, columns.get(r, 0))
        return [(r, c, columns[r]) for r, c in at], brackets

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
                for r in self._touched(k):
                    self.update(r.toAlignedRect().adjusted(-3, -3, 3, 3))
            if i >= 0 and (old < 0 or self._rect(old).top() != self._rect(i).top()):
                self.show_playing()

    def _rect(self, bar):
        return self.cells[self.where[bar]][0]

    def _touched(self, bar):
        """What looks different when this bar starts or stops playing."""
        if bar not in self.where:
            return []
        r, cell = self.cells[self.where[bar]]
        if cell['group'] is None:
            return [r]
        return [r] + [q for q, x in self.cells if x['group'] == cell['group'] and x['open']]

    def show_playing(self):
        if self.cur in self.where:
            r = self._rect(self.cur)
            self.row_changed.emit(int(r.top()), int(r.height()))

    def same_place(self, bar):
        """All bars that are written in the same place as this one."""
        return list(self.cells[self.where[bar]][1]['bars']) if bar in self.where else [bar]

    def _time_now(self, group):
        """Which time a repeat is being played, from 0, or None when the music is somewhere else."""
        if group is None or self.cur not in self.where:
            return None
        cell = self.cells[self.where[self.cur]][1]
        return cell['passes'][cell['bars'].index(self.cur)] if cell['group'] == group else None

    def _bar_of(self, k):
        """The bar a click on cell k means: the one of the time that is being played, else the first."""
        cell = self.cells[k][1]
        now = self._time_now(cell['group'])
        return cell['bars'][cell['passes'].index(now)] if now in cell['passes'] else cell['bars'][0]

    def _cell_at(self, p):
        return next((k for k, (r, _) in enumerate(self.cells) if r.contains(p)), -1)

    def mousePressEvent(self, e):
        k = self._cell_at(e.position())
        if k >= 0 and e.button() == Qt.LeftButton:
            self.bar_clicked.emit(self._bar_of(k))

    def mouseDoubleClickEvent(self, e):
        k = self._cell_at(e.position())
        if k >= 0 and e.button() == Qt.LeftButton:
            self.bar_edit.emit(self._bar_of(k))

    def contextMenuEvent(self, e):
        p = QPointF(e.pos())
        k = self._cell_at(p)
        i = self._bar_of(k) if k >= 0 else next((b['a'] for r, b in self.heads if r.contains(p)), -1)
        if i >= 0:
            self.bar_menu.emit(i, e.globalPos())

    def mouseMoveEvent(self, e):
        i = self._cell_at(e.position())
        if i != self.hover:
            self.hover = i
            self.setToolTip(self._tip(self.cells[i][1]) if i >= 0 else '')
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

    def _tip(self, cell):
        """Which bars a written bar stands for, and what differs between them."""
        if len(cell['bars']) < 2:
            return ''
        n = [str(i + 1) for i in cell['bars']]
        return '\n'.join(['Bars %s and %s' % (', '.join(n[:-1]), n[-1])] +
                         leadsheet.note_texts(self.sheet, cell, self.names, self.semis))

    def _repeat_sign(self, p, r, opens, color):
        """A thick and a thin line with two dots, inside the left or right edge of a bar."""
        x, d = (r.left(), 1) if opens else (r.right(), -1)
        p.fillRect(QRectF(min(x, x + d * 4), r.top(), 4, r.height()), color)
        p.fillRect(QRectF(min(x + d * 6.5, x + d * 8), r.top(), 1.5, r.height()), color)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        gap = min(8.0, r.height() * 0.12)
        for dy in (-gap, gap):
            p.drawEllipse(QPointF(x + d * 13, r.center().y() + dy), 2.4, 2.4)
        p.setBrush(Qt.NoBrush)

    def _bracket(self, p, r, cell, color, font):
        """The part of an ending's bracket that is above this bar."""
        y = r.top() - BRACKET + 4
        p.setPen(QPen(color, 1.5))
        x0, x1 = r.left() + (2 if cell['first'] else 0), r.right() - (3 if cell['last'] else 0)
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        if cell['first']:
            p.drawLine(QPointF(x0, y), QPointF(x0, r.top() - 1))
            p.setFont(font)
            text = QFontMetricsF(font).elidedText(_times(cell['ending']), Qt.ElideRight, r.width() - 14)
            p.drawText(QPointF(x0 + 6, y + 13), text)
        if cell['last'] and cell['close']:
            p.drawLine(QPointF(x1, y), QPointF(x1, r.top() - 1))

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
            col = QColor(sections_mod.color_for(s['color'])) if s['name'] else QColor(SOFT)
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
        colors = {id(c): s['color'] for s in self.blocks for run in s['runs'] for c in run}
        bold = QFont(self.font())
        bold.setPixelSize(11)
        bold.setWeight(QFont.DemiBold)
        f.setPixelSize(10)
        f.setWeight(QFont.Normal)
        playing = self.where.get(self.cur, -1)
        for k, (r, cell) in enumerate(self.cells):
            if not r.adjusted(-3, -BRACKET, 3, 3).intersects(clip):
                continue
            name = colors[id(cell)]
            col = QColor(sections_mod.color_for(name) if name else SOFT)
            b = self.sheet['bars'][cell['show']]
            now = k == playing
            ink, soft = QColor(BG if now else INK), QColor(BG if now else SOFT)
            p.fillRect(r, col if now else QColor('#2a2624') if k == self.hover else QColor(CELL))
            p.setPen(QPen(QColor(LINE), 1))
            p.drawLine(r.bottomLeft(), r.bottomRight())
            p.setPen(QPen(QColor(BAR_LINE), 2))
            p.drawLine(r.topLeft(), r.bottomLeft())
            p.drawLine(r.topRight(), r.bottomRight())
            if cell['open']:
                self._repeat_sign(p, r, True, ink)
            if cell['close']:
                self._repeat_sign(p, r, False, ink)
            if cell['ending'] is not None:
                self._bracket(p, r, cell, QColor(INK), bold)
            lo, hi = r.left() + (18 if cell['open'] else 6), r.right() - (18 if cell['close'] else 6)
            time_now = self._time_now(cell['group']) if cell['open'] else None
            count = ('' if not cell['open'] else '%d of %d' % (time_now + 1, cell['times']) if time_now is not None
                     else '%d×' % cell['times'])
            p.setFont(bold)
            wide = QFontMetricsF(bold).horizontalAdvance(count)
            if count:
                p.setPen(QColor(BG) if now else col)
                p.drawText(QPointF(hi - wide, r.top() + 13), count)
            p.setFont(f)
            p.setPen(soft)
            fm = QFontMetricsF(f)
            numbers = [str(i + 1) for i in cell['bars']]
            text = ', '.join(numbers)
            if len(numbers) > 3 or fm.horizontalAdvance(text) > hi - lo - wide - 6:
                text = '%s, %s … %s' % (*numbers[:2], numbers[-1]) if len(numbers) > 2 else ''
                if not text or fm.horizontalAdvance(text) > hi - lo - wide - 6:
                    text = numbers[0] + ' …'
            p.drawText(QPointF(lo, r.top() + 12), text)
            note = '  '.join(leadsheet.note_texts(self.sheet, cell, self.names, self.semis))
            if note:
                note = fm.elidedText(note, Qt.ElideRight, hi - lo)
                p.drawText(QPointF((lo + hi - fm.horizontalAdvance(note)) / 2, r.bottom() - 4), note)
            inner = QRectF(lo - 2, r.top() + 5, hi - lo + 4, r.height() - (12 if note else 2))
            ch = b['chords']
            for j, (at, label) in enumerate(ch):
                end = ch[j + 1][0] if j + 1 < len(ch) else b['beats']
                box = QRectF(inner.left() + inner.width() * at / b['beats'], inner.top(),
                             inner.width() * (end - at) / b['beats'], inner.height())
                text = leadsheet.display(label, self.names, self.semis)
                self._chord(p, text, box, BG if now else SOFT if text == 'N.C.' else INK, size)
        p.end()


def _times(passes):
    """[0, 1, 2] -> '1.–3.', [0, 2] -> '1. 3.'"""
    if len(passes) > 2 and passes[-1] - passes[0] == len(passes) - 1:
        return '%d.–%d.' % (passes[0] + 1, passes[-1] + 1)
    return ' '.join('%d.' % (k + 1) for k in passes)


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
        self.compact = QPushButton('Compact', checkable=True)
        self.compact.setToolTip('Write bars that come back once, with repeat signs and 1st and 2nd endings')
        self.compact.toggled.connect(self._compact)
        t.addWidget(self.compact)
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
        self.hint = QLabel(HINT, objectName='soft')
        v.addWidget(self.hint)
        QShortcut(QKeySequence(Qt.Key_F11), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.showFullScreen())
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.close())
        self.resize(1000, 720)
        self.show_message('')

    def _compact(self, on):
        self.view.set_compact(on)
        self.hint.setText(HINT_COMPACT if on else HINT)
        self.setting.emit('compact', on)
        QTimer.singleShot(0, self.view.show_playing)  # once the scroll area knows the new height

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
