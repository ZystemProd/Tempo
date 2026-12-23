"""The waveform with the playhead, the loop and the section markers."""
import math
import sys

import numpy as np
from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QSizePolicy, QWidget

from . import sections as sections_mod
from .look import INK, LINE, LOOP, SOFT, fmt, make_icon

COLS = 1600  # columns the whole song is drawn from
BUTTON_QSS = f"""
QPushButton {{ background: #2a2624; border: 1px solid {LINE}; border-radius: 6px; padding: 0; min-height: 0; font-size: 11px; font-weight: 600; }}
QPushButton:hover {{ background: #3a3532; border-color: #5a534c; }}
QPushButton:disabled {{ background: #211e1c; color: #5a534c; }}
"""


def columns(duration):
    """How many peaks to keep of a song, for audio.peaks: 200 a second, enough for the closest zoom."""
    return COLS * max(1, math.ceil(duration * 200 / COLS))


class Waveform(QWidget):
    """The song's waveform with playhead and loop, plus a strip of section markers on top:
    click a section to play from it, double-click to loop it, drag a marker to move it,
    right-click for rename / delete / add.

    Zoom with a pinch, Ctrl + scroll or the buttons, down to CLOSEST seconds. `view` is the part that is shown
    (first second, number of seconds); a strip at the bottom then shows where that is in the song."""
    seek = Signal(float)
    loop_selected = Signal(float, float)
    section_clicked = Signal(int)
    section_loop = Signal(int)
    section_moved = Signal(int, float)
    section_menu = Signal(int, float, object)
    find_sections = Signal()
    STRIP = 20
    FOOT = 22  # the times, and below them the whole song when zoomed in
    CLOSEST = 8.0
    TIP = ('Click to jump. Drag to choose a passage to loop.\n%s to zoom.'
           % ('Pinch, or ⌘ + scroll,' if sys.platform == 'darwin' else 'Ctrl + scroll, or pinch on a touchpad,'))

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(150)
        self.setMaximumHeight(210)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.peaks = None
        self._bars = None
        self._small = None  # the whole song in the strip at the bottom
        self.bar_lines = []
        self.view = (0.0, 0.0)
        self._goal = self.view  # where the view is moving to
        self._away = False  # the user looks at another part than the one that plays
        self._grab = None  # dragging the frame at the bottom: ('move', 'left' or 'right', seconds the mouse is past it)
        self._glide = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=180)
        self._glide.valueChanged.connect(self._gliding)
        self._edge = QTimer(self, interval=30, timeout=self._drag_on)  # dragging past the left or right edge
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
        self.setToolTip(self.TIP)
        self.whole_btn = self._button('', 'Reset zoom: show the whole song', self.zoom_reset)
        self.whole_btn.setIcon(make_icon('fit', INK, 16))
        self.whole_btn.setIconSize(QSize(14, 14))
        self.whole_btn.setAccessibleName('Reset zoom')
        self.out_btn = self._button('−', 'Zoom out', lambda: self.zoom(0.5, smooth=True))
        self.in_btn = self._button('+', 'Zoom in', lambda: self.zoom(2, smooth=True))
        self._place_buttons()

    def _button(self, text, tip, fn):
        b = QPushButton(text, self, clicked=fn)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)  # Space stays play / pause
        b.setCursor(Qt.ArrowCursor)
        b.setStyleSheet(BUTTON_QSS)
        return b

    def _place_buttons(self):
        """The buttons at the bottom right. + and − never move, so they can be clicked again and again."""
        zoomed = self._goal[1] < self.dur or self._grab is not None
        self.in_btn.setEnabled(self._goal[1] > self._closest() + 1e-6)
        self.out_btn.setEnabled(zoomed)
        x = self.width()
        for btn, on in ((self.in_btn, self.dur), (self.out_btn, self.dur), (self.whole_btn, zoomed)):
            btn.setVisible(bool(on))
            if on:
                x -= 27
                btn.setGeometry(x, self.height() - 20, 24, 18)
        self._free = x - 4  # up to here the bottom row is free

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_buttons()

    def set_data(self, peaks, dur, keep_view=False):
        self.peaks, self.dur = peaks, dur
        self._bars = self._small = None
        self._drop_drag()
        if keep_view:
            self._show(self._goal)
        else:
            self._away = False
            self._show((0.0, dur))

    def set_bars(self, times):
        """The bar lines, in seconds, for songs with a lead sheet."""
        if times != self.bar_lines:
            self.bar_lines = times
            self.update()

    # ---------- zoom ----------
    def _closest(self):
        return min(self.CLOSEST, self.dur)

    def _zoomed(self):
        return self.view[1] < self.dur or self._grab is not None  # the strip stays while its frame is dragged

    def _show(self, view, smooth=False):
        """Show this part of the song, or the nearest that is allowed."""
        span = max(self._closest(), min(self.dur, view[1]))
        if span > 0.995 * self.dur:
            span = self.dur
        self._goal = (max(0.0, min(self.dur - span, view[0])), span)
        self._glide.stop()
        if smooth and self.isVisible():
            self._from = self.view
            self._glide.start()
        else:
            self.view = self._goal
        self._place_buttons()
        self.update()

    def _gliding(self, f):
        if f >= 1:
            self.view = self._goal
        else:
            f = f * f * (3 - 2 * f)
            self.view = tuple(a + (b - a) * f for a, b in zip(self._from, self._goal))
        self.update()

    def _look(self, view, smooth=False):
        """The user chose this part: stay there, also when the music plays somewhere else."""
        self._show(view, smooth)
        self._away = not self._in_goal(self.pos)

    def _in_goal(self, t):
        return self._goal[0] <= t <= self._goal[0] + self._goal[1]

    def zoom(self, factor, x=None, smooth=False):
        """Zoom in (factor above 1) or out. What is at x stays there; without x the playhead, or else the middle."""
        if not self.dur:
            return
        a, span = self._goal if smooth else self.view
        if x is not None:
            at = max(0.0, min(1.0, x / max(1, self.width())))
        else:
            at = (self.pos - a) / span if a <= self.pos <= a + span else 0.5
        new = max(self._closest(), min(self.dur, span / factor))
        self._look((a + at * (span - new), new), smooth)

    def zoom_reset(self):
        self._look((0.0, self.dur), True)

    def follow(self):
        """Go back to the playhead if the user was looking somewhere else."""
        self._away = False

    def _keep_up(self):
        """While zoomed in, turn the page when the playhead leaves the view."""
        if self._in_goal(self.pos):
            self._away = False
        elif not (self._away or self.drag or self._sdrag or self._grab is not None):
            span = self._goal[1]
            a, b, on = self.loop
            if on and a <= self.pos <= b and b - a <= span:  # the whole loop fits: no more turning
                self._show(((a + b - span) / 2, span), True)
            else:
                self._show((self.pos - 0.08 * span, span), True)

    def event(self, e):
        if e.type() == QEvent.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:  # pinch on a Mac
            self.zoom(max(0.2, 1 + e.value()), e.position().x())
            return True
        return super().event(e)

    def wheelEvent(self, e):
        d, fine = e.angleDelta(), e.pixelDelta()
        if e.modifiers() & Qt.ControlModifier:  # a pinch on a Windows touchpad arrives like this too
            self.zoom(1.25 ** ((d.y() or d.x()) / 120), e.position().x())
            return
        dx = d.x()
        if e.modifiers() & Qt.ShiftModifier and not dx:
            dx = d.y()
        elif abs(dx) <= abs(d.y()):
            dx = 0
        if not dx or not self._zoomed():
            e.ignore()  # scrolls the page
            return
        px = fine.x() or dx / 120 * self.width() / 10
        self._look((self.view[0] - px / max(1, self.width()) * self.view[1], self.view[1]))

    def _in_overview(self, y):
        return self._zoomed() and y >= self.height() - self.FOOT

    def _overview_t(self, x):
        return x / max(1, self._free) * self.dur

    def _overview_x(self, t):
        return t / self.dur * max(1, self._free)

    def _frame_edge(self, x):
        """'left' or 'right' when x is on that edge of the frame in the strip, else ''."""
        a, b = self._overview_x(self._goal[0]), self._overview_x(sum(self._goal))
        inside = min(5, (b - a) / 4)  # keep room to grab the middle of a narrow frame
        if a - 6 <= x <= a + inside:
            return 'left'
        return 'right' if b - inside <= x <= b + 6 else ''

    def _drag_frame(self, t):
        """The mouse drags the frame, or one of its edges, to second t. The other edge stays where it is."""
        what, past = self._grab
        a, span = self._goal
        t, b = t - past, a + span
        if what == 'left':
            t = max(0.0, min(b - self._closest(), t))
            self._look((t, b - t))
        elif what == 'right':
            self._look((a, max(self._closest(), min(self.dur - a, t - a))))
        else:
            self._look((t, span))

    def _drop_drag(self):
        self.drag = self._sdrag = self._grab = None
        self._edge.stop()

    def _drag_on(self):
        """The mouse is held past the edge while dragging: move the view along."""
        x = self._edge_x
        over = x - self.width() if x > self.width() else min(0, x)
        if not over or not (self.drag or self._sdrag):
            self._edge.stop()
            return
        a, span = self.view
        self._look((a + max(-1.0, min(1.0, over / 100)) * 0.04 * span, span))
        self._drag_to(x)

    def _drag_to(self, x):
        self._edge_x = x
        if self._zoomed() and not 0 <= x <= self.width() and not self._edge.isActive():
            self._edge.start()
        if self._sdrag:
            self._drag_t = self._t(x)
        elif self.drag:
            self.drag[2] = self._t(x)
        self.update()

    def _x(self, t):
        return (t - self.view[0]) / self.view[1] * self.width() if self.view[1] else 0

    def _px(self, t):
        return int(max(-1, min(self.width() + 1, self._x(t))))

    def set_pos(self, p):
        # Called 30 times a second: only redraw when the playhead actually moves a pixel,
        # so a paused song (or a slow one on a wide window) costs next to nothing.
        old, self.pos = self.pos, p
        if self._zoomed():
            self._keep_up()
        if self._px(p) != self._px(old) or (self._zoomed() and int(self._overview_x(p)) != int(self._overview_x(old))):
            self.update()

    def _heights(self, view, W):
        """The waveform bars of this part of the song on W pixels: (x of the first bar, how high each one is, 0..1).
        There is one every 2 pixels, and they keep to the same places in the song, so they don't flicker when
        the view moves."""
        n = len(self.peaks)
        step = 2 * view[1] / W
        k = np.arange(int(view[0] / step), int((view[0] + view[1]) / step) + 1)
        first = (k * step / self.dur * n + 1e-6).astype(np.int64)
        k, first = k[first < n], first[first < n]
        if not len(k):
            return 0, first
        width = max(1, round(min(step / self.dur, 1 / COLS) * n))  # never coarser than the whole song is drawn
        ends = np.minimum(first + width, n)
        tops = np.maximum.reduceat(np.append(self.peaks, 0), np.stack([first, ends], 1).ravel())[::2]
        return int(round((k[0] * step - view[0]) / step * 2)), tops

    def _bar_images(self, view, W, H, mid, amp, colors):
        """The waveform bars drawn once in each colour."""
        dpr = self.devicePixelRatioF()
        x0, tops = self._heights(view, W)
        imgs = []
        for col in colors:
            pm = QPixmap(max(1, int(W * dpr)), max(1, int(H * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            q = QPainter(pm)
            col = QColor(col)
            for i, v in enumerate((tops * amp * 0.95 + 0.5).tolist()):
                q.fillRect(x0 + 2 * i, int(mid - v), 1, max(1, int(2 * v)), col)
            q.end()
            imgs.append(pm)
        return imgs

    def _draw_bars(self, p, cache, view, y, W, H, mid, amp, colors, pos):
        """Draw the waveform bars at height y, in the first colour up to pos and in the second after it. The images
        are kept in the attribute called cache until the song, the view or the size changes."""
        key = (view, W, H, mid, self.devicePixelRatioF(), id(self.peaks))
        if getattr(self, cache) is None or getattr(self, cache)[0] != key:
            setattr(self, cache, (key, self._bar_images(view, W, H, mid, amp, colors)))
        played, rest = getattr(self, cache)[1]
        pw = max(0, min(W, math.ceil((pos - view[0]) / view[1] * W)))  # columns before the playhead are "played"
        for pm, a, b in ((played, 0, pw), (rest, pw, W)):
            if b > a:
                d = pm.devicePixelRatio()
                p.drawPixmap(QRectF(a, y, b - a, H), pm, QRectF(a * d, 0, (b - a) * d, H * d))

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
        return self.view[0] + max(0.0, min(1.0, x / max(1, self.width()))) * self.view[1]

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
        if self._in_overview(y):
            if x <= self._free:
                t, (a, span), edge = self._overview_t(x), self._goal, self._frame_edge(x)
                if edge:
                    self._grab = (edge, t - (a if edge == 'left' else a + span))
                else:
                    self._grab = ('move', t - a if a <= t <= a + span else span / 2)
                    self._look((t - self._grab[1], span), True)
            return
        if y < self.STRIP and not self.sections:
            if self._find_rect and self._find_rect.contains(e.position()) and not self.finding:
                self.find_sections.emit()
            return
        if y < self.STRIP and self.sections:
            i = self._section_at(x)
            on_pill = any(r.left() - 2 <= x <= r.right() + 2 for r, j in self._pills if j == i) \
                and self.sections[i]['t'] >= self.view[0]  # else only its name is in view, not where it starts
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
        if self._grab is not None:
            self._drag_frame(self._overview_t(x))
            return
        if not (self._sdrag or self.drag):
            on_edge = self._in_overview(y) and self._frame_edge(x)
            self.setCursor(Qt.SizeHorCursor if on_edge else Qt.PointingHandCursor)
        if not self.dur or (self._in_overview(y) and not (self._sdrag or self.drag)):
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
                self._drag_to(x)
            return
        if self.drag:
            if abs(x - self.drag[0]) > 6:
                self.drag[3] = True
            self._drag_to(x)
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
        elif self._in_overview(y):
            self.setToolTip('The whole song. Click or drag to look at another part. '
                            'Drag an edge of the frame to zoom.')
        else:
            self.setToolTip(self.TIP)

    def mouseReleaseEvent(self, e):
        self._edge.stop()
        if self._grab is not None:
            self._grab = None
            self._place_buttons()  # the strip goes away if the whole song is in view now
            self.update()
            return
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
        if not self.dur or self._in_overview(e.pos().y()):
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
        zoomed = self._zoomed()
        foot = H - self.FOOT if zoomed else H  # the times are above this
        gap = self._bar_gap()
        base, top = foot - self.FOOT, S + (16 if gap else 6)
        mid, amp = (base + top) / 2, (base - top) / 2
        x = self._x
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
                if x1 <= 0 or x0 >= W:
                    continue
                begins, x0, x1 = x0 >= 0, max(0, x0), min(W, x1)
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
                if begins:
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
        if a is not None and b is not None and x(b) >= 0 and x(a) <= W:
            la, lb = max(0, int(x(a))), min(W, int(x(b)))
            p.fillRect(la, S, max(1, lb - la), base + 3 - S,
                       QColor(76, 201, 240, 60) if on else QColor(255, 255, 255, 18))
        if self.peaks is not None and len(self.peaks):
            if gap:
                self._draw_bar_lines(p, gap, S, base)
            self._draw_bars(p, '_bars', self.view, 0, W, H, mid, amp, (INK, '#6f675d'), self.pos)
            if zoomed:
                self._draw_overview(p, foot)
        p.setPen(QColor('#7d756a'))
        f = QFont()
        f.setPointSize(9)
        p.setFont(f)
        if self.dur:
            a0, span = self.view
            step = next((s_ for s_ in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600) if W / (span / s_) > 60), 1200)
            end = W if zoomed else self._free
            t = math.ceil(a0 / step) * step
            while t <= a0 + span:
                tx = int(x(t))
                if tx < end - 30:
                    p.drawLine(tx, base + 2, tx, base + 6)
                    p.drawText(tx + 3, foot - 4, fmt(t))
                t += step
        pen = QPen(QColor(LOOP))
        pen.setWidth(2)
        p.setPen(pen)
        if not (self.drag and self.drag[3]):
            for t, lab in ((self.loop[0], 'A'), (self.loop[1], 'B')):
                if t is not None and -1 <= x(t) <= W:
                    p.drawLine(int(x(t)), S, int(x(t)), base + 3)
                    p.drawText(int(min(W - 12, x(t) + 4)), S + 14, lab)
        pen = QPen(QColor('#ff4d6d'))
        pen.setWidth(3)
        p.setPen(pen)
        if -2 <= x(self.pos) <= W + 2:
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

    def _bar_gap(self):
        """Pixels from one bar line to the next, or 0 when they are too close together to show."""
        if len(self.bar_lines) < 2 or not self._zoomed():
            return 0
        gap = (self.bar_lines[-1] - self.bar_lines[0]) / (len(self.bar_lines) - 1) / self.view[1] * self.width()
        return gap if gap >= 14 else 0

    def _draw_bar_lines(self, p, gap, top, base):
        """The bar lines, numbered as in the lead sheet as often as there is room."""
        f = QFont()
        f.setPixelSize(10)
        p.setFont(f)
        every = next((n for n in (1, 2, 4) if n * gap >= 34), 4)
        ends = [self._x(t) for t in self.loop[:2] if t is not None]
        for i, t in enumerate(self.bar_lines):
            bx = int(self._x(t))
            if not -1 <= bx <= self.width():
                continue
            p.fillRect(bx, top, 1, base + 3 - top, QColor(255, 255, 255, 46 if i % every == 0 else 26))
            if i % every == 0 and not any(-14 < e_ - bx < 24 for e_ in ends):  # there it says A or B
                p.setPen(QColor(SOFT))
                p.drawText(bx + 4, top + 12, str(i + 1))

    def _draw_overview(self, p, top):
        """The whole song in a thin strip, with a frame around the part that is shown above it."""
        W, H = max(1, self._free), self.FOOT - 4
        y, at = top + 2, self._overview_x
        p.fillRect(0, y, W, H, QColor('#181614'))
        a, b, on = self.loop
        if a is not None and b is not None:
            p.fillRect(QRectF(at(a), y, max(1, at(b) - at(a)), H), QColor(76, 201, 240, 80 if on else 40))
        self._draw_bars(p, '_small', (0.0, self.dur), y, W, H, H / 2, H / 2 - 1, ('#a59d91', '#5a534c'), self.pos)
        r = QRectF(at(self.view[0]), y, max(6, at(self.view[1])), H)
        r.moveRight(min(W, r.right()))
        p.fillRect(QRectF(0, y, r.left(), H), QColor(20, 18, 16, 130))
        p.fillRect(QRectF(r.right(), y, W - r.right(), H), QColor(20, 18, 16, 130))
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(INK), 1))
        p.setBrush(QColor(255, 255, 255, 28))
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(INK))
        for edge in (r.left(), r.right()):  # handles
            p.drawRoundedRect(QRectF(min(max(0, edge - 2), W - 4), y + 3, 4, H - 6), 2, 2)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(QRectF(at(self.pos) - 1, y, 2, H), QColor('#ff4d6d'))
