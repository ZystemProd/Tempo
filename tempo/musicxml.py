"""The lead sheet as a MusicXML file, for MuseScore, Sibelius, Dorico and Finale.

document() writes the bars of leadsheet.plain() or leadsheet.compact(): chords, section names, words, repeats,
endings and jumps. Every beat is a slash, because the melody is not known. A bar that gets a melody one day only
needs other notes from _notes().
"""
import re

from . import __version__, leadsheet

QUARTER = 24  # length of a quarter note in the file
_BAD = re.compile('[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')  # not allowed in XML

# how a chord name starts -> its kind in MusicXML; what follows are added or changed notes
_KINDS = {
    '': 'major', 'maj': 'major', 'M': 'major', 'm': 'minor', 'min': 'minor', 'mi': 'minor', '-': 'minor',
    '7': 'dominant', 'maj7': 'major-seventh', 'M7': 'major-seventh', 'ma7': 'major-seventh', 'Δ': 'major-seventh', 'Δ7': 'major-seventh',
    'm7': 'minor-seventh', 'min7': 'minor-seventh', 'mi7': 'minor-seventh', '-7': 'minor-seventh',
    'mmaj7': 'major-minor', 'mM7': 'major-minor', 'm(maj7)': 'major-minor', 'minmaj7': 'major-minor',
    'dim': 'diminished', 'o': 'diminished', '°': 'diminished', 'dim7': 'diminished-seventh', 'o7': 'diminished-seventh', '°7': 'diminished-seventh',
    'm7b5': 'half-diminished', 'min7b5': 'half-diminished', '-7b5': 'half-diminished', 'ø': 'half-diminished', 'ø7': 'half-diminished',
    'aug': 'augmented', '+': 'augmented', 'aug7': 'augmented-seventh', '+7': 'augmented-seventh', '7#5': 'augmented-seventh',
    'sus': 'suspended-fourth', 'sus4': 'suspended-fourth', 'sus2': 'suspended-second', '5': 'power',
    '6': 'major-sixth', 'm6': 'minor-sixth', 'min6': 'minor-sixth', '-6': 'minor-sixth',
    '9': 'dominant-ninth', 'maj9': 'major-ninth', 'M9': 'major-ninth', 'm9': 'minor-ninth', 'min9': 'minor-ninth', '-9': 'minor-ninth',
    '11': 'dominant-11th', 'maj11': 'major-11th', 'm11': 'minor-11th', 'min11': 'minor-11th',
    '13': 'dominant-13th', 'maj13': 'major-13th', 'm13': 'minor-13th', 'min13': 'minor-13th'}
_SUS7 = re.compile(r'^(7|9|13)sus4?$')
_DEGREE = re.compile(r'\(?(add|no|omit)?([#b♯♭]?)(\d+)\)?,?')


def _text(value):
    value = _BAD.sub('', str(value))
    return value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')


def _kind(quality):
    """'m7b5' -> ('half-diminished', []), 'maj7#11' -> ('major-seventh', [(11, 1, 'add')]).
    The kind is 'other' for a chord MusicXML has no name for."""
    quality = quality.replace('Maj', 'maj')
    m = _SUS7.match(quality)
    if m:
        return 'suspended-fourth', [(n, 0, 'add') for n in (7, 9, 13) if n <= int(m.group(1))]
    for n in range(len(quality), -1, -1):
        if quality[:n] not in _KINDS:
            continue
        kind, rest, degrees = _KINDS[quality[:n]], quality[n:], []
        while rest:
            m = _DEGREE.match(rest)
            if not m:
                break
            word, sign, value = m.group(1), leadsheet._acc(m.group(2)), int(m.group(3))
            if word in ('no', 'omit'):
                degrees.append((value, 0, 'subtract'))
            elif value == 5 and sign:
                degrees.append((5, sign, 'alter'))
            else:
                degrees.append((value, sign, 'add'))
            rest = rest[m.end():]
        if not rest and all(1 <= d[0] <= 13 for d in degrees):
            return kind, degrees
    return 'other', []


