"""A short run through Tempo before a version is published: analyse a made-up song, open the window and
the lead sheet, and write a PDF. No sound card or screen needed. Stops with an error when a step fails."""
import json
import os
import subprocess
import sys
import tempfile
import xml.dom.minidom

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp()
os.environ['TEMPO_DATA_DIR'] = os.path.join(WORK, 'data')
sys.excepthook = lambda *e: (sys.__excepthook__(*e), os._exit(1))  # also errors inside Qt's own calls

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QRadioButton  # noqa: E402

import sandbox  # noqa: E402

from tempo import (app as tapp, audio, chord_names, leadsheet, leadsheet_view, melody, notation, progress,  # noqa: E402
                   repeat_signs, sheet_changes, words)
from tempo.melody_editor import MelodyEditor  # noqa: E402

sandbox.separate(tapp, os.path.join(WORK, 'library'))
# the other checks, at the same time
OTHERS = {name: subprocess.Popen([sys.executable, os.path.join(ROOT, 'tools', name + '.py')])
          for name in ('check_library', 'check_playback', 'check_app')}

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

# somebody sings on top of it: a voice-like tone that slides up to every note from more than a semitone below, with
# some vibrato, four notes to a bar and a rest at the end
TUNE = [60, 64, 67, 64, 65, 69, 69, 67, 67, 71, 74, 71, 72, 67, 64, 60]
stems = os.path.join(WORK, 'stems')
voice, at = np.zeros(len(mono)), np.arange(int(0.42 * SR)) / SR
for k in range(16, 4 * BARS - 8):
    f = 440 * 2 ** ((TUNE[k % 16] - 69) / 12)
    slide = 2 ** (-1.4 * np.clip(1 - at / 0.13, 0, 1) / 12)
    phase = 2 * np.pi * f * np.cumsum(slide) / SR + 0.03 * f / 5.5 * np.sin(2 * np.pi * 5.5 * at)
    tone = sum(np.sin(h * phase) / h ** 1.5 for h in range(1, 9)) * np.minimum(1, np.minimum(at, at[::-1]) / 0.03)
    voice[k * SR // 2:k * SR // 2 + len(at)] += 0.2 * tone
os.makedirs(stems)
audio.write_wav(os.path.join(stems, 'vocals.wav'), np.stack([voice, voice], 1).astype(np.float32), SR)
backing = np.stack([mono, mono], 1) / 2
for name in ('bass', 'other'):
    audio.write_wav(os.path.join(stems, name + '.wav'), backing, SR)

out = os.path.join(WORK, 'check.json')
subprocess.run([sys.executable, os.path.join(ROOT, 'run_tempo.py'), '--analyze', song, out, 'sections'],
               env=dict(os.environ, TEMPO_LEADSHEET='1', TEMPO_PROGRESS=out + '.progress', TEMPO_STEMS=stems,
                        TEMPO_SONG=json.dumps({'key': 'C major', 'lyrics': [[8.0, 'La la la la']]})), timeout=300, check=True)
with open(out) as f:
    found = json.load(f)
assert not found.get('error'), found.get('error')
assert abs(found['bpm'] - 120) < 2, found['bpm']
assert found['sheet']['chords'], 'no chords found'
print('analysis: %.1f bpm, %s, %d chord changes' % (found['bpm'], found['key'], len(found['sheet']['chords'])))

heard = {(round(float(np.interp(t / 12, range(len(found['sheet']['beats'])), found['sheet']['beats'])) * 2), m)
         for t, _, m in found['sheet']['melody']}
sung = {(k, TUNE[k % 16]) for k in range(16, 4 * BARS - 8)}
assert len(sung & heard) > 0.9 * len(sung) and len(heard - sung) < 4, 'the melody is wrong'
print('melody: %d of %d notes' % (len(sung & heard), len(sung)))
for key, notes in (('F# minor', 'C C# D D# E E# F# G G# A A# B'), ('Bb major', 'C Db D Eb E F Gb G Ab A Bb B')):
    assert ' '.join('CDEFGAB'[k] + ('', '#', 'b')[a] for k, a in notation.spelling(key)) == notes
for meter, eighths in ((3, False), (4, False), (6, True), (7, False)):
    for start in (0, 3, 4, 6, 8, 9, 12, 15):
        for ticks in (3, 4, 6, 9, 12, 14, 18, 24, 30):
            events = notation.written([[start, ticks, 60, False]], meter, eighths, notation.spelling(''), 0)
            assert sum(e['ticks'] for e in events) == 12 * meter, (meter, start, ticks)
            assert sum(e['ticks'] for e in events if e['midi']) == min(ticks, 12 * meter - start)

for text, parts in (("There's a little table, it's lonely", "There's a lit- tle ta- ble, it's lone- ly"),
                    ('Playing la-la on Saturday', 'Play- ing la-+ la on Sa- tur- day')):
    assert ' '.join(t + ('', '-', '+')[more] for t, more in words.syllables(text, 'en')) == parts, parts
# two lines on eight notes: one syllable each, a note too many, and a syllable without a note
row = [(k, k + 0.9, 0.9) for k in range(8)]
laid = words.align([(0.1, 'you and Sunday'), (4.0, 'to me')], row[:3] + [(3, 3.9, 0.9)] + [(4, 4.9, 0.9), (5, 5.9, 0.1), (6, 6.9, 0.9)], 9.0)
assert [x['note'] for x in laid] == [0, 1, 2, 3, 4, 6], [x['note'] for x in laid]
laid = words.align([(0.0, 'you and me')], row[:2], 9.0)
assert [x['note'] for x in laid].count(None) == 1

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
# timed lyrics: every syllable under its note, on the page and in the file
w._show_lyrics([(8.05, 'Ma-ny ti-ny words to sing now'), (12.05, 'And an-o-ther line for you now')], True, None)
w.ly_song = sid
w._refresh_sheet()
settle()
laid = [[(b, t) for b, t, *_ in x] for x in sheet.view.sung]
assert laid[4] == [(0, 'Ma-'), (1, 'ny'), (2, 'ti-'), (3, 'ny')] and laid[6][0] == (0, 'And'), laid[4:8]
sheet.compact.setChecked(False)
settle()
assert {'Ma-', 'words', 'sing'} <= {t for row in sheet.view.rows for v in row['verses'] for _, _, (t, *_) in v[3]}
for compact in (False, True):
    sheet.compact.setChecked(compact)
    xml_file = os.path.join(WORK, 'check.musicxml')
    assert leadsheet_view.write_musicxml(xml_file, sheet.view)
    score = xml.dom.minidom.parse(xml_file)
    assert len(score.getElementsByTagName('measure')) == len(sheet.view.cells), 'bars are missing from the MusicXML file'
    assert score.getElementsByTagName('harmony'), 'no chords in the MusicXML file'
    assert [x.firstChild.data for x in score.getElementsByTagName('syllabic')][:4] == ['begin', 'end'] * 2
    assert score.getElementsByTagName('note').length > score.getElementsByTagName('notehead').length, 'no notes in the MusicXML file'
assert any(sheet.view.shapes) and not sheet.melody.isHidden(), 'no notes on the page'
assert not sheet.split.isHidden(), 'no way to the instruments'
sheet.melody.setChecked(False)
settle()
assert not any(sheet.view.shapes) and not sheet.grab().isNull()
sheet.melody.setChecked(True)
print('lead sheet: %d bars in %d rows' % (len(w.sheet['bars']), len(sheet.view.rows)))

# make it again: without, and then with, the user's corrections. Nothing the user did may get lost
shown = []
tapp.QMessageBox.information = lambda parent, title, text: shown.append(text)


def redo(choice, result):
    def answer(d):
        for b in d.findChildren(QRadioButton) + d.findChildren(tapp.QPushButton):
            if b.text() == choice:
                b.setChecked(True) if isinstance(b, QRadioButton) else b.click()
                return isinstance(b, QRadioButton)
        raise AssertionError('no choice called ' + choice)
    tapp.QDialog.exec = answer
    sheet.redo.click()
    settle()
    if result is not None:
        assert w.sheet is None and not sheet.busy.isHidden(), 'the sheet is not being made again'
        w._on_analyzed(sid, *result)
        settle()
    assert w.sheet and w.sheet['bars'], 'no lead sheet after making it again'
    return sheet_changes.corrections(w.lib.get(sid))


again = lambda: (json.loads(json.dumps(found)), '')
w._sheet_set_chords([2, 5], 'Am7')
w._sheet_setting('shift', 1)
w._sheet_save_sections(lambda items: [{'t': 0.0, 'name': 'Mine'}])
plain = [b['notes'] for b in w.sheet['bars']]


def correct(d):
    d.view.choose(1)
    d.view.move(1)
    d.view.set_length(6)
    assert not d.grab().isNull()
    return True


MelodyEditor.exec = correct
w._sheet_edit_melody(6)
notes = [b['notes'] for b in w.sheet['bars']]
assert [i for i, (a, b) in enumerate(zip(plain, notes)) if a != b] == [6] and w.sheet['bars'][6]['sung_edited']
assert notes[6][1][2] == plain[6][1][2] + 1 and notes[6][1][1] == 6
assert 'the melody in 1 bar' in sheet_changes.describe(sheet_changes.corrections(w.song))
mine = sheet_changes.corrections(w.song)
assert set(mine) == {'chords', 'melody', 'shift', 'sections'}
assert redo('Keep my corrections', again()) == mine and not shown
assert redo('Start over without my corrections', (None, 'no file')) == mine and 'no file' in shown.pop()
assert redo('Start over without my corrections', again()) == {}
assert not any(b['edited'] for b in w.sheet['bars'])
w._sheet_set_chords([1], 'G')
assert redo('Bring back these corrections', None) == mine
assert set(redo('Bring back these corrections', None)) == {'chords'}, 'the later correction is gone'
assert redo('Bring back these corrections', None) == mine
assert len(found['sheet']['sure']) == len(found['sheet']['beats'])
assert min(found['sheet']['sure'][8:88]) >= 50, 'not sure of the plainest chords'
doubt = json.loads(json.dumps(found))  # an analysis that is not sure of bars 6 and 7
both = leadsheet.build(doubt['sheet'], [], '', {}, 48.0)['bars'][5:7]
for b in both:
    doubt['sheet']['sure'][b['at']:b['at'] + b['beats']] = [20] * b['beats']
for mine_too, marked in (({}, [5, 6]), ({'chords': [[b['t'], 'G']]}, [5])):  # a corrected bar has no mark
    tried = leadsheet.build(doubt['sheet'], [], '', mine_too, 48.0)
    assert [i for i, x in enumerate(tried['bars']) if x['unsure']] == marked
assert [i for run in repeat_signs.plain(tried)[0]['runs'] for i, c in enumerate(run) if repeat_signs.unsure(tried, c)] == [5]
moved = json.loads(json.dumps(found))  # an analysis that hears the bar lines a beat later
moved['sheet']['bar1'] = moved['sheet']['beats'][moved['sheet']['beats'].index(moved['sheet']['bar1']) + 1]
lines = [b['t'] for b in w.sheet['bars']]
redo('Keep my corrections', (moved, ''))
assert [b['t'] for b in w.sheet['bars']] == lines, "the user's bar lines moved"
assert sum(b['edited'] for b in w.sheet['bars']) == 2 and not shown
print('redo: corrections kept, put aside and brought back')
sheet.show_progress(0.5, 'Listening…', progress.time_text(30))
sheet.show_draft(leadsheet.build(draft[1], [], 'audio', {}, 48.0), heard=draft[1]['heard'], names=chord_names.note_names(''))
settle()
assert not sheet.grab().isNull() and sheet.draft.known, 'the unfinished lead sheet is empty'
sheet.close()
w.player.close()
for name, other in OTHERS.items():
    assert other.wait(timeout=300) == 0, name + '.py found a problem'
print('All right.')
sys.stdout.flush()
os._exit(0)  # don't wait for background threads
