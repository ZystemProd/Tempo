"""The lead sheet window: a printed page with staves, chords and words, following the music."""
import os
import re

from PySide6.QtCore import QMarginsF, QPointF, QRectF, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontDatabase, QFontMetricsF, QKeySequence, QPageSize,
                           QPainter, QPdfWriter, QPen, QShortcut)
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from . import chord_names, leadsheet, musicxml, notation, repeat_signs, singing, staff
from . import words as words_mod

DESK, PAPER, INK, SOFT = '#2b2725', '#ffffff', '#111111', '#6a6a6a'
NOW, HOVER, RED = '#ffe45c', '#f1efe9', '#c8174a'
DRAFT = '#767676'  # chords that may still change
UNSURE = '#8a8a8a'  # the dotted line under a chord that Tempo is not sure of
HINT = 'Click a bar to play from it. Double-click to change its chords. Right-click for more.'
HINT_COMPACT = ('Click a bar to play from it. Double-click to change its chords every time it is played. '
                'Right-click to choose which time to play.')
HINT_UNSURE = 'Dotted line: Tempo is not sure of the chord. '
WIDTH = 1000.0  # the page is designed this wide, then scaled to the window
A4 = 2 ** 0.5
BRACKET = 18  # room above a row for the brackets of 1st and 2nd endings
MARKS = 25  # room above a row for Coda, Fine, D.S. ...
CHORDS, STAFF, SPACE = 36, 32, 8  # height of the chords and the staff, and the space between two staff lines
VERSE = 18  # height of a line of words
_SPLIT = re.compile(r'^([A-G])([#b]?)([^/]*)(/.*)?$')
_CLEF, _SHARP, _FLAT, _SLASH, _REST, _QUARTER, _EIGHTH, _SEGNO, _CODA = '\ue050', '\ue262', '\ue260', '\ue101', '\ue4e3', '\ue1d5', '\ue1d7', '\ue047', '\ue048'
_SHARPS_AT, _FLATS_AT = (0, 1.5, -0.5, 1, 2.5, 0.5, 2), (2, 0.5, 2.5, 1, 3, 1.5, 3.5)  # spaces below the top line
_SIGN = re.compile(r'([#♯♭]|(?<=[A-G])b|b(?=\d))')  # sharps and flats in the name of a chord or key
_fonts = {}


def _family(name):
    """The fonts in tempo/assets, or something close when they can't be read."""
    if not _fonts:
        for key, files in (('text', ('LibreBaskerville-Regular.ttf', 'LibreBaskerville-Bold.ttf')), ('music', ('TempoMusic.otf',))):
            for f in files:
                try:
                    with open(os.path.join(os.path.dirname(__file__), 'assets', f), 'rb') as h:
                        n = QFontDatabase.addApplicationFontFromData(h.read())
                except OSError:
                    n = -1
                found = QFontDatabase.applicationFontFamilies(n) if n >= 0 else []
                _fonts.setdefault(key, found[0] if found else 'Georgia')
    return _fonts[name]


def _font(px, bold=False):
    f = QFont(_family('text'))
    f.setPixelSize(max(6, round(px)))
    f.setBold(bold)
    return f


