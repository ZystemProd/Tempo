"""Colours, the style sheet, icons and how times and sizes are written: what every window shares."""
import json
import os

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap, QPolygonF

APP = 'Tempo'
INK, BG, PANEL, LINE, SOFT, ACC = '#f1ece2', '#151311', '#1f1c1a', '#34302d', '#a59d91', '#c8174a'
LOOP = '#4cc9f0'  # loop markers and region; the playhead stays red
STEM_LABELS = {'vocals': 'Vocals', 'drums': 'Drums', 'bass': 'Bass', 'other': 'Other', 'piano': 'Piano', 'guitar': 'Guitar'}
QSS = f"""
* {{ color: {INK}; font-size: 14px; }}
QMainWindow, QWidget#root, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
QToolBar {{ background: {BG}; border: 0; border-bottom: 4px solid {ACC}; padding: 8px 16px; spacing: 8px; }}
QGroupBox {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 10px; margin-top: 18px; padding: 6px 10px 8px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; top: 2px; color: {SOFT}; font-weight: 600; }}
QPushButton {{ background: #2a2624; border: 1px solid {LINE}; border-radius: 8px; padding: 5px 10px; min-height: 20px; }}
QPushButton:hover {{ background: #36312e; }}
QPushButton:checked, QPushButton#accent {{ background: {ACC}; border-color: {ACC}; color: white; }}
QPushButton:disabled {{ color: #6f685f; }}
QPushButton#loopOn:checked {{ background: {LOOP}; border-color: {LOOP}; color: #0d1b22; }}
QPushButton#badge {{ background: rgba(76, 201, 240, 0.14); border: 1px solid {LOOP}; border-radius: 11px; color: {LOOP}; font-size: 12px; font-weight: 600; padding: 2px 9px; min-height: 0; }}
QPushButton#badge:hover {{ background: rgba(76, 201, 240, 0.28); }}
QPushButton#play {{ background: {ACC}; border: 0; border-radius: 26px; min-width: 52px; max-width: 52px; min-height: 52px; max-height: 52px; padding: 0; }}
QPushButton#play:hover {{ background: #de2a5d; }}
QPushButton#play:pressed {{ background: #a01240; }}
QPushButton#round {{ background: transparent; border: 1px solid {LINE}; border-radius: 20px; min-width: 40px; max-width: 40px; min-height: 40px; max-height: 40px; padding: 0; }}
QPushButton#round:hover {{ background: #2a2624; border-color: #5a534c; }}
QPushButton#round:pressed {{ background: #36312e; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: #121110; border: 1px solid {LINE}; border-radius: 8px; padding: 6px 8px; selection-background-color: {ACC}; }}
QComboBox QAbstractItemView {{ background: {PANEL}; selection-background-color: {ACC}; }}
QTableView, QListWidget {{ background: #121110; border: 1px solid {LINE}; border-radius: 8px; gridline-color: {LINE}; selection-background-color: #5a1428; alternate-background-color: #181615; }}
QListWidget::item {{ padding: 7px 8px; border-radius: 6px; }}
QListWidget::item:selected {{ background: {ACC}; color: white; }}
QHeaderView::section {{ background: {PANEL}; color: {SOFT}; border: 0; border-bottom: 1px solid {LINE}; padding: 6px; font-weight: 600; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid #6a625b; border-radius: 8px; background: #121110; }}
QRadioButton::indicator:checked {{ width: 6px; height: 6px; border: 5px solid {ACC}; background: white; }}
QSlider::groove:horizontal {{ height: 6px; background: {LINE}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACC}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {INK}; width: 18px; height: 18px; margin: -7px 0; border-radius: 9px; }}
QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 10px; background: {PANEL}; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {SOFT}; padding: 8px 14px; font-weight: 600; }}
QTabBar::tab:selected {{ color: {INK}; border-bottom: 3px solid {ACC}; }}
QStatusBar {{ color: {SOFT}; }}
QLabel#big {{ font-size: 34px; font-weight: 700; }}
QLabel#title {{ font-size: 19px; font-weight: 700; }}
QLabel#soft {{ color: {SOFT}; }}
QFrame#updateHead {{ background: {ACC}; }}
QLabel#updateTitle {{ font-size: 22px; font-weight: 700; }}
QDialog#update, QDialog#update QScrollArea, QWidget#updateList {{ background: {INK}; }}
QDialog#update QLabel {{ color: {BG}; }}
QDialog#update QLabel#soft {{ color: #6b6258; }}
QDialog#update QLabel#updateTitle {{ color: white; }}
QDialog#update QLabel#updateSub {{ color: #ffd9e3; }}
QDialog#update QPushButton {{ background: transparent; border-color: #b5aa99; color: {BG}; padding: 6px 16px; }}
QDialog#update QPushButton:hover {{ background: #e2dbcc; }}
QDialog#update QPushButton#accent {{ background: {ACC}; border-color: {ACC}; color: white; }}
QDialog#update QPushButton#accent:hover {{ background: #de2a5d; }}
QDialog#update QScrollBar::handle {{ background: #cfc5b5; }}
QLabel#time {{ font-size: 18px; font-weight: 600; }}
QListWidget#lyrics {{ background: {BG}; border: 0; font-size: 16px; }}
QListWidget#lyrics::item {{ padding: 4px 2px; border-radius: 0; }}
QListWidget#lyrics::item:selected {{ background: transparent; }}
QFrame#lyricsPanel {{ border-left: 1px solid {LINE}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: #4a4440; border-radius: 4px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: #6a625b; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
QMenu {{ background: {PANEL}; border: 1px solid {LINE}; }}
QMenu::item:selected {{ background: {ACC}; }}
QProgressBar {{ border: 1px solid {LINE}; border-radius: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {ACC}; }}
"""


