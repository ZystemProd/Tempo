"""A short run through Tempo before a version is published: analyse a made-up song, open the window and
the lead sheet, and write a PDF. No sound card or screen needed. Stops with an error when a step fails."""
import json
import os
import subprocess
import sys
import tempfile
import types
import xml.dom.minidom

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp()
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['TEMPO_DATA_DIR'] = os.path.join(WORK, 'data')
sys.path.insert(0, ROOT)
sys.excepthook = lambda *e: (sys.__excepthook__(*e), os._exit(1))  # also errors inside Qt's own calls

import numpy as np  # noqa: E402
from PySide6.QtCore import QStandardPaths  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QStandardPaths.setTestModeEnabled(True)


class _Stream:
    latency = 0.0

    def __init__(self, **k):
        pass

    start = stop = close = lambda self: None


_sd = types.ModuleType('sounddevice')
_sd.query_devices = lambda kind=None: {'default_samplerate': 44100.0}
_sd.OutputStream = _Stream
sys.modules['sounddevice'] = _sd

from tempo import app as tapp, audio, leadsheet, leadsheet_view, progress  # noqa: E402

# C, F, G and C again, a bar each at 120 beats a minute, with a click on every beat
SR, BARS = 44100, 24
NOTES = {'C': (131, 262, 330, 392), 'F': (175, 262, 349, 440), 'G': (98, 247, 294, 392)}
t = np.arange(SR * 2) / SR
click = np.sin(2 * np.pi * 1500 * t) * ((t * 2) % 1 < 0.02) * np.where(t < 0.5, 0.5, 0.25)
bars = [sum(0.12 * np.sin(2 * np.pi * f * t) for f in NOTES['CFGC'[i % 4]]) + click for i in range(BARS)]
mono = np.concatenate(bars).astype(np.float32)
song = os.path.join(WORK, 'songs', 'Check.wav')
os.makedirs(os.path.dirname(song))
audio.write_wav(song, np.stack([mono, mono], 1), SR)

out = os.path.join(WORK, 'check.json')
subprocess.run([sys.executable, os.path.join(ROOT, 'run_tempo.py'), '--analyze', song, out, 'sections'],
               env=dict(os.environ, TEMPO_LEADSHEET='1', TEMPO_PROGRESS=out + '.progress'), timeout=300, check=True)
with open(out) as f:
    found = json.load(f)
assert not found.get('error'), found.get('error')
assert abs(found['bpm'] - 120) < 2, found['bpm']
assert found['sheet']['chords'], 'no chords found'
print('analysis: %.1f bpm, %s, %d chord changes' % (found['bpm'], found['key'], len(found['sheet']['chords'])))

draft = progress.read_draft(out + '.progress')
assert draft and draft[1]['heard'] > 40, 'no lead sheet to show during the analysis'

QApplication.setApplicationName('Tempo')
qa = QApplication([])
qa.setStyle('Fusion')
qa.setPalette(tapp.dark_palette())
qa.setStyleSheet(tapp.QSS)


def settle():
    for _ in range(5):
        qa.processEvents()


w = tapp.MainWindow()
w.analyzer.add = lambda *a, **k: None  # already analysed
w.lib.add_paths([os.path.dirname(song)])
sid = next(r['id'] for r in w.lib.songs('all', 'Check') if r['path'] == song)  # not of an earlier run
w.lib.update(sid, key=found['key'], bpm=found['bpm'], analysis=json.dumps(found))
w.refresh()
s = w.lib.get(sid)
w._pending, w.load_token = (s, False), 1
data = audio.decode(s['path'], w.player.sr)
w._on_loaded(1, data, {}, audio.peaks(data))
w.show()
settle()
assert not w.grab().isNull()
w.open_lead_sheet()
settle()
sheet = w.sheet_win
assert w.sheet and w.sheet['bars'], 'no lead sheet'
for compact in (False, True):
    sheet.compact.setChecked(compact)
    settle()
    assert not sheet.grab().isNull() and sheet.view.rows
    assert set(sheet.view.where) == set(range(len(w.sheet['bars']))), 'bars are missing from the sheet'
pdf = os.path.join(WORK, 'check.pdf')
assert leadsheet_view.write_pdf(pdf, sheet.view) and os.path.getsize(pdf) > 1000
for compact in (False, True):
    sheet.compact.setChecked(compact)
    xml_file = os.path.join(WORK, 'check.musicxml')
    assert leadsheet_view.write_musicxml(xml_file, sheet.view)
    score = xml.dom.minidom.parse(xml_file)
    assert len(score.getElementsByTagName('measure')) == len(sheet.view.cells), 'bars are missing from the MusicXML file'
    assert score.getElementsByTagName('harmony'), 'no chords in the MusicXML file'
print('lead sheet: %d bars in %d rows' % (len(w.sheet['bars']), len(sheet.view.rows)))

# make it again: without, and then with, the user's corrections. Nothing the user did may get lost
shown = []
tapp.QMessageBox.information = lambda parent, title, text: shown.append(text)


def redo(choice, result):
    def answer(d):
        for b in d.findChildren(tapp.QRadioButton) + d.findChildren(tapp.QPushButton):
            if b.text() == choice:
                b.setChecked(True) if isinstance(b, tapp.QRadioButton) else b.click()
                return isinstance(b, tapp.QRadioButton)
        raise AssertionError('no choice called ' + choice)
    tapp.QDialog.exec = answer
    sheet.redo.click()
    settle()
    if result is not None:
        assert w.sheet is None and not sheet.busy.isHidden(), 'the sheet is not being made again'
        w._on_analyzed(sid, *result)
        settle()
    assert w.sheet and w.sheet['bars'], 'no lead sheet after making it again'
    return leadsheet.corrections(w.lib.get(sid))


again = lambda: (json.loads(json.dumps(found)), '')
w._sheet_set_chords([2, 5], 'Am7')
w._sheet_setting('shift', 1)
w._sheet_save_sections(lambda items: [{'t': 0.0, 'name': 'Mine'}])
mine = leadsheet.corrections(w.song)
assert set(mine) == {'chords', 'shift', 'sections'}
assert redo('Keep my corrections', again()) == mine and not shown
assert redo('Start over without my corrections', (None, 'no file')) == mine and 'no file' in shown.pop()
assert redo('Start over without my corrections', again()) == {}
assert not any(b['edited'] for b in w.sheet['bars'])
w._sheet_set_chords([1], 'G')
assert redo('Bring back these corrections', None) == mine
assert set(redo('Bring back these corrections', None)) == {'chords'}, 'the later correction is gone'
assert redo('Bring back these corrections', None) == mine
moved = json.loads(json.dumps(found))  # an analysis that hears the bar lines a beat later
moved['sheet']['bar1'] = moved['sheet']['beats'][moved['sheet']['beats'].index(moved['sheet']['bar1']) + 1]
lines = [b['t'] for b in w.sheet['bars']]
redo('Keep my corrections', (moved, ''))
assert [b['t'] for b in w.sheet['bars']] == lines, "the user's bar lines moved"
assert sum(b['edited'] for b in w.sheet['bars']) == 2 and not shown
print('redo: corrections kept, put aside and brought back')
sheet.show_progress(0.5, 'Listening…', progress.time_text(30))
sheet.show_draft(leadsheet.build(draft[1], [], 'audio', {}, 48.0), heard=draft[1]['heard'], names=leadsheet.note_names(''))
settle()
assert not sheet.grab().isNull() and sheet.draft.known, 'the unfinished lead sheet is empty'
sheet.close()
w.player.close()
print('All right.')
sys.stdout.flush()
os._exit(0)  # don't wait for background threads