class SheetView(QWidget):
    """Paints the sheet made by leadsheet.build(), with every bar written out or with repeat signs.
    In the compact sheet one written bar (a cell) stands for all the times it is played."""
    bar_clicked = Signal(int)
    bar_edit = Signal(int)
    bar_menu = Signal(int, object)
    row_changed = Signal(int, int)  # top and height of the row that is playing
    now_changed = Signal(int)       # the bar that is playing, or -1

    def __init__(self, printing=False):
        super().__init__()
        self.setMouseTracking(True)
        self.printing = printing
        self.sheet = None
        self.compact = False
        self.show_words = True
        self.show_melody = True
        self.timed = None  # the words of every bar, from singing.timed_words()
        self.sung = None   # the same as syllables under the notes, from singing.sung_words()
        self.words = None  # the ones that are shown
        self.info = {}     # title, artist, key, bpm, pitch
        self.names = chord_names.note_names('')
        self.semis = 0
        self.cur = -1     # the bar that is playing
        self.hover = -1   # the cell under the mouse
        self.s = 1.0      # size compared to the design
        self.blocks = []
        self.cells = []   # (QRectF, written bar)
        self.rows = []    # the staves, from top to bottom
        self.heads = []   # (QRectF, block)
        self.where = {}   # bar -> index of its cell
        self.shapes = []  # for every cell its staff.Notes, or None

    def set_sheet(self, sheet, names, semis, timed=None, sung=None):
        """timed, sung: the words, from singing.timed_words() and sung_words()."""
        self.sheet, self.names, self.semis = sheet, names, semis
        self.timed = timed if timed and any(timed) else None
        self.sung = sung if self.timed else None
        self.words = self.timed
        self.cur = self.hover = -1
        self._write()

    def set_compact(self, on):
        if on != self.compact:
            self.compact = on
            self.hover = -1
            self._write()

    def set_words(self, on):
        if on != self.show_words:
            self.show_words = on
            self._arrange()

    def set_melody(self, on):
        if on != self.show_melody:
            self.show_melody = on
            self._arrange()

    def set_info(self, info):
        if info != self.info:
            old, self.info = self.info, info
            if any(old.get(k) != info.get(k) for k in ('key', 'pitch')):
                self._arrange()  # the key signature may need more or less room
            self.update()

    def _write(self):
        self.blocks = (repeat_signs.compact if self.compact else repeat_signs.plain)(self.sheet) if self.sheet else []
        self._arrange()

    def resizeEvent(self, e):
        self._arrange()

    # ---------- where everything goes ----------
    def _arrange(self):
        self.cells, self.rows, self.heads, self.where, self.shapes = [], [], [], {}, []
        if not self.sheet or not self.sheet['bars']:
            self.setMinimumHeight(0)
            self.update()
            return
        s = self.s = 1.0 if self.printing else max(0.7, min(1.4, self.width() / WIDTH))
        wide = WIDTH if self.printing else min(self.width() - 16.0, WIDTH * s - 24)
        self.page = QRectF((self.width() - wide) / 2 if not self.printing else 0, 0 if self.printing else 8, wide, 0)
        x0, x1 = self.page.left() + 46 * s, self.page.right() - 46 * s
        self.x0 = x0
        self.sign = chord_names.key_signature(self.info.get('key'))  # already transposed
        self.spell = notation.spelling(self.info.get('key'))
        self.up = singing.written_up(self.sheet, self.semis) + self.semis
        self.melody = self.show_melody and any(b['notes'] for b in self.sheet['bars'])
        self.words = self.sung if self.melody and self.sung else self.timed
        meter_at = 40 + 8.5 * abs(self.sign)
        self.meter_x = x0 + meter_at * s
        left = (meter_at + (32 if self.sheet['meter'] > 9 else 22) + 16) * s
        labels = _font(15 * s, True)
        width = lambda b: QFontMetricsF(labels).horizontalAdvance(b['name']) + 18 * s
        above = any(width(b) > left - 4 * s for b in self.blocks)  # names over the chords instead of beside them
        per_row = self.sheet['per_row']
        room = x1 - x0 - left
        most = max(per_row, min(2 * per_row, int(room / (110 * s))))
        self.ended = {c['group'] for b in self.blocks for run in b['runs'] for c in run if c['ending'] is not None}
        y = self.page.top() + 142 * s
        self.head_bottom = y
        for block in self.blocks:
            top = y
            for r, mine in enumerate(self._rows(block, per_row, most, x0 + left, room)):
                row = {'top': y, 'x0': x0, 'cells': [], 'name': '', 'label': None}
                if r == 0 and block['name']:
                    row['name'] = block['name']
                    row['label'] = QRectF(x0, y - (0 if above else 7 * s), min(width(block), x1 - x0), 24 * s)
                    y += 28 * s if above else 0
                if any(cell['marks'] for _, _, cell in mine) and not (row['name'] and above):
                    y += MARKS * s
                row['marks'] = y - (11 if row['name'] and above else 6) * s  # beside the name when that is above
                y += BRACKET * s if any(cell['ending'] is not None for _, _, cell in mine) else 0
                hit = y
                rects = [QRectF(x0 + left + c * room / n, hit, room / n, 0) for c, n, _ in mine]
                shapes = [self._notes(rect, cell) for rect, (_, _, cell) in zip(rects, mine)]
                self.shapes += shapes
                row['rise'] = max([0.0] + [-6 - q.top for q in shapes if q]) * s  # high notes push the chords up
                y += CHORDS * s + row['rise']
                row['staff'] = y
                y += (STAFF + 14 + max([0.0] + [q.bottom - STAFF - 9 for q in shapes if q])) * s
                notes = [repeat_signs.note_texts(self.sheet, cell, self.names, self.semis) for _, _, cell in mine]
                row['notes'] = y if any(notes) else None
                y += 13 * s if any(notes) else 0
                y = self._place_words(row, rects, [cell for _, _, cell in mine], y, shapes)
                for rect, (c, _, cell) in zip(rects, mine):
                    rect.setHeight(y - hit)
                    for i in cell['bars']:
                        self.where[i] = len(self.cells)
                    row['cells'].append(len(self.cells))
                    self.cells.append((rect, cell))
                row['bottom'] = y
                self.rows.append(row)
                y += 8 * s
            row['end'] = 'final' if block is self.blocks[-1] else 'double'
            self.heads.append((QRectF(x0, top, left - 4 * s, y - top), block))
            y += 8 * s
        self.page.setHeight(y + 34 * s - self.page.top())
        self.setMinimumHeight(int(self.page.bottom() + 12))
        self.update()

    def _rows(self, block, per_row, most, x, room):
        """The rows of a block as [(column, columns, cell)], with fewer bars where the words need the room."""
        written = [c for run in block['runs'] for c in run]

        def rows(per_row, most):
            at = self._places(block['runs'], per_row, most)
            return [[(c, n, cell) for (q, c, n), cell in zip(at, written) if q == r] for r in range(at[-1][0] + 1)]
        out = rows(per_row, most)
        words = self.words and self.show_words
        if not words and not self.melody:
            return out
        roomier = [(per_row, per_row)] + ([(4, 4)] if per_row in (5, 6, 7) else [])  # halves of those would be odd
        for n, most in roomier:  # endings under each other instead of beside each other, then fewer bars
            if self._give_room(out, per_row, x, room) == out:
                break
            per_row, out = n, rows(n, most)
        return self._give_room(out, per_row, x, room)

    def _give_room(self, rows, per_row, x, room):
        """Rows with half as many bars where the words don't fit on one line."""
        fm = QFontMetricsF(_font(13.5 * self.s))

        def crowded(row):
            rects = [QRectF(x + c * room / n, 0, room / n, 0) for c, n, _ in row]
            cells = [cell for _, _, cell in row]
            if self.melody and any(q and q.tight for q in map(self._notes, rects, cells)):
                return True
            for said in self._said(cells).values() if self.words and self.show_words else ():
                for rect, cell, words in zip(rects, cells, said):
                    text = singing.said(words)
                    if self._sung(cell) < 0 and fm.horizontalAdvance(text) > rect.right() - 5 * self.s - self._inside(rect, cell)[0]:
                        return True
            return False

        def split(cells, n):
            """Cells for one row, or for several with fewer bars."""
            row = [(c, max(n, len(cells)), cell) for c, cell in enumerate(cells)]
            if not crowded(row):
                return [row]
            at = [k for k, cell in enumerate(cells) if k and cell['first']]
            if at:  # first of all, the endings go on rows of their own
                return [q for a, b in zip([0] + at, at + [len(cells)]) for q in split(cells[a:b], n)]
            if n % 2 or n < 4:
                return [row]
            return [q for a in range(0, len(cells), n // 2) for q in split(cells[a:a + n // 2], n // 2)]
        out, moved = [], False
        for row in rows:
            under = row[0][0] > 0  # endings below the ones above them
            if crowded(row) or (under and moved):
                out += split([cell for _, _, cell in row], per_row)
                moved = True
            else:
                out.append(row)
                moved = moved and under
        return out

    def _said(self, cells):
        """The words of a row for every time it is played: {time: [the words of each cell]}."""
        return {k: [self.words[c['bars'][c['passes'].index(k)]] if k in c['passes'] else [] for c in cells]
                for k in sorted({k for c in cells for k in c['passes']})}

    def _place_words(self, row, rects, cells, y, shapes):
        """Decide which words stand under the bars of a row, and where. -> the bottom of the row
        row['verses']: [(label, times it is for or None, top, [(cell in the row, x, [lines])],
        [(from x, to x) of the lines behind syllables that are held])]."""
        s = self.s
        row['verses'], row['changing'] = [], False
        if not self.words or not self.show_words:
            return y + 2 * s
        said = self._said(cells)
        groups = []  # times that are sung with the same words share a line
        for k in said:
            texts = [singing.said(words) for words in said[k]]
            if any(texts):
                same = next((g for g in groups if [singing.said(words) for words in said[g[0]]] == texts), None)
                if same:
                    same.append(k)
                else:
                    groups.append([k])
        after = next((c for c in cells if c['jump']), None)  # names the time after a jump
        f = _font(13.5 * s)
        fm = QFontMetricsF(f)
        row['changing'] = len(groups) > 4 and not self.printing  # too many verses: show the one that is sung
        heights = []
        for g in groups:
            put, syllables = [], []
            for i, (rect, cell) in enumerate(zip(rects, cells)):
                if shapes[i]:
                    syllables += [(i, *x) for x in said[g[0]][i]]
                    continue
                syllables.append(None)
                beat, text = said[g[0]][i][0][0] if said[g[0]][i] else 0, singing.said(said[g[0]][i])
                if text:
                    first, last = self._inside(rect, cell)
                    end = rect.right() - 5 * s
                    lines = _wrap(text, fm, end - first)
                    beats = self.sheet['bars'][cell['show']]['beats']
                    x = first + (last - first) * beat / beats if len(lines) == 1 else first
                    put.append((i, max(first, min(x, end - fm.horizontalAdvance(lines[0]))), lines))
            more, held = self._under_notes(syllables, shapes, fm)
            put = sorted(put + more, key=lambda x: x[:2])
            label = ('' if len(groups) < 2 else ', '.join(
                repeat_signs.time_name(after, k) if k >= repeat_signs.JUMP else '%d.' % (k + 1) for k in g))
            high = max(len(p[2]) for p in put) * VERSE * s
            row['verses'].append((label, g, y, put, held))
            heights.append(high)
            if not row['changing']:
                y += high
        return y + (max(heights) if row['changing'] else 0) + 5 * s

    def _under_notes(self, syllables, shapes, fm):
        """Put syllables under their notes. syllables: [(cell in the row, beat, text, how it goes on, held until), ...]
        with None where a bar without notes interrupts them. -> (texts and hyphens, lines) as in _place_words()."""
        s, put, held = self.s, [], []
        dash, end, before = fm.horizontalAdvance('-'), -1e9, None  # the syllable before: (cell, where it ends)
        for x in syllables + [None]:
            i, beat, text, more, until = x or (0, 0.0, '', 0, 0.0)
            left = 0.0
            if x:
                note, wide = shapes[i].where(beat), fm.horizontalAdvance(text)
                left = max(note - 3 * s, note + staff.HEAD / 2 * s - wide / 2) if text else shapes[i].first
                left = max(left, end + (dash + 2 * s if before else 4 * s)) if text else left
            if before:  # a hyphen between the two
                at = (end + left - dash) / 2 if x and text else end + s
                put.append((before[0], at, ['-']))
                before = None
            if not x:
                end = -1e9
                continue
            if text:
                put.append((i, left, [text]))
                end = left + wide
                before = (i,) if more == words_mod.HYPHEN else None
                if more == words_mod.JOINED:
                    end -= 4 * s
            if until:
                stop = shapes[i].where(until) + (staff.HEAD * s if until < shapes[i].beats else 0)
                if stop > (end if text else left) + 6 * s:
                    held.append(((end + 2 * s) if text else left, stop))
        return put, held

    def _inside(self, rect, cell):
        """Where the first beat of a bar starts and the last one ends."""
        s = self.s
        opens = 16 if cell['open'] and rect.left() > self.meter_x + 60 * s else 0  # first bar: the sign is before it
        return rect.left() + (9 + opens) * s, rect.right() - (17 if cell['close'] else 3) * s

    def _sung(self, cell):
        """The bar whose melody is written in this cell, or -1 when nothing is sung there."""
        i = singing.sung_bar(self.sheet, cell) if self.melody else -1
        return i if i >= 0 and self.sheet['bars'][i]['notes'] else -1

    def _notes(self, rect, cell):
        """The melody in a written bar, or None when nothing is sung there."""
        i = self._sung(cell)
        if i < 0:
            return None
        bar = self.sheet['bars'][i]
        events = notation.written(bar['notes'], int(bar['beats']), self._eighths(), self.spell, self.sign, self.up, bar['tied'])
        first, last = self._inside(rect, cell)
        texts = []
        if self.words and self.show_words:
            fm = QFontMetricsF(_font(13.5 * self.s))
            wide = lambda t: fm.horizontalAdvance(t) / self.s + 6
            for k in cell['bars']:
                texts.append([(x[0], wide(x[1] + ('-' if x[2] == words_mod.HYPHEN else ''))) for x in self.words[k] if x[1]])
        return staff.Notes(events, int(bar['beats']), first, last - 4 * self.s, self.s, texts)

    @staticmethod
    def _places(runs, per_row, most):
        """(row, column, columns in that row) of every written bar. A run starts on a new row unless it fits in the rest of this one. All endings
        of a repeat share a row, with narrower bars when needed: up to `most`, then they go under it."""
        at, columns = [], {}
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
                at.append((r, c))
                c += 1
                columns[r] = max(per_row, c, columns.get(r, 0))
        return [(r, c, columns[r]) for r, c in at]

    # ---------- following the music, and the mouse ----------
    def set_pos(self, t):
        """Light up the bar at t seconds."""
        if not self.sheet:
            return
        bars = self.sheet['bars']
        i = self.cur
        if not (0 <= i < len(bars) and bars[i]['t'] - 0.02 <= t < bars[i]['end'] - 0.02):
            i = next((k for k, b in enumerate(bars) if b['t'] - 0.02 <= t < b['end'] - 0.02), -1)
        if i != self.cur:
            before = self._time_shown()
            old, self.cur = self.cur, i
            if self._time_shown() != before:
                self.update()  # another time through a repeat: other words
            else:
                for k in (old, i):
                    if k in self.where:
                        self.update(self._rect(k).toAlignedRect().adjusted(-3, -3, 3, 3))
            self.now_changed.emit(i)
            if i >= 0 and (old < 0 or self._rect(old).top() != self._rect(i).top()):
                self.show_playing()

    def _rect(self, bar):
        return self.cells[self.where[bar]][0]

    def _time_shown(self):
        """The repeat that is playing (None outside repeats) and which time it is played."""
        if self.cur not in self.where:
            return None
        cell = self.cells[self.where[self.cur]][1]
        return cell['group'], cell['passes'][cell['bars'].index(self.cur)]

    def show_playing(self):
        if self.cur in self.where:
            r = self._rect(self.cur)
            self.row_changed.emit(int(r.top()), int(r.height()))

    def same_place(self, bar):
        """All bars that are written in the same place as this one."""
        return list(self.cells[self.where[bar]][1]['bars']) if bar in self.where else [bar]

    def _time_now(self, cell):
        """Which of the times this bar is played the music is at, or None when it is somewhere else in the sheet."""
        group, k = self._time_shown() or (None, None)
        if k is None:
            return None
        if k >= repeat_signs.JUMP:  # after a jump back: the bars that are played again
            return k if k in cell['passes'] else next((q for q in cell['passes'] if q >= repeat_signs.JUMP), None)
        return k if group == cell['group'] and k in cell['passes'] else None

    def _bar_of(self, k):
        """The bar a click on cell k means: the one of the time that is being played, else the first."""
        cell = self.cells[k][1]
        now = self._time_now(cell)
        return cell['bars'][0 if now is None else cell['passes'].index(now)]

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

    def _tip(self, cell):
        """Which bars a written bar stands for, and what differs between them."""
        n = [str(i + 1) for i in cell['bars']]
        out = ['Bar ' + n[0] if len(n) < 2 else 'Bars %s and %s' % (', '.join(n[:-1]), n[-1])]
        out += repeat_signs.note_texts(self.sheet, cell, self.names, self.semis)
        chords = self.sheet['bars'][cell['show']]['chords']
        unsure = [chord_names.display(chords[k][1], self.names, self.semis)
                  for k in repeat_signs.unsure(self.sheet, cell)]
        if unsure:
            out.append('Tempo is not sure of %s. Double-click to change it.' % ' and '.join(dict.fromkeys(unsure)))
        return '\n'.join(out)

    # ---------- painting ----------
    def _symbol(self, p, x, y, sign, size=STAFF):
        """A music symbol; its size is the height of a staff with that size of symbols."""
        f = QFont(_family('music'))
        f.setPixelSize(max(4, round(size * self.s)))
        if p:
            p.setFont(f)
            p.drawText(QPointF(x, y), sign)
        return QFontMetricsF(f).horizontalAdvance(sign)

    def _text(self, p, x, y, parts, size, bold=False):
        """Draw [(text, size compared to `size`), ...] from x and return the width; p None only measures.
        Sharps and flats come from the music font: many text fonts don't have them."""
        start = x
        for part, k in parts:
            f = _font(size * k, bold)
            for t in _SIGN.split(part):
                if t in ('#', '♯', 'b', '♭'):
                    sharp = t in '#♯'
                    high = size * k * (1.15 if sharp else 1.35) / self.s
                    x += size * 0.04
                    if p:
                        x += self._symbol(p, x, y - size * k * (0.34 if sharp else 0.2), _SHARP if sharp else _FLAT, high)
                    else:
                        x += self._symbol(None, 0, 0, _SHARP if sharp else _FLAT, high)
                    x += size * 0.04
                elif t:
                    if p:
                        p.setFont(f)
                        p.drawText(QPointF(x, y), t)
                    x += QFontMetricsF(f).horizontalAdvance(t)
        return x - start

    def _chord(self, p, text, x, y, room, unsure=False):
        """One chord from x: a big root with a smaller quality, made smaller when there is little room.
        unsure: with a grey dotted line under it."""
        m = _SPLIT.match(text)
        size = (20 if m else 14) * self.s
        parts = [(m.group(1) + m.group(2), 1.0), (m.group(3), 0.74), (m.group(4) or '', 0.8)] if m else [(text, 1.0)]
        while self._text(None, 0, 0, parts, size, True) > room and size > 9 * self.s:
            size *= 0.93
        wide = self._text(p, x, y, parts, size, True)
        if unsure:
            p.setPen(QPen(QColor(UNSURE), 1.6 * self.s, Qt.DotLine))
            p.drawLine(QPointF(x, y + 5 * self.s), QPointF(x + wide, y + 5 * self.s))

    def _repeat_sign(self, p, x, y, opens):
        """A thick and a thin line with two dots. x: the left edge of an opening sign, the right one of a closing sign."""
        s, d = self.s, 1 if opens else -1
        for a, w in ((0, 4), (6.5, 1.3)):
            p.fillRect(QRectF(min(x + d * a * s, x + d * (a + w) * s), y, w * s, STAFF * s), QColor(INK))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(INK))
        for k in (1.5, 2.5):
            p.drawEllipse(QPointF(x + d * 12 * s, y + k * SPACE * s), 1.9 * s, 1.9 * s)
        p.setBrush(Qt.NoBrush)

    def _bracket(self, p, r, cell):
        """The part of an ending's bracket that is above this bar."""
        s = self.s
        y = r.top() - (BRACKET - 4) * s
        p.setPen(QPen(QColor(INK), 1.3 * s))
        x0, x1 = r.left() + (1.5 * s if cell['first'] else 0), r.right() - (4 * s if cell['last'] else 0)
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        if cell['first']:
            p.drawLine(QPointF(x0, y), QPointF(x0, y + 24 * s))
            f = _font(12 * s, True)
            p.setFont(f)
            p.drawText(QPointF(x0 + 6 * s, y + 13 * s),
                       QFontMetricsF(f).elidedText(_times(cell['ending']), Qt.ElideRight, r.width() - 12 * s))
        if cell['last'] and cell['close']:
            p.drawLine(QPointF(x1, y), QPointF(x1, y + 24 * s))

    def _counted(self, cell):
        """Whether "x4" goes above this bar: the one with the closing repeat sign, or where the repeat starts
        when it has endings, which close it more than once. A plain repeat sign already means twice."""
        return cell['times'] > 2 and cell['open' if cell['group'] in self.ended else 'close']

    def _marks(self, p, r, row, cell):
        """Segno and Coda above the start of a bar; To Coda, Fine and D.S. al Coda above its end."""
        s, y = self.s, row['marks']
        p.setPen(QColor(INK))
        f = _font(14 * s, True)
        fm = QFontMetricsF(f)
        x = r.left()
        if row['name'] and row['label'].bottom() > y - 10 * s:
            x = max(x, row['label'].right() + 10 * s)
        for sign, name, text in (('segno', _SEGNO, ''), ('coda', _CODA, '' if row['name'] == 'Coda' else 'Coda')):
            if sign in cell['marks']:
                x += self._symbol(p, x, y - 5 * s, name, 27) + 6 * s
                p.setFont(f)
                p.drawText(QPointF(x, y), text)
                x += fm.horizontalAdvance(text) + 12 * s
        x = r.right()
        for mark in reversed([m for m in cell['marks'] if m not in ('segno', 'coda')]):
            text = {'to coda': 'To Coda', 'fine': 'Fine'}.get(mark, mark)
            if mark == 'to coda':
                x -= self._symbol(None, 0, 0, _CODA, 23)
                self._symbol(p, x, y - 5 * s, _CODA, 23)
                x -= 5 * s
            x -= fm.horizontalAdvance(text)
            p.setFont(f)
            p.drawText(QPointF(x, y), text)
            x -= 18 * s

    def paintEvent(self, e):
        if not self.sheet:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        clip = QRectF(e.rect())
        p.fillRect(clip, QColor(DESK))
        p.fillRect(self.page, QColor(PAPER))
        if clip.top() < self.head_bottom:
            self.paint_title(p)
        for row in self.rows:
            if row['top'] - 16 * self.s < clip.bottom() and row['bottom'] + 8 * self.s > clip.top():
                self.paint_row(p, row)
        p.end()

    def paint_title(self, p):
        """The title in the middle, with the key and tempo on the left and the artist on the right."""
        s, info = self.s, self.info
        x0, x1 = self.x0, self.page.right() - 46 * s
        top = self.page.top()
        p.setPen(QColor(INK))
        title, size = info.get('title') or '', 32 * s
        while size > 18 * s and QFontMetricsF(_font(size, True)).horizontalAdvance(title) > x1 - x0:
            size *= 0.94
        f = _font(size, True)
        p.setFont(f)
        p.drawText(QRectF(x0, top + 34 * s, x1 - x0, 46 * s), Qt.AlignCenter,
                   QFontMetricsF(f).elidedText(title, Qt.ElideRight, x1 - x0))
        f = _font(14 * s)
        fm = QFontMetricsF(f)
        y = top + 116 * s
        x = x0
        left = [t for t in (info.get('key'), info.get('pitch')) if t]
        for k, text in enumerate(left):
            more = k + 1 < len(left) or info.get('bpm')
            x += self._text(p, x, y, [(text + (', ' if more else ''), 1.0)], 14 * s) + 5 * s
        if info.get('bpm'):
            x += self._symbol(p, x, y - 2 * s, _EIGHTH if self._eighths() else _QUARTER, 24)
            p.setFont(f)
            text = ' = ' + info['bpm']
            p.drawText(QPointF(x, y), text)
            x += fm.horizontalAdvance(text)
        artist = fm.elidedText(info.get('artist') or '', Qt.ElideRight, max(40.0, x1 - x - 24 * s))
        p.setFont(f)
        p.drawText(QPointF(x1 - fm.horizontalAdvance(artist), y), artist)

    def _eighths(self):
        return self.sheet['meter'] == 6

    def paint_row(self, p, row):
        s, y = self.s, row['staff']
        bars = self.sheet['bars']
        cells = [(k, *self.cells[k]) for k in row['cells']]
        x0, x1 = row['x0'], cells[-1][1].right()
        now = -1 if self.printing else self.where.get(self.cur, -1)
        for k, r, cell in cells:
            if k == now or (k == self.hover and not self.printing):
                p.fillRect(r, QColor(NOW if k == now else HOVER))
        ink = QColor(INK)
        # the staff, clef, key signature and time signature
        gaps = [(x0, x1)]
        if cells[0][1].left() > self.meter_x + 60 * s:  # an ending that stands under the one before it
            gaps = [(cells[0][1].left(), x1)]
        lead = gaps[0][0] == x0
        for a, b in gaps:
            for i in range(5):
                p.fillRect(QRectF(a, y + i * SPACE * s - 0.5 * s, b - a, max(0.8, s)), ink)
            p.fillRect(QRectF(a, y, 1.2 * s, STAFF * s), ink)
        p.setPen(ink)
        if lead:
            self._symbol(p, x0 + 7 * s, y + 3 * SPACE * s, _CLEF)
            for i in range(abs(self.sign)):
                at = (_SHARPS_AT if self.sign > 0 else _FLATS_AT)[i]
                self._symbol(p, x0 + (35 + 8.5 * i) * s, y + at * SPACE * s, _SHARP if self.sign > 0 else _FLAT)
            if row is self.rows[0]:
                for at, n in ((1, self.sheet['meter']), (3, 8 if self._eighths() else 4)):
                    self._symbol(p, self.meter_x + 3 * s, y + at * SPACE * s, ''.join(chr(0xe080 + int(c)) for c in str(n)))
            p.setPen(QColor(SOFT))
            p.setFont(_font(10 * s))
            p.drawText(QPointF(x0, y - 8 * s), str(cells[0][2]['bars'][0] + 1))
        if row['label']:
            f = _font(15 * s, True)
            box = row['label']
            p.setPen(QPen(ink, 1.5 * s))
            p.drawRect(box)
            p.setFont(f)
            p.drawText(box, Qt.AlignCenter, QFontMetricsF(f).elidedText(row['name'], Qt.ElideRight, box.width() - 8 * s))
        chords = y - row['rise'] - 13 * s
        for n, (k, r, cell) in enumerate(cells):
            bar = bars[cell['show']]
            first, last = self._inside(r, cell)
            notes = self.shapes[k]
            beat_x = notes.where if notes else lambda b: first + (last - first) * b / bar['beats']
            p.setPen(ink)
            if notes:
                notes.paint(p, y, self._symbol)
                after = self.shapes[cells[n + 1][0]] if n + 1 < len(cells) else None
                notes.paint_tie_over(p, y, after, ink)
                if n == 0 or not self.shapes[k - 1] or not self.shapes[k - 1].events[-1]['tie']:
                    notes.paint_tie_before(p, y, ink)
            elif all(c in ('N', 'N.C.') for _, c in bar['chords']):
                self._symbol(p, (first + last) / 2 - 6 * s, y + SPACE * s, _REST)
            else:
                for b in range(int(bar['beats'])):
                    self._symbol(p, beat_x(b), y + 2 * SPACE * s, _SLASH)
            unsure = [] if self.printing else repeat_signs.unsure(self.sheet, cell)  # on paper only the chords
            for j, (at, label) in enumerate(bar['chords']):
                end = beat_x(bar['chords'][j + 1][0]) - 5 * s if j + 1 < len(bar['chords']) else r.right() - (34 if self._counted(cell) else 2) * s
                p.setPen(ink)
                self._chord(p, chord_names.display(label, self.names, self.semis), beat_x(at), chords,
                            end - beat_x(at), j in unsure)
            # the line after this bar
            if cell['open']:
                self._repeat_sign(p, r.left() if first > r.left() + 12 * s else r.left() - 16 * s, y, True)
            if cell['close']:
                self._repeat_sign(p, r.right(), y, False)
            elif n == len(cells) - 1 and row.get('end') == 'final':
                p.fillRect(QRectF(r.right() - 4 * s, y, 4 * s, STAFF * s), ink)
                p.fillRect(QRectF(r.right() - 8 * s, y, 1.3 * s, STAFF * s), ink)
            else:
                p.fillRect(QRectF(r.right() - 1.2 * s, y, 1.2 * s, STAFF * s), ink)
                if n == len(cells) - 1 and row.get('end'):
                    p.fillRect(QRectF(r.right() - 5.5 * s, y, 1.2 * s, STAFF * s), ink)
            if cell['ending'] is not None:
                self._bracket(p, r, cell)
            if self._counted(cell):
                p.setPen(ink)
                f = _font(16 * s, True)
                p.setFont(f)
                text = '×%d' % cell['times']
                p.drawText(QPointF(r.right() - 6 * s - QFontMetricsF(f).horizontalAdvance(text), chords), text)
            if cell['marks']:
                self._marks(p, r, row, cell)
            note = '  '.join(repeat_signs.note_texts(self.sheet, cell, self.names, self.semis))
            if note:
                p.setPen(QColor(SOFT))
                room = r.right() - first - 3 * s
                size = 10.5 * s
                while self._text(None, 0, 0, [(note, 1.0)], size) > room and size > 7 * s:
                    size *= 0.93
                self._text(p, first, row['notes'] + 7 * s, [(note, 1.0)], size)
        self._paint_words(p, row, cells)

    def _paint_words(self, p, row, cells):
        s = self.s
        f = _font(13.5 * s)
        fm = QFontMetricsF(f)
        p.setFont(f)
        playing = next((t for t in (self._time_now(c) for _, _, c in cells if len(c['bars']) > 1) if t is not None), None)
        if self.printing:
            playing = None
        shown = row['verses']
        if row['changing']:
            shown = [v for v in shown if playing in v[1]] if playing is not None else shown[:1]
        for label, passes, y, put, held in shown:
            # while a repeat plays, the words of the other times step back
            off = playing is not None and playing not in passes
            p.setPen(QColor('#9a9a9a' if off else INK))
            for x0, x1 in held:
                p.fillRect(QRectF(x0, y + 14 * s, x1 - x0, 0.9 * s), p.pen().color())
            if label and put[0][0] == 0:
                p.drawText(QPointF(put[0][1] - fm.horizontalAdvance(label) - 8 * s if put[0][1] - cells[0][1].left() < 12 * s
                                   else cells[0][1].left() - fm.horizontalAdvance(label), y + 13 * s), label)
            elif label:
                p.drawText(QPointF(cells[0][1].left() - fm.horizontalAdvance(label), y + 13 * s), label)
            for _, x, lines in put:
                for i, line in enumerate(lines):
                    p.drawText(QPointF(x, y + (13 + i * VERSE) * s), line)


class DraftView(SheetView):
    """The whole song on one small page while its lead sheet is being made: the bars first, then the chords,
    in grey because they may still change. Never needs scrolling."""
    CHORD, STAVE, GAP = 27, 0.62, 13  # room for the chords; size of the staff; space under it
    HEAD = 50   # room for the title
    SMALLEST = 96.0  # width of a bar in the design

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.texts = []   # for every bar [(where in the bar, 0..1, chord), ...]
        self.before = []  # the same for the draft before this one
        self.at = 0       # the bars before this one show the new draft
        self.known = 0    # bars that have been listened to
        self.per_row = 0
        self.page = QRectF()
        self.timer = QTimer(self, interval=30, timeout=self._go_on)

    def set_draft(self, sheet, names, semis, heard):
        """sheet: from leadsheet.build(), or None. heard: how far Tempo has listened, in seconds."""
        if not sheet or not sheet['bars']:
            self.timer.stop()
            self.sheet, self.texts, self.before = None, [], []
            self.at = self.known = self.per_row = 0
            self._arrange()
            return
        old, known = self.texts, self.known
        self.sheet = sheet
        self.texts = [[(b / bar['beats'], chord_names.display(c, names, semis)) for b, c in bar['chords'] if c]
                      for bar in sheet['bars']]
        self.known = sum(b['end'] <= heard + 0.1 for b in sheet['bars'])
        more = self.known > known
        self.at = min(known, self.known) if more else 0  # new bars, or a better idea of all of them
        self.before = old if abs(len(old) - len(self.texts)) < 4 else []
        if more or self.before:
            self.timer.start()
        else:
            self.at = self.known
        self._arrange()

    def _go_on(self):
        """One step to the right: the chords come in like writing."""
        self.at += max(1, round(self.known / 60))
        if self.at >= self.known:
            self.at = self.known
            self.timer.stop()
        self.update()

    def _arrange(self):
        """The number of bars in a row that makes them as large as possible."""
        self.setMinimumHeight(0)
        w, h, n = self.width() - 16.0, self.height() - 16.0, len(self.texts)
        self.page = QRectF(8, 8, w, h)
        if n and w > 0 and h > 0:
            high = self.CHORD + STAFF * self.STAVE + self.GAP

            def size(k):
                return min((w - 40) / (k * self.SMALLEST), (h - 14) / (self.HEAD + -(-n // k) * high), 1.3)
            unit = self.sheet['per_row'] if self.sheet['per_row'] in (3, 5, 6) else 4
            best = max((unit * k for k in range(1, 9)), key=size)
            if not self.per_row or size(best) > 1.08 * size(self.per_row):  # don't jump about for a few bars more
                self.per_row = best
            self.s = size(self.per_row)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(e.rect(), QColor(DESK))
        p.fillRect(self.page, QColor(PAPER))
        s, page = self.s if self.texts else 1.0, self.page
        f = _font(max(13, 24 * s), True)
        p.setFont(f)
        p.setPen(QColor(INK))
        head = max(20.0, self.HEAD * s)
        p.drawText(QRectF(page.left() + 20, page.top() + 4, page.width() - 40, head), Qt.AlignCenter,
                   QFontMetricsF(f).elidedText(self.info.get('title') or '', Qt.ElideRight, page.width() - 40))
        for i in range(len(self.texts)):
            self._bar(p, i, page.top() + 4 + head)
        p.end()

    def _bar(self, p, i, top):
        s, n = self.s, self.per_row
        width = (self.page.width() - 40) / n
        k = s * self.STAVE
        x = self.page.left() + 20 + i % n * width
        y = top + i // n * (self.CHORD + STAFF * self.STAVE + self.GAP) * s
        staff, high = y + self.CHORD * s, STAFF * k
        if i == self.at and self.timer.isActive():
            p.fillRect(QRectF(x, y, width, self.CHORD * s + high + 3 * s), QColor(NOW))
        known = i < self.known
        line = QColor('#8a8a8a' if known else '#d0d0d0')
        for q in range(5):
            p.fillRect(QRectF(x, staff + q * SPACE * k - 0.4, width, 0.8), line)
        for at in ([x, x + width] if i % n == 0 else [x + width]):
            p.fillRect(QRectF(at - 0.5, staff, 1.0, high), line)
        texts = self.texts[i] if i < self.at else self.before[i] if i < len(self.before) else []
        p.setPen(QColor(DRAFT))
        for j, (at, text) in enumerate(texts):
            a = x + 4 * s + at * (width - 4 * s)
            b = x + 4 * s + texts[j + 1][0] * (width - 4 * s) if j + 1 < len(texts) else x + width
            self._chord(p, text, a, staff - 7 * s, b - a - 3 * s)


def _wrap(text, fm, room):
    """Break text into lines that fit in room; a word is never broken."""
    lines = []
    for w in text.split():
        if lines and fm.horizontalAdvance(lines[-1] + ' ' + w) <= room:
            lines[-1] += ' ' + w
        else:
            lines.append(w)
    return lines


def _for_paper(view):
    """The sheet as the window shows it, laid out for an A4 page."""
    v = SheetView(printing=True)
    v.compact, v.show_words, v.show_melody, v.info = view.compact, view.show_words, view.show_melody, view.info
    v.set_sheet(view.sheet, view.names, view.semis, view.timed, view.sung)
    return v


def write_musicxml(path, view):
    """The sheet as the window shows it, for a notation program. -> True when it was saved."""
    v = _for_paper(view)
    text = musicxml.document(v.sheet, v.blocks, v.names, v.semis, v.info, v.words if v.show_words else None,
                             {row['cells'][0] for row in v.rows}, v.melody)
    try:
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
    except OSError:
        return False
    return True


def write_pdf(path, view):
    """The sheet as the window shows it, on A4 pages. -> True when it was saved."""
    v = _for_paper(view)
    high = WIDTH * A4
    out = QPdfWriter(path)
    out.setPageSize(QPageSize(QPageSize.A4))
    out.setPageMargins(QMarginsF(0, 0, 0, 0))
    out.setResolution(300)
    out.setTitle(view.info.get('title') or 'Lead sheet')
    out.setCreator('Tempo')
    pages, start = [[]], 0.0
    for row in v.rows:
        if pages[-1] and row['bottom'] - start > high - 62:
            pages.append([])
            start = row['top'] - 60
        pages[-1].append((row, start))
    p = QPainter()
    if not p.begin(out):
        return False
    for n, rows in enumerate(pages):
        if n:
            out.newPage()
        p.resetTransform()
        k = out.width() / WIDTH
        p.scale(k, k)
        if n == 0:
            v.paint_title(p)
        if len(pages) > 1:
            p.setPen(QColor(SOFT))
            p.setFont(_font(12))
            p.drawText(QRectF(0, high - 44, WIDTH, 20), Qt.AlignCenter, '%d / %d' % (n + 1, len(pages)))
        p.translate(0, -rows[0][1])
        for row, _ in rows:
            v.paint_row(p, row)
    return p.end()


def _times(passes):
    """[0, 1, 2] -> '1.–3.', [0, 2] -> '1. 3.'"""
    if len(passes) > 2 and passes[-1] - passes[0] == len(passes) - 1:
        return '%d.–%d.' % (passes[0] + 1, passes[-1] + 1)
    return ' '.join('%d.' % (k + 1) for k in passes)


class LeadSheetWindow(QWidget):
    """Toolbar and sheet. The main window fills it and handles what the user does in it."""
    setting = Signal(str, object)
    closed = Signal()
    split_wanted = Signal()

    def __init__(self, parent, icon=None):
        super().__init__(parent, Qt.Window)
        self.setObjectName('root')
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle('Lead sheet')
        self.setStyleSheet('QWidget#root { background: %s; }' % '#151311')
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 6, 8)
        top = QHBoxLayout()
        self.play_btn = QPushButton('Play')
        self.play_btn.setToolTip('Play / pause (Space)')
        self.play_btn.setMinimumWidth(64)
        top.addWidget(self.play_btn)
        self.place = QLabel('', objectName='soft')
        self.place.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # the first to give way in a small window
        top.addSpacing(6)
        top.addWidget(self.place, 1)
        self.names_box = QWidget()  # only when there is no page with the title on it
        names = QVBoxLayout(self.names_box)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        self.title = QLabel('')
        self.title.setStyleSheet('font-size: 20px; font-weight: 700;')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.sub = QLabel('', objectName='soft')
        self.sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        names.addWidget(self.title)
        names.addWidget(self.sub)
        top.addWidget(self.names_box, 1)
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
        self.words = QPushButton('Lyrics', checkable=True, checked=True)
        self.words.setToolTip('Show the words under the bars')
        self.words.toggled.connect(self._words)
        t.addWidget(self.words)
        self.melody = QPushButton('Melody', checkable=True, checked=True)
        self.melody.setToolTip('Show the sung melody as notes instead of beat slashes')
        self.melody.toggled.connect(self._melody)
        t.addWidget(self.melody)
        for label, ws in (('Beats per bar', (self.meter,)), ('Bar lines', (self.earlier, self.later)),
                          ('Bars per row', (self.per_row,))):
            t.addSpacing(4)
            t.addWidget(QLabel(label, objectName='soft'))
            for w in ws:
                t.addWidget(w)
        t.addSpacing(4)
        self.redo = QPushButton('Redo…')
        self.redo.setToolTip('Listen to the song again and make a new lead sheet. You choose what happens to your corrections')
        t.addWidget(self.redo)
        self.export = QPushButton('Export')
        self.export.setToolTip('Save the lead sheet as a PDF, or as MusicXML to change it in MuseScore, Sibelius, Dorico or Finale')
        m = QMenu(self.export)
        m.addAction('PDF, to print or give to a student…', self.save_pdf)
        m.addAction('MusicXML, for MuseScore and other notation programs…', self.save_musicxml)
        self.export.setMenu(m)
        t.addWidget(self.export)
        top.addWidget(self.tools)
        v.addLayout(top)
        self.message = QLabel('', objectName='soft')
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        v.addWidget(self.message, 1)
        self.busy = QWidget()
        b = QVBoxLayout(self.busy)
        b.setContentsMargins(0, 4, 8, 4)
        b.setSpacing(6)
        self.busy_text = QLabel('')
        self.busy_left = QLabel('', objectName='soft')
        self.busy_bar = QProgressBar()
        self.busy_bar.setRange(0, 1000)
        self.busy_bar.setFormat('%p%')
        line = QHBoxLayout()
        line.addWidget(self.busy_text, 1)
        line.addWidget(self.busy_left)
        b.addLayout(line)
        b.addWidget(self.busy_bar)
        note = QLabel('Grey chords are a first guess and may still change. You can keep playing.', objectName='soft')
        note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        b.addWidget(note)
        self.draft = DraftView()
        b.addWidget(self.draft, 1)
        v.addWidget(self.busy, 1)
        self.view = SheetView()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setWidget(self.view)
        self.scroll.setStyleSheet('QScrollArea { background: %s; border-radius: 8px; }' % DESK)
        self.view.row_changed.connect(self._follow)
        self.view.now_changed.connect(self._place_text)
        v.addWidget(self.scroll, 1)
        self.hint = QLabel(HINT, objectName='soft')
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.split = QPushButton('Want the melody too? Split the song…', clicked=self.split_wanted)
        self.split.setToolTip('Tempo writes out the sung melody once the song is split into instruments')
        self.split.hide()
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 8, 0)
        line.addWidget(self.hint, 1)
        line.addWidget(self.split)
        v.addLayout(line)
        QShortcut(QKeySequence(Qt.Key_F11), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.showFullScreen())
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=lambda: self.showNormal() if self.isFullScreen()
                  else self.close())
        self.can_split = False  # whether the song could still be split to hear its melody
        self.resize(1000, 720)
        self.show_message('')

    def _compact(self, on):
        self.view.set_compact(on)
        self._show_hint()
        self.setting.emit('compact', on)
        QTimer.singleShot(0, self.view.show_playing)  # once the scroll area knows the new height

    def _show_hint(self):
        sheet = self.view.sheet
        marks = sheet and any(b['unsure'] for b in sheet['bars'])
        self.hint.setText((HINT_UNSURE if marks else '') + (HINT_COMPACT if self.compact.isChecked() else HINT))

    def _words(self, on):
        self.view.set_words(on)
        self.setting.emit('words', on)
        QTimer.singleShot(0, self.view.show_playing)

    def _melody(self, on):
        self.view.set_melody(on)
        self.setting.emit('show_melody', on)
        QTimer.singleShot(0, self.view.show_playing)

    def _place_text(self, i):
        n = len(self.view.sheet['bars']) if self.view.sheet else 0
        self.place.setText('Bar %d of %d' % (i + 1, n) if i >= 0 else '%d bars' % n if n else '')

    def _ask_path(self, ending, kind):
        """Where to save the sheet, or None."""
        if not self.view.sheet:
            return None
        name = re.sub(r'[\\/:*?"<>|]+', ' ', self.view.info.get('title') or 'Lead sheet').strip()
        folder = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        path, _ = QFileDialog.getSaveFileName(self, 'Save lead sheet', os.path.join(folder, name + ' lead sheet' + ending),
                                              '%s (*%s)' % (kind, ending))
        return path if not path or path.lower().endswith(ending) else path + ending

    def save_pdf(self):
        path = self._ask_path('.pdf', 'PDF')
        if not path:
            return
        if write_pdf(path, self.view):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
            QMessageBox.warning(self, 'Tempo', 'Could not save the PDF. Is the file open in another program?')

    def save_musicxml(self):
        path = self._ask_path('.musicxml', 'MusicXML')
        if not path:
            return
        if not write_musicxml(path, self.view):
            QMessageBox.warning(self, 'Tempo', 'Could not save the file. Is it open in another program?')
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):  # no program is set up to open these files
            QMessageBox.information(self, 'Tempo', 'Saved as %s.\n\nOpen it from your notation program, for example '
                                    'with File > Open in MuseScore.' % os.path.basename(path))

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

    def show_progress(self, done, text, left=''):
        """While the lead sheet is being made. done: 0..1. left: how long it still takes, in words."""
        self.busy_text.setText(text)
        self.busy_left.setText(left)
        self.busy_bar.setValue(int(1000 * min(1.0, max(0.0, done))))
        if self.busy.isHidden():
            self._show(self.busy)
            self.view.set_sheet(None, self.view.names, 0)

    def show_draft(self, sheet, names=None, semis=0, heard=0.0):
        """The unfinished lead sheet under the progress bar; None for an empty page."""
        self.draft.set_draft(sheet, names, semis, heard)

    def _show(self, what):
        """Show the message, the progress bar or the sheet."""
        self.message.setVisible(what is self.message)
        self.busy.setVisible(what is self.busy)
        for w in (self.scroll, self.tools, self.hint, self.place):
            w.setVisible(what is self.scroll)
        self.names_box.setVisible(what is not self.scroll)
        self.split.setVisible(what is self.scroll and self.can_split)
        if what is not self.busy:
            self.draft.set_draft(None, None, 0, 0.0)

    def show_sheet(self, sheet, auto_meter, mine, names, semis, timed=None, can_split=False, sung=None):
        self.can_split = can_split
        keep = self.scroll.verticalScrollBar().value()
        self._show(self.scroll)
        for box, values, auto, chosen in ((self.meter, leadsheet.METERS, auto_meter, mine.get('meter')),
                                          (self.per_row, (2, 3, 4, 5, 6, 8), sheet['auto_per_row'], mine.get('per_row'))):
            box.clear()
            box.addItem('Auto (%d)' % auto, 0)
            for n in values:
                box.addItem(str(n), n)
            box.setCurrentIndex(max(0, box.findData(chosen or 0)))
        self.view.set_sheet(sheet, names, semis, timed, sung)
        self._place_text(-1)
        self._show_hint()
        self.words.setVisible(self.view.words is not None)  # only songs with timed lyrics
        self.melody.setVisible(any(b['notes'] for b in sheet['bars']))
        self.scroll.verticalScrollBar().setValue(keep)

    def closeEvent(self, e):
        self.closed.emit()
        super().closeEvent(e)