def _pitch(tag, letter, sign):
    alter = leadsheet._acc(sign)
    return '<%s><%s-step>%s</%s-step>%s</%s>' % (
        tag, tag, 'B' if letter == 'H' else letter, tag, '<%s-alter>%d</%s-alter>' % (tag, alter, tag) if alter else '', tag)


def _harmony(name, offset):
    """A chord as leadsheet.display() writes it, `offset` after the start of the bar."""
    m = leadsheet._CHORD.match(name)
    if m:
        kind, degrees = _kind(m.group(3))
        body = _pitch('root', m.group(1).upper(), m.group(2))
        body += '<kind text="%s">%s</kind>' % (_text(m.group(3)), kind)
        if m.group(4):
            body += _pitch('bass', m.group(4).upper(), m.group(5))
        for value, alter, how in degrees:  # already in the text of the kind
            body += ('<degree print-object="no"><degree-value>%d</degree-value><degree-alter>%d</degree-alter>'
                     '<degree-type>%s</degree-type></degree>' % (value, alter, how))
    else:  # N.C.
        body = '<root><root-step text="">C</root-step></root><kind text="%s">none</kind>' % _text(name)
    return '<harmony>%s%s</harmony>' % (body, '<offset>%d</offset>' % offset if offset else '')


def _direction(content, placement='above'):
    return '<direction placement="%s"><direction-type>%s</direction-type></direction>' % (placement, content)


def _words(text, look='font-weight="bold"'):
    return '<words %s>%s</words>' % (look, _text(text))


def _chord_times(chords, beats):
    """When the chords of a bar start, in beats: on a beat or halfway, unless that puts two in one place."""
    at = [min(float(t), beats - 0.5) for t, _ in chords]
    near = [round(2 * t) / 2 for t in at]
    return near if len(set(near)) == len(near) else at


def _verses(cells, words):
    """Which line the words of each time a repeat is played go on. cells: the part before the endings, or one ending.
    -> [(label, [times])]: times that are sung with the same words share a line, which only gets a label when
    there are more."""
    sung = {}
    for cell in cells:
        for i, k in zip(cell['bars'], cell['passes']):
            sung.setdefault(k, {})[id(cell)] = [w for _, w in words[i]]
    lines = []
    for k in sorted(sung):
        if any(sung[k].values()):
            same = next((x for x in lines if all(sung[k][c] == sung[q][c] for q in x for c in sung[k] if c in sung[q])), None)
            if same:
                same.append(k)
            else:
                lines.append([k])
    after = next((c for c in cells if c['jump']), None)
    name = lambda k: leadsheet.time_name(after, k) if k >= leadsheet.JUMP else '%d.' % (k + 1)
    times = sorted({k for cell in cells for k in cell['passes']})
    first = [k for k in times if k < leadsheet.JUMP]
    # when the repeats are played again after the jump, '1.' is clear enough for both times
    same = dict(zip([k for k in times if k >= leadsheet.JUMP], first)) if len(times) == 2 * len(first) else {}
    return [(' '.join(name(k) for k in x if same.get(k) not in x) if len(lines) > 1 else '', x)
            for x in lines]


def _numbers(cell):
    return ','.join(str(k + 1) for k in cell['ending'])


def _notes(beats, beat, fifths, lyrics):
    """The notes of a bar: a slash on every beat. lyrics: for every beat the <lyric> elements."""
    pitch = '<pitch><step>B</step>%s<octave>4</octave></pitch>' % ('<alter>-1</alter>' if fifths < 0 else '')
    return ['<note>%s<duration>%d</duration><voice>1</voice><type>%s</type><stem>none</stem><notehead>slash</notehead>%s</note>'
            % (pitch, beat, 'eighth' if beat < QUARTER else 'quarter', ''.join(lyrics[b])) for b in range(beats)]


