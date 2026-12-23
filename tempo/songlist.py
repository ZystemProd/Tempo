"""The list of songs and the sidebar with collections, with dragging between them."""
import json
import os
import time

from PySide6.QtCore import QAbstractTableModel, QByteArray, QMimeData, QModelIndex, QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QListWidget, QStyledItemDelegate, QTableView

from .look import ACC, fmt, stem_list_text, stem_names, stems_icon

MIME = 'application/x-tempo-song-ids'


class SongModel(QAbstractTableModel):
    COLS = ['★', 'Title', 'Artist', 'Length', 'BPM', 'Key', 'Tags', 'Last played']

    def __init__(self):
        super().__init__()
        self.rows = []
        self.playing_id = None

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        for r in rows:
            r['_missing'] = not os.path.exists(r['path'])
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLS[s]

    def data(self, idx, role=Qt.DisplayRole):
        r = self.rows[idx.row()]
        c = idx.column()
        if role == Qt.DisplayRole:
            if c == 0:
                return '★' if r['favorite'] else '☆'
            if c == 1:
                return ('▶  ' if r['id'] == self.playing_id else '') + (r['title'] or '')
            if c == 2:
                return r['artist'] or ''
            if c == 3:
                return fmt(r['duration']) if r['duration'] else ''
            if c == 4:
                return ('%g' % r['bpm']) if r['bpm'] else ''
            if c == 5:
                return r['key'] or ''
            if c == 6:
                return r['tags'] or ''
            if c == 7:
                return time.strftime('%Y-%m-%d', time.localtime(r['last_played'])) if r['last_played'] else ''
        if role == Qt.UserRole:
            return [r['favorite'], (r['title'] or '').lower(), (r['artist'] or '').lower(), r['duration'] or 0,
                    r['bpm'] or 0, r['key'] or '', (r['tags'] or '').lower(), r['last_played'] or 0][c]
        if role == Qt.ForegroundRole:
            if r['_missing']:
                return QColor('#6f675d')
            if c == 0 and r['favorite']:
                return QColor('#ff4d6d')
        if role == Qt.DecorationRole and c == 1:
            return stems_icon(bool(stem_names(r)))
        if role == Qt.ToolTipRole and r['_missing']:
            return 'File not found: ' + r['path']
        if role == Qt.ToolTipRole and c == 1 and stem_names(r):
            return 'Split into instruments: ' + stem_list_text(stem_names(r))
        if role == Qt.TextAlignmentRole and c in (3, 4):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.FontRole and r['id'] == self.playing_id:
            f = QFont()
            f.setBold(True)
            return f

    def flags(self, idx):
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled

    def mimeTypes(self):
        return [MIME]

    def mimeData(self, idxs):
        ids = sorted({self.rows[i.row()]['id'] for i in idxs})
        m = QMimeData()
        m.setData(MIME, QByteArray(json.dumps(ids).encode()))
        return m


def drag_pixmap(text, dpr=1.0):
    """A small, see-through label for dragging songs: sits below-right of the cursor
    so the place you drop on stays visible."""
    f = QFont()
    f.setPixelSize(13)
    f.setBold(True)
    fm = QFontMetrics(f)
    text = fm.elidedText(text, Qt.ElideRight, 260)
    pad_x, off_x, off_y = 12, 22, 4  # empty space up-left keeps the label clear of the cursor
    w, h = fm.horizontalAdvance(text) + 2 * pad_x, 28
    pm = QPixmap(int((w + off_x) * dpr), int((h + off_y) * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setOpacity(0.82)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ACC))
    p.drawRoundedRect(QRectF(off_x, off_y, w, h), h / 2, h / 2)
    p.setOpacity(1.0)
    p.setPen(QColor('#ffffff'))
    p.setFont(f)
    p.drawText(QRectF(off_x, off_y, w, h), Qt.AlignCenter, text)
    p.end()
    return pm


class SongTable(QTableView):
    """Song list whose drag image is a small label instead of a picture of the whole rows."""

    def startDrag(self, actions):
        idxs = self.selectionModel().selectedRows(1)
        if not idxs:
            return
        mime = self.model().mimeData(idxs)
        if mime is None:
            return
        n = len(idxs)
        title = str(self.model().data(idxs[0]) or '').replace('▶', '').strip()
        text = ('♪  ' + title) if n == 1 else '♪  %d songs' % n
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(drag_pixmap(text, self.devicePixelRatioF()))
        drag.setHotSpot(QPoint(0, 0))
        drag.exec(Qt.CopyAction)


class _DropTargetDelegate(QStyledItemDelegate):
    """Paints the 'drop here' highlight under the item text (the style sheet would hide an item colour)."""

    def __init__(self, sidebar):
        super().__init__(sidebar)
        self.sidebar = sidebar

    def paint(self, painter, option, index):
        hl = self.sidebar._hl
        if hl is not None and self.sidebar.row(hl) == index.row():
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(ACC), 1.5))
            painter.setBrush(QColor(200, 23, 74, 120))
            painter.drawRoundedRect(QRectF(option.rect).adjusted(1, 1, -1, -1), 6, 6)
            painter.restore()
        super().paint(painter, option, index)


class Sidebar(QListWidget):
    """Library views and collections. Songs (or audio files) can be dropped on a collection;
    the collection under the cursor lights up while dragging."""
    dropped = Signal(int, list)
    files_dropped = Signal(object, list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self._hl = None
        self.setItemDelegate(_DropTargetDelegate(self))

    @staticmethod
    def _cid(it):
        key = str(it.data(Qt.UserRole)) if it else ''
        return int(key.split(':')[1]) if key.startswith('collection:') else None

    def _highlight(self, it):
        if it is self._hl:
            return
        self._hl = it
        self.viewport().update()

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(MIME) or md.hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        it = self.itemAt(e.position().toPoint())
        cid = self._cid(it)
        if cid is not None:
            self._highlight(it)
            e.acceptProposedAction()
        elif e.mimeData().hasUrls():  # files dropped elsewhere in the sidebar: just add to the library
            self._highlight(None)
            e.acceptProposedAction()
        else:
            self._highlight(None)
            e.ignore()

    def dragLeaveEvent(self, e):
        self._highlight(None)

    def dropEvent(self, e):
        it = self.itemAt(e.position().toPoint())
        cid = self._cid(it)
        self._highlight(None)
        md = e.mimeData()
        if md.hasFormat(MIME) and cid is not None:
            self.dropped.emit(cid, json.loads(bytes(md.data(MIME)).decode()))
            e.acceptProposedAction()
        elif md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if paths:
                self.files_dropped.emit(cid, paths)
                e.acceptProposedAction()
