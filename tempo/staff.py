"""Draws the notes of one bar: heads, stems, beams, flags, dots, ties, rests, sharps and flats. Used by the lead sheet
and by the window where the melody is changed (melody_editor.py)."""
import bisect

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF

from . import notation

HIGH, SPACE = 32, 8  # height of the staff, and the space between two of its lines
HEAD = 9.4  # width of a note
STEM = 28   # length of a stem
BEAM = 4    # thickness of a beam
_HEADS = {'whole': '\ue0a2', 'half': '\ue0a3'}
_HEAD = '\ue0a4'
_RESTS = {'whole': '\ue4e3', 'half': '\ue4e4', 'quarter': '\ue4e5', 'eighth': '\ue4e6', '16th': '\ue4e7', '32nd': '\ue4e8',
          '64th': '\ue4e8'}
_FLAGS = {(1, 1): '\ue240', (1, -1): '\ue241', (2, 1): '\ue242', (2, -1): '\ue243', (3, 1): '\ue244', (3, -1): '\ue245'}
_SIGNS = {1: '\ue262', 0: '\ue261', -1: '\ue260'}
_THREE = '\ue883'
TOP = 38  # the top line is F5; places on the staff are counted from C0 upwards


class Notes:
    """The notes of one bar between x = first and last. Heights are counted from the top line of the staff, in the
    units of the design; s scales them."""

    def __init__(self, events, beats, first, last, s, texts=()):
        """events: from notation.written(). texts: for every line of words under the notes [(beat, room it needs), ...]."""
        self.events, self.s = events, s
        self.beats, self.first, self.last = beats, first, last
        self._across(beats, first, last, texts)
        self._upright()
        self.top, self.bottom = self._reach()

    # ---------- from left to right ----------
    def _across(self, beats, first, last, texts):
        """Long notes get more room than short ones, but no note gets less than it needs."""
        s = self.s
        before = [(9.5 if e['sign'] is not None else 0) for e in self.events]
        need = [HEAD + 3.5 + (5 if e['dots'] else 0) + (6 if e['value'] in notation.BEAMS and e['group'] is None
                                                       and e['midi'] is not None else 0) for e in self.events]
        starts = [e['at'] for e in self.events]
        place = lambda beat: max(0, bisect.bisect_right(starts, beat * notation.BEAT + 0.01) - 1)
        for text in texts:
            for k, (beat, wide) in enumerate(text):
                a, b = place(beat), place(text[k + 1][0]) if k + 1 < len(text) else len(need)
                if b > a:
                    short = wide - sum(need[a:b]) - sum(before[a + 1:b + 1])
                    for i in range(a, b) if short > 0 else ():
                        need[i] += short / (b - a)
        share = [e['ticks'] ** 0.65 for e in self.events]
        free = (last - first) / s - sum(before) - sum(need)
        self.tight = free < 0
        k = 1.0 if free >= 0 else (last - first) / s / (sum(before) + sum(need))
        each = max(0.0, free) / sum(share)
        self.x, x = [], 0.0
        for b, n, w in zip(before, need, share):
            x += b * k
            self.x.append(first + x * s)
            x += n * k + each * w
        self._ticks = [e['at'] for e in self.events] + [beats * notation.BEAT]
        self._places = self.x + [last]

    def where(self, beat):
        """x of a place in the bar, in beats: the notes are not spread evenly."""
        t = beat * notation.BEAT
        i = min(max(0, bisect.bisect_right(self._ticks, t) - 1), len(self._ticks) - 2)
        a, b = self._ticks[i], self._ticks[i + 1]
        return self._places[i] + (self._places[i + 1] - self._places[i]) * min(1.0, (t - a) / (b - a))

    # ---------- from low to high ----------
    def _upright(self):
        self.y = [None if e['midi'] is None else (TOP - 7 * e['octave'] - e['letter']) * SPACE / 2 for e in self.events]
        groups = {}
        for i, e in enumerate(self.events):
            if e['midi'] is not None and e['value'] != 'whole':
                groups.setdefault(('beam', e['group']) if e['group'] is not None else i, []).append(i)
        self.stems = {}  # event -> (1 up or -1 down, where the stem ends)
        self.beams = []  # [(events, up or down)]
        for key, at in groups.items():
            middle = HIGH / 2
            far = max((self.y[i] - middle for i in at), key=abs)
            up = 1 if far > 0 else -1
            if len(at) == 1:
                end = self.y[at[0]] - up * STEM
                self.stems[at[0]] = up, min(end, middle) if up > 0 else max(end, middle)  # at least to the middle line
                continue
            a, b = at[0], at[-1]
            rise = max(-7.0, min(7.0, 0.5 * (self.y[b] - self.y[a])))
            x0, wide = self.x[a], self.x[b] - self.x[a]
            slope = lambda i: rise * (self.x[i] - x0) / wide
            many = max(notation.BEAMS[self.events[i]['value']] for i in at) - 1
            length = STEM - 3 + 5 * many
            base = min(self.y[i] - slope(i) for i in at) - length if up > 0 else max(self.y[i] - slope(i) for i in at) + length
            ends = [base + slope(i) for i in at]
            base += min(0.0, middle - max(ends)) if up > 0 else max(0.0, middle - min(ends))
            for i in at:
                self.stems[i] = up, base + slope(i)
            self.beams.append((at, up))
        self.threes = []  # triplets: runs of events in one beat
        for i, e in enumerate(self.events):
            if not e['three']:
                continue
            if self.threes and self.threes[-1][-1] == i - 1 and self.events[i - 1]['at'] // 12 == e['at'] // 12:
                self.threes[-1].append(i)
            else:
                self.threes.append([i])

    def _three_at(self, at):
        """Height of the 3 of a triplet, and whether a beam already joins its notes."""
        sung = [i for i in at if self.y[i] is not None]
        joined = len(sung) == len(at) and len({self.events[i]['group'] for i in at}) == 1 and self.events[at[0]]['group'] is not None
        ends = [self.stems[i][1] for i in sung if i in self.stems]
        if joined and self.stems[at[0]][0] < 0:
            return max(ends) + 13, True
        return min([0.0] + ends + [self.y[i] - 5 for i in sung]) - 5, joined

    def _reach(self):
        """The highest and lowest place that is used."""
        ys = [0.0, float(HIGH)]
        for i, e in enumerate(self.events):
            if self.y[i] is not None:
                ys += [self.y[i] - 5, self.y[i] + 5]
                if e['sign'] is not None:
                    ys += [self.y[i] - 11, self.y[i] + 11]
            if i in self.stems:
                ys.append(self.stems[i][1])
        for at in self.threes:
            y, _ = self._three_at(at)
            ys += [y - 11, y + 1]
        return min(ys), max(ys)

    # ---------- painting ----------
    def paint(self, p, staff, symbol, colors=None):
        """staff: y of the top line. symbol(p, x, y, sign, size): draws a sign from the music font.
        colors: {place in the bar's notes: colour} for notes that are not black."""
        s, ink = self.s, QColor(p.pen().color())
        Y = lambda y: staff + y * s
        color = lambda e: QColor((colors or {}).get(e['note'], ink))
        for i, e in enumerate(self.events):
            x, y = self.x[i], self.y[i]
            p.setPen(color(e))
            if y is None:
                symbol(p, x, Y(SPACE if e['value'] == 'whole' else 2 * SPACE), _RESTS[e['value']], HIGH)
                y = 2 * SPACE
            else:
                wide = (12.4 if e['value'] == 'whole' else HEAD) * s
                for line in list(range(-SPACE, int(y) - 1, -SPACE)) + list(range(HIGH + SPACE, int(y) + 1, SPACE)):
                    p.fillRect(QRectF(x - 3 * s, Y(line) - 0.6 * s, wide + 6 * s, 1.2 * s), ink)
                symbol(p, x, Y(y), _HEADS.get(e['value'], _HEAD), HIGH)
                if e['sign'] is not None:
                    symbol(p, x - (9.5 if e['sign'] else 7.5) * s, Y(y), _SIGNS[e['sign']], HIGH)
                if i in self.stems:
                    up, end = self.stems[i]
                    at = x + (HEAD - 1.1 if up > 0 else 0) * s
                    p.fillRect(QRectF(QPointF(at, Y(min(y - up, end))), QPointF(at + 1.1 * s, Y(max(y - up, end)))), color(e))
                    flags = notation.BEAMS.get(e['value'], 0)
                    if flags and e['group'] is None:
                        symbol(p, at, Y(end), _FLAGS[min(3, flags), up], HIGH)
            if e['dots']:
                line = y % SPACE == 0
                p.setPen(Qt.NoPen)
                p.setBrush(color(e))
                p.drawEllipse(QPointF(x + (HEAD + 4) * s, Y(y - (SPACE / 2 if line else 0))), 1.6 * s, 1.6 * s)
                p.setBrush(Qt.NoBrush)
        for at, up in self.beams:
            self._paint_beams(p, staff, at, up, ink)
        for at in self.threes:
            y, joined = self._three_at(at)
            x0, x1 = self.x[at[0]], self.x[at[-1]] + HEAD * s
            p.setPen(ink)
            symbol(p, (x0 + x1) / 2 - 4.5 * s, Y(y), _THREE, HIGH)
            if not joined and len(at) > 1:
                p.setPen(QPen(ink, s))
                mid, gap = (x0 + x1) / 2, 7 * s
                for a, b in ((x0, mid - gap), (x1, mid + gap)):
                    p.drawLine(QPointF(a, Y(y - 5)), QPointF(b, Y(y - 5)))
                    p.drawLine(QPointF(a, Y(y - 5)), QPointF(a, Y(y)))
        for i, e in enumerate(self.events[:-1]):
            if e['tie']:
                self._tie(p, staff, self.tie_from(i), self.tie_to(i + 1), self.below(i), ink)

    def _paint_beams(self, p, staff, at, up, ink):
        s = self.s
        place = lambda i: self.x[i] + (HEAD - 1.1 if up > 0 else 0) * s
        a, b = at[0], at[-1]
        slope = (self.stems[b][1] - self.stems[a][1]) / (place(b) - place(a))
        p.setPen(Qt.NoPen)
        p.setBrush(ink)

        def bar(x0, x1, level):
            y = lambda x: staff + (self.stems[a][1] + slope * (x - place(a)) + up * 6 * level) * s
            t = up * BEAM * s
            p.drawPolygon(QPolygonF([QPointF(x0, y(x0)), QPointF(x1, y(x1)), QPointF(x1, y(x1) + t), QPointF(x0, y(x0) + t)]))
        many = [notation.BEAMS[self.events[i]['value']] for i in at]
        for level in range(max(many)):
            k = 0
            while k < len(at):
                if many[k] <= level:
                    k += 1
                    continue
                j = k
                while j + 1 < len(at) and many[j + 1] > level:
                    j += 1
                x0, x1 = place(at[k]), place(at[j]) + 1.1 * s
                if j == k:  # a short beam to the side the note belongs to
                    x0, x1 = (x0, x0 + 7 * s) if k == 0 else (x1 - 7 * s, x1)
                bar(x0, x1, level)
                k = j + 1
        p.setBrush(Qt.NoBrush)

    # ---------- ties ----------
    def below(self, i):
        return self.stems[i][0] > 0 if i in self.stems else self.y[i] >= HIGH / 2

    def tie_from(self, i):
        return self.x[i] + (HEAD + (6 if self.events[i]['dots'] else 0.5)) * self.s, self.y[i]

    def tie_to(self, i):
        return self.x[i] - 0.5 * self.s, self.y[i]

    def _tie(self, p, staff, a, b, below, ink):
        s, d = self.s, 1 if below else -1
        (x0, y0), (x1, _) = a, b
        y = staff + (y0 + d * 5) * s
        x0, x1 = (x0, x1) if x1 - x0 > 7 * s else (x0 - 4 * s, x1 + 4 * s)
        high = min(8.0, 3 + (x1 - x0) / s * 0.06) * s * d
        path = QPainterPath(QPointF(x0, y))
        third = (x1 - x0) / 3
        path.cubicTo(QPointF(x0 + third, y + high), QPointF(x1 - third, y + high), QPointF(x1, y))
        path.cubicTo(QPointF(x1 - third, y + high - 2 * s * d), QPointF(x0 + third, y + high - 2 * s * d), QPointF(x0, y))
        p.fillPath(path, ink)

    def paint_tie_over(self, p, staff, after, ink):
        """The tie from the last note to the bar `after`, or to the end of the row when that is None."""
        if self.events[-1]['tie']:
            i = len(self.events) - 1
            end = after.tie_to(0) if after and after.events[0]['tied'] else (self.last + 1 * self.s, 0)
            self._tie(p, staff, self.tie_from(i), end, self.below(i), ink)

    def paint_tie_before(self, p, staff, ink):
        """The end of a tie that began on another row."""
        if self.events[0]['tied']:
            x, y = self.tie_to(0)
            self._tie(p, staff, (x - 12 * self.s, y), (x, y), self.below(0), ink)
