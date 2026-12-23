"""The waveform with the playhead, the loop and the section markers."""
import math

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import sections as sections_mod
from .look import INK, LOOP, SOFT, fmt


class Waveform(QWidget):
    """The song's waveform with playhead and loop, plus a strip of section markers on top:
    click a section to play from it, double-click to loop it, drag a marker to move it,
    right-click for rename / delete / add."""
    seek = Signal(float)
    loop_selected = Signal(float, float)
    section_clicked = Signal(int)
    section_loop = Signal(int)
    section_moved = Signal(int, float)
    section_menu = Signal(int, float, object)
    find_sections = Signal()
    STRIP = 20

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(150)
        self.setMaximumHeight(210)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.peaks = None
        self._bars = None
        self.dur = 0.0
        self.pos = 0.0
        self.loop = (None, None, False)
        self.drag = None
        self.sections = []
        self.sec_source = ''
        self._pills = []
        self._sdrag = None
        self._find_rect = None
        self.finding = False
        self._hover_x = None  # mouse x over the waveform: shows where a click would play from
        self._hover_sec = -1  # section under the mouse in the marker strip
        self._hover_find = False
        self.setToolTip('Click to jump. Drag to choose a passage to loop.')

    def set_data(self, peaks, dur):
        self.peaks, self.dur = peaks, dur
        self._bars = None
        self.update()

    def _px(self, t):
        return int(t / self.dur * self.width()) if self.dur else 0

    def set_pos(self, p):
        # Called 30 times a second: only redraw when the playhead actually moves a pixel,
        # so a paused song (or a slow one on a wide window) costs next to nothing.
        old, self.pos = self.pos, p
        if self._px(p) != self._px(old):
            self.update()

    def _bar_images(self, W, H, mid, amp):
        """The waveform bars drawn once in both colours (played and not yet played) and reused
        until the song or the widget size changes."""
        dpr = self.devicePixelRatioF()
        key = (W, H, dpr, id(self.peaks))
        if self._bars is None or self._bars[0] != key:
            n = len(self.peaks)
            imgs = []
            for col in (QColor(INK), QColor('#6f675d')):
                pm = QPixmap(max(1, int(W * dpr)), max(1, int(H * dpr)))
                pm.setDevicePixelRatio(dpr)
                pm.fill(Qt.transparent)
                q = QPainter(pm)
                for i in range(0, W, 2):
                    v = float(self.peaks[min(n - 1, int(i / W * n))]) * amp * 0.95 + 0.5
                    q.fillRect(i, int(mid - v), 1, max(1, int(2 * v)), col)
                q.end()
                imgs.append(pm)
            self._bars = (key, imgs[0], imgs[1])
        return self._bars[1], self._bars[2]

    def set_loop(self, a, b, on):
        self.loop = (a, b, on)
        self.update()

    def set_sections(self, items, source=''):
        self.sections = sorted(items or [], key=lambda d: d['t'])
        self.sec_source = source
        self.update()

    def set_finding(self, on):
        self.finding = bool(on)
        self.update()

    def _t(self, x):
        return max(0.0, min(1.0, x / max(1, self.width()))) * self.dur

    def _section_at(self, x):
        """Index of the marker label under x, else of the section containing x, else -1."""
        for rect, i in self._pills:
            if rect.left() - 2 <= x <= rect.right() + 2:
                return i
        t = self._t(x)
        idx = -1
        for i, sec in enumerate(self.sections):
            if sec['t'] <= t:
                idx = i
        return idx

    def mousePressEvent(self, e):
        if not self.dur or e.button() != Qt.LeftButton:
            return
        x, y = e.position().x(), e.position().y()
        if y < self.STRIP and not self.sections:
            if self._find_rect and self._find_rect.contains(e.position()) and not self.finding:
                self.find_sections.emit()
            return
        if y < self.STRIP and self.sections:
            i = self._section_at(x)
            on_pill = any(r.left() - 2 <= x <= r.right() + 2 for r, j in self._pills if j == i)
            self._sdrag = [i, x, on_pill, False]
            return
        self.drag = [x, self._t(x), self._t(x), False]

    def mouseDoubleClickEvent(self, e):
        if e.position().y() < self.STRIP and self.sections:
            i = self._section_at(e.position().x())
            if i >= 0:
                self.section_loop.emit(i)
            self._sdrag = None

    def _set_hover(self, x, sec, find):
        if (x, sec, find) != (self._hover_x, self._hover_sec, self._hover_find):
            self._hover_x, self._hover_sec, self._hover_find = x, sec, find
            self.update()

    def leaveEvent(self, e):
        self._set_hover(None, -1, False)
        super().leaveEvent(e)

    def mouseMoveEvent(self, e):
        x, y = e.position().x(), e.position().y()
        if not self.dur:
            self._set_hover(None, -1, False)
        elif self._sdrag or self.drag:
            self._set_hover(None, self._sdrag[0] if self._sdrag else -1, False)
        elif y < self.STRIP:
            self._set_hover(None, self._section_at(x) if self.sections else -1,
                            bool(self._find_rect and self._find_rect.contains(e.position())))
        else:
            self._set_hover(x, -1, False)
        if self._sdrag:
            d = self._sdrag
            if d[2] and abs(x - d[1]) > 4:
                d[3] = True
                self.setCursor(Qt.SizeHorCursor)
            if d[3]:
                self._drag_t = self._t(x)
                self.update()
            return
        if self.drag:
            if abs(x - self.drag[0]) > 6:
                self.drag[3] = True
            self.drag[2] = self._t(x)
            self.update()
            return
        if y < self.STRIP and self.sections:
            i = self._section_at(x)
            if i >= 0:
                sec = self.sections[i]
                how = {'lyrics': 'found from the lyrics', 'audio': 'found in the music',
                       'edited': 'edited by you'}.get(self.sec_source, '')
                self.setToolTip('%s at %s%s\nClick: play from here · Double-click: loop it · '
                                'Drag: move · Right-click: rename, delete, add'
                                % (sec['name'], fmt(sec['t']), (' (%s)' % how) if how else ''))
        elif y < self.STRIP and not self.sections:
            self.setToolTip('Find the song\'s sections (verse, chorus, ...) by listening to the music.'
                            '\nSongs with timed lyrics get them automatically.')
        else:
            self.setToolTip('Click to jump. Drag to choose a passage to loop.')

    def mouseReleaseEvent(self, e):
        if self._sdrag:
            d, self._sdrag = self._sdrag, None
            self.setCursor(Qt.PointingHandCursor)
            if d[3] and d[0] >= 0:
                self.section_moved.emit(d[0], self._t(e.position().x()))
            elif d[0] >= 0:
                self.section_clicked.emit(d[0])
            self.update()
            return
        if not self.drag:
            return
        d, self.drag = self.drag, None
        if d[3]:
            a, b = sorted((d[1], d[2]))
            if b - a > 0.2:
                self.loop_selected.emit(a, b)
        else:
            self.seek.emit(d[1])
        self.update()

    def contextMenuEvent(self, e):
        if not self.dur:
            return
        x = e.pos().x()
        i = self._section_at(x) if e.pos().y() < self.STRIP else -1
        self.section_menu.emit(i, self._t(x), e.globalPos())

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        W, H = self.width(), self.height()
        p.fillRect(0, 0, W, H, QColor('#1f1c1a'))
        S = self.STRIP
        base, top = H - 22, S + 6
        mid, amp = (base + top) / 2, (base - top) / 2
        x = (lambda t: t / self.dur * W) if self.dur else (lambda t: 0)
        # section strip
        p.fillRect(0, 0, W, S, QColor('#181614'))
        self._pills = []
        secs = list(self.sections)
        if self._sdrag and self._sdrag[3] and self._sdrag[0] >= 0:
            secs = [dict(s_, t=getattr(self, '_drag_t', s_['t'])) if k == self._sdrag[0] else s_
                    for k, s_ in enumerate(secs)]
        self._find_rect = None
        if not secs and self.dur:
            f = QFont()
            f.setPixelSize(11)
            f.setBold(True)
            p.setFont(f)
            fm = QFontMetrics(f)
            text = 'Finding sections…' if self.finding else 'Find sections'
            r = QRectF(4, 3, fm.horizontalAdvance(text) + 18, S - 6)
            p.setRenderHint(QPainter.Antialiasing, True)
            hot = self._hover_find and not self.finding
            p.setPen(QPen(QColor('#8a8178' if hot else '#5a534c'), 1))
            p.setBrush(QColor('#3a3532' if hot else '#2a2624'))
            p.drawRoundedRect(r, 7, 7)
            p.setPen(QColor(SOFT if self.finding else INK))
            p.drawText(r, Qt.AlignCenter, text)
            p.setRenderHint(QPainter.Antialiasing, False)
            self._find_rect = r
        if secs and self.dur:
            f = QFont()
            f.setPixelSize(11)
            f.setBold(True)
            p.setFont(f)
            fm = QFontMetrics(f)
            for k, sec in enumerate(secs):
                x0 = int(x(sec['t']))
                x1 = int(x(secs[k + 1]['t'])) if k + 1 < len(secs) else W
                col = QColor(sections_mod.color_for(sec['name']))
                hot = k == self._hover_sec
                band = QColor(col)
                band.setAlpha(80 if hot else 38)
                p.fillRect(x0, 0, max(1, x1 - x0), S, band)
                if hot:  # tint the whole section on the waveform too
                    wash = QColor(col)
                    wash.setAlpha(22)
                    p.fillRect(x0, S, max(1, x1 - x0), base + 3 - S, wash)
                line = QColor(col)
                line.setAlpha(230 if hot else 110)
                p.fillRect(x0, 0, 2 if hot else 1, base + 3, line)
                text = sec['name']
                room = x1 - x0 - 6
                if fm.horizontalAdvance(text) + 12 > room:
                    short = ''.join(w_[0] for w_ in text.split() if w_)  # 'Verse 2' -> 'V2'
                    text = short if fm.horizontalAdvance(short) + 12 <= room else ''
                if text:
                    w = fm.horizontalAdvance(text) + 12
                    r = QRectF(x0 + 3, 3, w, S - 6)
                    p.setRenderHint(QPainter.Antialiasing, True)
                    if hot:
                        r.adjust(-1, -1, 1, 1)
                        p.setPen(QPen(QColor('#ffffff'), 1.5))
                        p.setBrush(col.lighter(118))
                    else:
                        p.setPen(Qt.NoPen)
                        p.setBrush(col)
                    p.drawRoundedRect(r, 7, 7)
                    p.setPen(QColor('#141210'))
                    p.drawText(r, Qt.AlignCenter, text)
                    p.setRenderHint(QPainter.Antialiasing, False)
                    self._pills.append((r, k))
        a, b, on = self.loop
        if self.drag and self.drag[3]:
            a, b, on = min(self.drag[1:3]), max(self.drag[1:3]), True
        if a is not None and b is not None:
            p.fillRect(int(x(a)), S, max(1, int(x(b) - x(a))), base + 3 - S,
                       QColor(76, 201, 240, 60) if on else QColor(255, 255, 255, 18))
        if self.peaks is not None and len(self.peaks):
            played, rest = self._bar_images(W, H, mid, amp)
            pw = max(0, min(W, math.ceil(x(self.pos))))  # columns i < playhead are "played"
            if pw < W:
                p.drawPixmap(QRectF(pw, 0, W - pw, H), rest, QRectF(pw * rest.devicePixelRatio(), 0,
                             (W - pw) * rest.devicePixelRatio(), H * rest.devicePixelRatio()))
            if pw > 0:
                p.drawPixmap(QRectF(0, 0, pw, H), played, QRectF(0, 0, pw * played.devicePixelRatio(),
                             H * played.devicePixelRatio()))
        p.setPen(QColor('#7d756a'))
        f = QFont()
        f.setPointSize(9)
        p.setFont(f)
        if self.dur:
            step = next(s_ for s_ in (5, 10, 15, 30, 60, 120, 300, 600) if W / (self.dur / s_) > 60)
            t = 0.0
            while t <= self.dur:
                tx = int(x(t))
                if tx < W - 30:
                    p.drawLine(tx, base + 2, tx, base + 6)
                    p.drawText(tx + 3, H - 4, fmt(t))
                t += step
        pen = QPen(QColor(LOOP))
        pen.setWidth(2)
        p.setPen(pen)
        if not (self.drag and self.drag[3]):
            for t, lab in ((self.loop[0], 'A'), (self.loop[1], 'B')):
                if t is not None:
                    p.drawLine(int(x(t)), S, int(x(t)), base + 3)
                    p.drawText(int(min(W - 12, x(t) + 4)), S + 14, lab)
        pen = QPen(QColor('#ff4d6d'))
        pen.setWidth(3)
        p.setPen(pen)
        p.drawLine(int(x(self.pos)), 0, int(x(self.pos)), base + 3)
        if self._hover_x is not None and self.dur and not self.drag:
            # ghost playhead: where playback would start if you click here
            hx = int(max(0, min(W - 1, self._hover_x)))
            ghost = QColor('#ff4d6d')
            ghost.setAlpha(150)
            p.setPen(QPen(ghost, 1, Qt.DashLine))
            p.drawLine(hx, S, hx, base + 3)
            f = QFont()
            f.setPixelSize(11)
            f.setBold(True)
            p.setFont(f)
            fm = QFontMetrics(f)
            text = fmt(self._t(self._hover_x), tenths=True)
            w = fm.horizontalAdvance(text) + 10
            lx = hx + 5 if hx + 5 + w <= W else hx - 5 - w
            r = QRectF(lx, base - 16, w, 15)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 18, 16, 215))
            p.drawRoundedRect(r, 4, 4)
            p.setPen(QColor('#ffd5dc'))
            p.drawText(r, Qt.AlignCenter, text)
            p.setRenderHint(QPainter.Antialiasing, False)
        p.end()
