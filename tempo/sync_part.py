"""Keeping the library in step with a folder in Google Drive or the like."""
import os
import threading
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog

from .dialogs import SyncDialog, cloud_start_dir
from .folders import data_dir
from .library import Library
from .look import _size
from .sync import SyncFolder, resolve_root


class SyncPart:
    """Part of the main window (see MainWindow in app.py)."""

    def _update_sync_btn(self):
        if self._sync_missing:
            self.sync_btn.setText('Sync ⚠')
            self.sync_btn.setToolTip('The sync folder can\'t be found. Is Google Drive (or your sync app) running?')
        elif self.sync:
            self.sync_btn.setText('Synced')
            when = time.strftime('%H:%M', time.localtime(self._last_sync)) if self._last_sync else 'not yet'
            self.sync_btn.setToolTip('Syncing with %s\nLast checked: %s' % (self.sync.root, when))
        else:
            self.sync_btn.setText('Sync')
            self.sync_btn.setToolTip('Keep your library on all your computers')

    def open_sync(self):
        root = self.sync.root if self.sync else ''
        if self._sync_missing:
            root = self.settings.value('sync_folder', '')
        d = SyncDialog(self, root)
        if not d.exec():
            return
        if d.action == 'off':
            if QMessageBox.question(self, 'Turn off sync', 'Stop syncing this computer? Your songs and library '
                                    'stay as they are; changes are just no longer shared.') == QMessageBox.Yes:
                self.sync = None
                self.lib.sync = None
                self._sync_missing = False
                self.settings.remove('sync_folder')
                self._update_sync_btn()
                self.status('Sync turned off')
        elif d.action == 'choose':
            chosen = QFileDialog.getExistingDirectory(self, 'Choose the folder to sync through '
                                                      '(for example in Google Drive)', cloud_start_dir())
            if chosen:
                self._start_sync(chosen)

    def _start_sync(self, chosen):
        root = resolve_root(chosen)
        existing = os.path.isdir(os.path.join(root, 'data', 'songs'))
        try:
            sync = SyncFolder(root)
        except OSError as e:
            QMessageBox.warning(self, 'Sync', 'Tempo can\'t use that folder:\n%s' % e)
            return
        probe = Library(self.db_path, sync)
        n, size = probe.to_copy()
        msg = ('Tempo will sync your library through:\n%s\n\n' % root)
        if existing:
            msg += 'This folder already has a Tempo library. It will be combined with the one on this computer.\n\n'
        if n:
            msg += ('%d song%s (%s) will be copied into the folder so your other computers can play them. '
                    'The original files stay where they are.' % (n, '' if n == 1 else 's', _size(size)))
        else:
            msg += 'All your songs are already in the folder.'
        if QMessageBox.question(self, 'Start syncing', msg) != QMessageBox.Yes:
            return
        dlg = QProgressDialog('Setting up sync…', None, 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self._join_dlg = dlg
        self._join_sync = sync
        db, old = self.db_path, lambda row: os.path.join(data_dir(), 'stems', str(row['id']))

        def work():
            try:
                lib = Library(db, sync)
                lib.join(old, lambda i, total, title: self.bus.join_progress.emit(i, total, title))
                self.bus.joined.emit('')
            except Exception as e:
                self.bus.joined.emit(str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_join_progress(self, i, total, title):
        try:
            self._join_dlg.setMaximum(max(1, total))
            self._join_dlg.setValue(i)
            self._join_dlg.setLabelText('Copying songs into the sync folder…\n%s' % title if title else 'Finishing…')
        except Exception:
            pass

    def _on_joined(self, err):
        try:
            self._join_dlg.close()
        except Exception:
            pass
        if err:
            QMessageBox.warning(self, 'Sync', 'Setting up sync did not finish:\n%s\n\nYou can try again; '
                                'nothing is lost.' % err)
            return
        self.sync = self._join_sync
        self.lib.sync = self.sync
        self._sync_missing = False
        self.settings.setValue('sync_folder', self.sync.root)
        self._last_sync = time.time()
        self._update_sync_btn()
        self.refresh_sidebar()
        self.refresh()
        if self.song:
            self.song = self.lib.get(self.song['id']) or self.song
        self.status('Sync is on. Your other computers can now choose the same folder.')

    def _poll_sync(self):
        if self._sync_missing and not self.sync:
            root = self.settings.value('sync_folder', '')
            if root and os.path.isdir(root):  # the drive came back
                try:
                    self.sync = SyncFolder(root)
                    self.lib.sync = self.sync
                    self._sync_missing = False
                    self._update_sync_btn()
                except OSError:
                    pass
        if not self.sync or self._sync_busy:
            return
        self._sync_busy = True
        sync, db = self.sync, self.db_path

        def work():
            try:
                lib = Library(db, sync)
                n = lib.apply_remote(*sync.changed())
                n += lib.scan_new()
                self.bus.synced.emit(n, lib.damaged, '')
            except Exception as e:
                self.bus.synced.emit(0, 0, str(e) or type(e).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_synced(self, n, damaged, err):
        self._sync_busy = False
        if err:
            self.statusBar().showMessage('Sync problem: ' + err, 5000)
            return
        self._last_sync = time.time()
        self._update_sync_btn()
        if damaged:
            self.status('%s in the sync folder can\'t be read. Everything else is in sync.'
                        % ('1 file' if damaged == 1 else '%d files' % damaged))
        if n:
            self.refresh_sidebar()
            self.refresh()
            if self.song:
                fresh = self.lib.get(self.song['id'])
                if fresh:
                    self.song = fresh
                    self._update_title()
                else:  # removed on another computer
                    self._close_song()
            self._queue_analysis()
