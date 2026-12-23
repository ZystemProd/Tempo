"""The window where the melody of one bar is corrected."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from . import notation, staff
from .leadsheet_view import INK, PAPER, RED, SOFT, _CLEF, _FLAT, _FLATS_AT, _SHARP, _SHARPS_AT, _family, _font

_LENGTHS = ((3, '16th'), (6, 'Eighth'), (9, 'Dotted eighth'), (12, 'Quarter'), (18, 'Dotted quarter'), (24, 'Half'),
            (36, 'Dotted half'), (48, 'Whole'), (4, 'Triplet eighth'), (8, 'Triplet quarter'))
_LENGTHS_68 = ((6, '16th'), (12, 'Eighth'), (18, 'Dotted eighth'), (24, 'Quarter'), (36, 'Dotted quarter'),
               (72, 'Dotted half'))
LOWEST, HIGHEST = 24, 100  # midi


class BarView(QWidget):
    """One bar on a staff. Click a note to choose it, drag it up or down, click next to the notes to add one."""
    changed = Signal()
    S = 2.0

    def __init__(self, bar, eighths, key, fifths, up):
        """bar: from leadsheet.build(); key: as shown on the page; up: how much higher it is written than it sounds."""
        super().__init__()
        self.beats, self.eighths, self.up, self.fifths = int(bar['beats']), eighths, up, fifths
        self.spell, self.tied = notation.spelling(key), bar['tied']
        self.notes = [list(n) for n in bar['notes']]
        self.at = 0 if self.notes else -1
        self.undo = []
        self.drag = None
        self.setFixedSize(720, 330)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self._write()

    def _write(self):
        s = self.S
        events = notation.written(self.notes, self.beats, self.eighths, self.spell, self.fifths, self.up, self.tied)
        self.first, self.last = (62 + 8.5 * abs(self.fifths)) * s, self.width() - 14 * s
        self.shape = staff.Notes(events, self.beats, self.first, self.last, s) if events else None
        self.staff = (self.height() - staff.HIGH * s) / 2
        self.update()

    def _where(self, beat):
        return self.shape.where(beat) if self.shape else self.first + (self.last - self.first) * beat / self.beats

    # ---------- changes ----------
    def _keep(self):
        self.undo.append(([list(n) for n in self.notes], self.at))

    def _done(self):
        self._write()
        self.changed.emit()

    def take_back(self):
        if self.undo:
            self.notes, self.at = self.undo.pop()
            self._done()

    def move(self, semitones):
        if self.at >= 0 and LOWEST <= self.notes[self.at][2] + semitones <= HIGHEST:
            self._keep()
            self.notes[self.at][2] += semitones
            self._done()

    def choose(self, step):
        if self.notes:
            self.at = min(max(0, self.at + step), len(self.notes) - 1)
            self._done()

    def remove(self):
        if self.at >= 0:
            self._keep()
            del self.notes[self.at]
            self.at = min(self.at, len(self.notes) - 1)
            self._done()

    def put(self, start, ticks, midi, on=False):
        """Write this note over what is there now, and choose it."""
        end = min(self.beats * notation.BEAT, start + ticks)
        if start < 0 or start >= end:
            return
        out = []
        for a, n, m, o in self.notes:
            b = a + n
            if a < start:
                out.append([a, min(b, start) - a, m, o and b <= start])
            if b > end:
                out.append([max(a, end), b - max(a, end), m, o])
        out.append([start, end - start, midi, on])
        self.notes = sorted(out)
        self.at = next(i for i, n in enumerate(self.notes) if n[0] == start)

    def set_length(self, ticks):
        if self.at >= 0 and self.notes[self.at][1] != ticks:
            self._keep()
            start, _, midi, _ = self.notes.pop(self.at)
            self.put(start, ticks, midi)
            self._done()

    def shift(self, ticks):
        """The chosen note begins earlier or later."""
        if self.at < 0:
            return
        start, n, midi, _ = self.notes[self.at]
        if 0 <= start + ticks and start + ticks < self.beats * notation.BEAT:
            self._keep()
            del self.notes[self.at]
            self.put(start + ticks, n, midi)
            self._done()

    # ---------- mouse and keys ----------
    def _pitch(self, y):
        """The note of the key at this height, as it sounds."""
        place = staff.TOP - round((y - self.staff) / self.S / (staff.SPACE / 2))
        letter, octave = place % 7, place // 7
        return 12 * (octave + 1) + notation.NATURAL[letter] + notation.signature(self.fifths)[letter] - self.up

    def _note_at(self, p):
        s = self.S
        best = None
        for i, e in enumerate(self.shape.events if self.shape else ()):
            if e['midi'] is None:
                continue
            dx, dy = p.x() - self.shape.x[i] - staff.HEAD / 2 * s, p.y() - self.staff - self.shape.y[i] * s
            if abs(dx) < 8 * s and abs(dy) < 6 * s and (best is None or abs(dx) + abs(dy) < best[0]):
                best = abs(dx) + abs(dy), e['note']
        return best[1] if best else -1

    def mousePressEvent(self, e):
        p = e.position()
        if e.button() != Qt.LeftButton:
            return
        i = self._note_at(p)
        if i >= 0:
            self.at = i
            self.drag = p.y(), self.notes[i][2], False
            self._done()
            return
        if not self.first - 8 * self.S <= p.x() <= self.last:
            return
        step = 6
        grid = range(0, self.beats * notation.BEAT, step)
        start = min(grid, key=lambda t: abs(self._where(t / notation.BEAT) + staff.HEAD / 2 * self.S - p.x()))
        midi = self._pitch(p.y())
        if not LOWEST <= midi <= HIGHEST:
            return
        after = min([n[0] for n in self.notes if n[0] > start] + [self.beats * notation.BEAT])
        inside = next((n for n in self.notes if n[0] < start < n[0] + n[1]), None)
        size = notation.BEAT - start % notation.BEAT
        self._keep()
        self.put(start, inside[0] + inside[1] - start if inside else min(size, after - start), midi)
        self.drag = p.y(), midi, True
        self._done()

    def mouseMoveEvent(self, e):
        if self.drag is None or self.at < 0:
            return
        y0, midi, kept = self.drag
        steps = round((y0 - e.position().y()) / self.S / (staff.SPACE / 2))
        new = midi if not steps else self._pitch(self.staff + self._height(midi) * self.S - steps * staff.SPACE / 2 * self.S)
        if new != self.notes[self.at][2] and LOWEST <= new <= HIGHEST:
            if not kept:
                self._keep()
                self.drag = y0, midi, True
            self.notes[self.at][2] = new
            self._done()

    def _height(self, midi):
        letter, _, octave = notation.name(midi + self.up, self.spell)
        return (staff.TOP - 7 * octave - letter) * staff.SPACE / 2

    def mouseReleaseEvent(self, e):
        self.drag = None

    def keyPressEvent(self, e):
        k, big = e.key(), 12 if e.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier) else 1
        if k in (Qt.Key_Up, Qt.Key_Down):
            self.move(big if k == Qt.Key_Up else -big)
        elif k in (Qt.Key_Left, Qt.Key_Right):
            self.choose(1 if k == Qt.Key_Right else -1)
        elif k in (Qt.Key_Delete, Qt.Key_Backspace):
            self.remove()
        else:
            super().keyPressEvent(e)

    # ---------- painting ----------
    def _symbol(self, p, x, y, sign, size=staff.HIGH):
        f = QFont(_family('music'))
        f.setPixelSize(round(size * self.S))
        p.setFont(f)
        p.drawText(QPointF(x, y), sign)

    def paintEvent(self, e):
        s, y = self.S, self.staff
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(PAPER))
        ink = QColor(INK)
        x0, x1 = 12 * s, self.width() - 12 * s
        for i in range(5):
            p.fillRect(QRectF(x0, y + i * staff.SPACE * s - 0.5 * s, x1 - x0, s), ink)
        for x in (x0, x1 - 1.2 * s):
            p.fillRect(QRectF(x, y, 1.2 * s, staff.HIGH * s), ink)
        p.setPen(ink)
        self._symbol(p, x0 + 7 * s, y + 3 * staff.SPACE * s, _CLEF)
        for i in range(abs(self.fifths)):
            at = (_SHARPS_AT if self.fifths > 0 else _FLATS_AT)[i]
            self._symbol(p, x0 + (35 + 8.5 * i) * s, y + at * staff.SPACE * s, _SHARP if self.fifths > 0 else _FLAT)
        p.setPen(QColor(SOFT))
        p.setFont(_font(13))
        for b in range(self.beats):
            p.drawText(QPointF(self._where(b), self.height() - 12), str(b + 1))
        p.setPen(ink)
        if self.shape:
            self.shape.paint(p, y, self._symbol, {self.at: RED})
            self.shape.paint_tie_over(p, y, None, ink)
            self.shape.paint_tie_before(p, y, ink)
        p.end()


class MelodyEditor(QDialog):
    def __init__(self, parent, number, bar, eighths, key, fifths, up, others=0, section='', play=None):
        """others: how many other bars could be changed too, in sections called `section`."""
        super().__init__(parent)
        self.setWindowTitle('Melody in bar %d' % number)
        v = QVBoxLayout(self)
        v.setSpacing(10)
        v.addWidget(QLabel('Click a note to choose it, and drag it up or down. Click an empty place to add a note.'))
        self.view = BarView(bar, eighths, key, fifths, up)
        v.addWidget(self.view)
        row = QHBoxLayout()
        self.for_note = []

        def button(text, tip, fn, layout=row):
            b = QPushButton(text, clicked=lambda: (fn(), self.view.setFocus()), autoDefault=False)
            b.setToolTip(tip)
            layout.addWidget(b)
            return b
        for text, tip, fn in (('Higher', 'A semitone higher (Up). An octave: Shift+Up', lambda: self.view.move(1)),
                              ('Lower', 'A semitone lower (Down). An octave: Shift+Down', lambda: self.view.move(-1)),
                              ('◂ Earlier', 'The note begins earlier', lambda: self.view.shift(-3)),
                              ('Later ▸', 'The note begins later', lambda: self.view.shift(3))):
            self.for_note.append(button(text, tip, fn))
        self.lengths = QComboBox()
        self.lengths.setToolTip('How long the note is')
        for ticks, name in _LENGTHS_68 if eighths else _LENGTHS:
            if ticks <= self.view.beats * notation.BEAT:
                self.lengths.addItem(name, ticks)
        self.lengths.setPlaceholderText('Other length')
        self.lengths.activated.connect(lambda i: (self.view.set_length(self.lengths.itemData(i)), self.view.setFocus()))
        row.addWidget(self.lengths)
        self.for_note += [self.lengths, button('Remove', 'Remove the note (Delete)', self.view.remove)]
        row.addStretch(1)
        self.back = button('Undo', 'Take back the last change (Ctrl+Z)', self.view.take_back)
        QShortcut(QKeySequence(QKeySequence.Undo), self, activated=self.view.take_back)
        v.addLayout(row)
        self.every = QCheckBox('Also use this melody for the same bar in the other “%s” sections (%d)' % (section, others))
        self.every.setVisible(others > 0)
        v.addWidget(self.every)
        end = QHBoxLayout()
        if play:
            button('Play from this bar', 'Listen to the song from here', play, end)
        end.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        end.addWidget(bb)
        v.addLayout(end)
        self.view.changed.connect(self._show)
        self._show()
        self.view.setFocus()

    def _show(self):
        chosen = self.view.at >= 0
        for w in self.for_note:
            w.setEnabled(chosen)
        self.lengths.setCurrentIndex(self.lengths.findData(self.view.notes[self.view.at][1]) if chosen else -1)
        self.back.setEnabled(bool(self.view.undo))

    def notes(self):
        return [list(n) for n in self.view.notes]