def document(sheet, blocks, names, semis, info, words=None, rows=()):
    """The text of a MusicXML file.
    sheet: from leadsheet.build(); blocks: from leadsheet.plain() or compact(); info: title, artist, key and bpm as
    the window shows them; words: from leadsheet.timed_words(); rows: numbers of the written bars that start a row."""
    meter = sheet['meter']
    eighths = meter == 6  # 6/8, as on the page
    beat = QUARTER // 2 if eighths else QUARTER
    fifths = leadsheet.key_signature(info.get('key'))
    minor = ' min' in (info.get('key') or '').lower()
    words = words or [[] for _ in sheet['bars']]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">',
           '<score-partwise version="4.0">',
           '<work><work-title>%s</work-title></work>' % _text(info.get('title') or 'Lead sheet'),
           '<identification>%s<encoding><software>Tempo %s</software>'
           '<supports element="print" attribute="new-system" type="yes" value="yes"/></encoding></identification>'
           % ('<creator type="artist">%s</creator>' % _text(info['artist']) if info.get('artist') else '', __version__),
           '<defaults><scaling><millimeters>7</millimeters><tenths>40</tenths></scaling>'  # A4
           '<page-layout><page-height>1697</page-height><page-width>1200</page-width><page-margins type="both">'
           '<left-margin>86</left-margin><right-margin>86</right-margin><top-margin>86</top-margin><bottom-margin>86</bottom-margin>'
           '</page-margins></page-layout></defaults>',
           '<credit page="1"><credit-type>title</credit-type><credit-words default-x="600" default-y="1611" justify="center" '
           'valign="top" font-size="22">%s</credit-words></credit>' % _text(info.get('title') or 'Lead sheet')]
    if info.get('artist'):
        out.append('<credit page="1"><credit-words default-x="1114" default-y="1520" justify="right" valign="bottom" '
                   'font-size="10">%s</credit-words></credit>' % _text(info['artist']))
    out += ['<part-list><score-part id="P1"><part-name print-object="no">Lead sheet</part-name></score-part></part-list>',
            '<part id="P1">']
    cells = [(cell, c == 0 and r == 0 and block['name'], cell is block['runs'][-1][-1], run)
             for block in blocks for r, run in enumerate(block['runs']) for c, cell in enumerate(run)]
    ended = {cell['group'] for cell, *_ in cells if cell['ending'] is not None}
    again = any('with repeats' in mark for cell, *_ in cells for mark in cell['marks'])
    upbeat = len(cells) > 1 and sheet['bars'][cells[0][0]['show']]['beats'] < meter
    time, verses, part = None, [], None
    for n, (cell, name, ends, run) in enumerate(cells):
        bar = sheet['bars'][cell['show']]
        last, first = n + 1 == len(cells), n == 0
        beats = meter if last else int(bar['beats'])  # the recording may stop in the middle of the last bar
        if part != (id(run), cell['ending']):
            part = id(run), cell['ending']
            verses, labelled = _verses([c for c in run if c['ending'] == cell['ending']], words), set()
        m = []
        if n in rows and not first:
            m.append('<print new-system="yes"/>')
        # the line before the bar
        if cell['open'] or cell['first']:
            m.append('<barline location="left">%s%s%s</barline>' % (
                '<bar-style>heavy-light</bar-style>' if cell['open'] else '',
                '<ending number="%s" type="start">%s</ending>' % (_numbers(cell), ' '.join('%d.' % (k + 1) for k in cell['ending']))
                if cell['first'] else '',
                '<repeat direction="forward"/>' if cell['open'] else ''))
        # clef, key and time
        shown = meter if first and upbeat else beats  # an upbeat is a short bar, not another time signature
        change = '<time><beats>%d</beats><beat-type>%d</beat-type></time>' % (shown, 8 if eighths else 4) if shown != time else ''
        time = shown
        if first:
            m.append('<attributes><divisions>%d</divisions><key><fifths>%d</fifths><mode>%s</mode></key>%s'
                     '<clef><sign>G</sign><line>2</line></clef>'
                     '<measure-style><slash type="start" use-stems="no"/></measure-style></attributes>'
                     % (QUARTER, fifths, 'minor' if minor else 'major', change))
        elif change:
            m.append('<attributes>%s</attributes>' % change)
        # what is written above the start of the bar
        if name:
            m.append(_direction('<rehearsal enclosure="rectangle" font-weight="bold">%s</rehearsal>' % _text(name)))
        if first and info.get('bpm'):
            bpm = float(info['bpm'])
            m.append('<direction placement="above"><direction-type><metronome><beat-unit>%s</beat-unit><per-minute>%g</per-minute>'
                     '</metronome></direction-type><sound tempo="%g"/></direction>'
                     % ('eighth' if eighths else 'quarter', bpm, bpm / 2 if eighths else bpm))
        for sign in ('segno', 'coda'):
            if sign in cell['marks']:
                # MuseScore reads the jumps from the words, but only when no <sound> stands in the same direction
                m += [_direction('<%s/>' % sign), '<sound %s="%s"/>' % (sign, sign)]
        if cell['times'] > 2 and cell['open' if cell['group'] in ended else 'close']:
            m.append(_direction(_words('×%d' % cell['times'])))
        note = '  '.join(leadsheet.note_texts(sheet, cell, names, semis))
        if note:
            m.append(_direction(_words(note, 'font-style="italic" font-size="8"'), 'below'))
        for at, (_, label) in zip(_chord_times(bar['chords'], beats), bar['chords']):
            m.append(_harmony(leadsheet.display(label, names, semis), round(at * beat)))
        # what is written above the end of the bar: from the middle, because text after the last note runs off the page
        jumps = []
        for mark in cell['marks']:
            if mark in ('segno', 'coda'):
                continue
            jump, _, more = mark.partition(', ')
            if more:  # the first one ends up nearest to the staff
                jumps.append(_direction(_words(more)))
            jumps.append(_direction(_words({'to coda': 'To Coda', 'fine': 'Fine'}.get(jump, jump))))
            jumps.append('<sound %s/>' % ('tocoda="coda"' if mark == 'to coda' else 'fine="yes"' if mark == 'fine' else
                                          'dacapo="yes"' if mark.startswith('D.C.') else 'dalsegno="segno"'))
        # the notes and the words
        lyrics, sung = [[] for _ in range(beats)], False
        for v, (label, times) in enumerate(verses):
            k = next((k for k in times if k in cell['passes']), None)
            if k is None:
                continue
            said = {}
            for at, word in words[cell['bars'][cell['passes'].index(k)]]:
                said.setdefault(min(int(at), beats - 1), []).append(word)
            for b in sorted(said):
                text = ' '.join(said[b])
                if label and v not in labelled:
                    labelled.add(v)
                    text = label + '\u00a0' + text
                lyrics[b].append('<lyric number="%d"><syllabic>single</syllabic><text>%s</text></lyric>' % (v + 1, _text(text)))
                sung = True
        if not sung and all(c in ('N', 'N.C.') for _, c in bar['chords']):
            m += ['<note><rest measure="yes"/><duration>%d</duration><voice>1</voice></note>' % (beats * beat)] + jumps
        else:
            notes = _notes(beats, beat, fifths, lyrics)
            m += notes[:(beats + 1) // 2] + jumps + notes[(beats + 1) // 2:]
        # the line after the bar
        style = 'light-heavy' if cell['close'] or last else 'light-light' if ends and not cells[n + 1][0]['open'] else ''
        ending = ''
        if cell['last']:
            ending = '<ending number="%s" type="%s"/>' % (_numbers(cell), 'stop' if cell['close'] else 'discontinue')
        # an ending says how often the music goes back from there, not how often the whole repeat is played
        back = sum(k + 1 < cell['times'] for k in cell['ending']) if cell['ending'] else cell['times'] - 1
        if style or ending:
            m.append('<barline location="right">%s%s%s</barline>' % (
                '<bar-style>%s</bar-style>' % style if style else '', ending,
                '<repeat direction="backward" times="%d"%s/>' % (1 + back, ' after-jump="yes"' if again else '')
                if cell['close'] else ''))
        number = n if upbeat else n + 1
        out += ['<measure number="%d"%s>' % (number, ' implicit="yes"' if first and upbeat else '')] + m + ['</measure>']
    return '\n'.join(out + ['</part>', '</score-partwise>', ''])
