"""The windows for sync and for the details of a song."""
import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)


class SyncDialog(QDialog):
    """Explains sync and lets you pick, change or turn off the sync folder."""

    def __init__(self, parent, root):
        super().__init__(parent)
        self.setWindowTitle('Sync between computers')
        self.setMinimumWidth(520)
        self.action = None
        v = QVBoxLayout(self)
        v.setSpacing(10)
        intro = QLabel('Keep the same library on all your computers. Choose a folder that Google Drive, '
                       'Dropbox, iCloud Drive or OneDrive keeps in sync. Tempo keeps your songs, collections, '
                       'song details, favourites, lyrics and separated instruments there.')
        intro.setWordWrap(True)
        v.addWidget(intro)
        state = QLabel(('<b>Sync is on.</b><br>' + root.replace('&', '&amp;').replace('<', '&lt;'))
                       if root else '<b>Sync is off.</b> Your library is only on this computer.')
        state.setWordWrap(True)
        state.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(state)
        tips = QLabel('Tips\n'
                      '• Google Drive: in the Drive app\'s settings choose “Mirror files”, or right-click the '
                      'Tempo Library folder and make it available offline, so songs open instantly.\n'
                      '• On your other computer, open Tempo, click Sync and choose the same folder.\n'
                      '• If the same song is changed on two computers at once, both changes are kept. If both changed the '
                      'same thing, such as the lyrics, the latest is kept.')
        tips.setObjectName('soft')
        tips.setWordWrap(True)
        v.addWidget(tips)
        row = QHBoxLayout()
        pick = QPushButton('Change folder…' if root else 'Choose sync folder…', objectName='accent')
        pick.clicked.connect(lambda: self._done('choose'))
        row.addWidget(pick)
        if root:
            off = QPushButton('Turn off sync')
            off.clicked.connect(lambda: self._done('off'))
            row.addWidget(off)
        row.addStretch(1)
        close = QPushButton('Close')
        close.clicked.connect(self.reject)
        row.addWidget(close)
        v.addLayout(row)

    def _done(self, action):
        self.action = action
        self.accept()


def cloud_start_dir():
    """Where the folder picker opens: the Google Drive folder if the Drive app is installed."""
    home = os.path.expanduser('~')
    if sys.platform == 'darwin':
        cs = os.path.join(home, 'Library', 'CloudStorage')
        if os.path.isdir(cs):
            for name in sorted(os.listdir(cs)):
                if name.startswith('GoogleDrive'):
                    return os.path.join(cs, name)
            return cs
    elif sys.platform == 'win32':
        for d in ('G:\\My Drive', 'G:\\Min enhet', 'G:\\'):
            if os.path.isdir(d):
                return d
    return home


class InfoDialog(QDialog):
    def __init__(self, parent, song, all_tags):
        super().__init__(parent)
        self.setWindowTitle('Song details')
        self.setMinimumWidth(460)
        f = QFormLayout(self)
        self.title = QLineEdit(song['title'] or '')
        self.artist = QLineEdit(song['artist'] or '')
        self.album = QLineEdit(song['album'] or '')
        self.bpm = QDoubleSpinBox()
        self.bpm.setRange(0, 400)
        self.bpm.setDecimals(1)
        self.bpm.setSpecialValueText('Unknown')
        self.bpm.setValue(song['bpm'] or 0)
        self.key = QLineEdit(song['key'] or '')
        self.key.setPlaceholderText('e.g. G major')
        self.tags = QLineEdit(song['tags'] or '')
        self.tags.setPlaceholderText('Comma separated, e.g. Grade 3, Emma, exam piece')
        if all_tags:
            self.tags.setToolTip('Tags in use: ' + ', '.join(all_tags))
        for lab, w in (('Title', self.title), ('Artist', self.artist), ('Album', self.album), ('Tempo (BPM)', self.bpm),
                       ('Key', self.key), ('Tags', self.tags)):
            f.addRow(lab, w)
        path = QLabel(song['path'])
        path.setObjectName('soft')
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow('File', path)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def values(self):
        tags = ', '.join(t.strip() for t in self.tags.text().split(',') if t.strip())
        return dict(title=self.title.text().strip(), artist=self.artist.text().strip(), album=self.album.text().strip(),
                    bpm=self.bpm.value() or None, key=self.key.text().strip(), tags=tags)