def fmt_bytes(n):
    mb = n / (1024 * 1024)
    if mb >= 1024:
        return '%.1f GB' % (mb / 1024)
    return '%d MB' % max(1, round(mb))


def fmt(t, tenths=False):
    t = max(0.0, float(t or 0))
    m, s = divmod(t, 60)
    return '%d:%04.1f' % (m, s) if tenths else '%d:%02d' % (m, int(s))


def make_icon(kind, color, size=48):
    """Crisp vector transport icons, drawn the same on Windows and Mac."""
    pm = QPixmap(size * 3, size * 3)
    pm.setDevicePixelRatio(3)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = QColor(color)
    s = float(size)
    if kind == 'play':
        path = QPainterPath()
        path.moveTo(s * 0.36, s * 0.24)
        path.lineTo(s * 0.78, s * 0.50)
        path.lineTo(s * 0.36, s * 0.76)
        path.closeSubpath()
        pen = QPen(c, s * 0.09)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(c)
        p.drawPath(path)
    elif kind == 'pause':
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        w = s * 0.15
        for x in (0.29, 0.56):
            p.drawRoundedRect(QRectF(s * x, s * 0.24, w, s * 0.52), w * 0.3, w * 0.3)
    elif kind == 'stems':  # stacked layers: a song split into its instruments
        p.setPen(Qt.NoPen)
        for i, (col, w) in enumerate(((LOOP, 0.80), (ACC, 0.62), (INK, 0.72))):
            p.setBrush(QColor(col))
            y = s * (0.16 + i * 0.27)
            p.drawRoundedRect(QRectF(s * 0.10, y, s * w, s * 0.17), s * 0.08, s * 0.08)
    elif kind == 'fit':  # an arrow from edge to edge: the whole song again
        pen = QPen(c, s * 0.09)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        for d in (-1, 1):
            edge, tip = s * (0.5 + 0.42 * d), s * (0.5 + 0.27 * d)
            p.drawLine(QPointF(edge, s * 0.22), QPointF(edge, s * 0.78))
            p.drawLine(QPointF(s * 0.5, s * 0.5), QPointF(tip, s * 0.5))
            p.drawPolyline(QPolygonF([QPointF(tip - d * s * 0.14, s * 0.36), QPointF(tip, s * 0.5),
                                      QPointF(tip - d * s * 0.14, s * 0.64)]))
    else:  # 'back' / 'fwd': circular arrow with a 5 inside
        back = kind == 'back'
        pen = QPen(c, s * 0.075)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        r = QRectF(s * 0.17, s * 0.19, s * 0.66, s * 0.66)
        p.drawArc(r, 90 * 16, (-290 if back else 290) * 16)
        cx, top = r.center().x(), r.top()
        d = -1 if back else 1
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(cx + d * s * 0.13, top), QPointF(cx - d * s * 0.03, top - s * 0.11),
                                 QPointF(cx - d * s * 0.03, top + s * 0.11)]))
        f = QFont()
        f.setPixelSize(int(s * 0.30))
        f.setBold(True)
        p.setFont(f)
        p.setPen(c)
        p.drawText(r, Qt.AlignCenter, '5')
    p.end()
    return QIcon(pm)


def _size(n):
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return ('%d %s' % (n, unit)) if unit == 'bytes' else ('%.1f %s' % (n, unit))
        n /= 1024.0


def stem_names(song):
    try:
        names = json.loads(song.get('stems') or '[]') if song else []
    except ValueError:
        names = []
    return names if isinstance(names, list) else []


def stem_list_text(names):
    return ', '.join(STEM_LABELS.get(n, n.title()) for n in names)


_ICONS = {}


def stems_icon(split=True):
    """The split icon, or an empty one of the same size so all titles line up."""
    if split not in _ICONS:
        if split:
            _ICONS[split] = make_icon('stems', INK, 16)
        else:
            pm = QPixmap(16, 16)
            pm.fill(Qt.transparent)
            _ICONS[split] = QIcon(pm)
    return _ICONS[split]


def dark_palette():
    pal = QPalette()
    for role, col in ((QPalette.Window, BG), (QPalette.Base, '#121110'), (QPalette.AlternateBase, '#181615'),
                      (QPalette.Text, INK), (QPalette.WindowText, INK), (QPalette.Button, '#2a2624'),
                      (QPalette.ButtonText, INK), (QPalette.Highlight, ACC), (QPalette.HighlightedText, '#ffffff'),
                      (QPalette.ToolTipBase, PANEL), (QPalette.ToolTipText, INK), (QPalette.PlaceholderText, '#7d756a')):
        pal.setColor(role, QColor(col))
    return pal


def app_icon():
    """Tempo's icon (the split waveform), with a simpler drawing at the small sizes."""
    icon = QIcon()
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        path = os.path.join(folder, 'icon-%d.png' % size)
        if os.path.isfile(path):
            icon.addFile(path, QSize(size, size))
    return icon
