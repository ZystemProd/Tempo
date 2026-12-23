"""The lead sheet as a MusicXML file, for MuseScore, Sibelius, Dorico and Finale.

document() writes the bars of repeat_signs.plain() or repeat_signs.compact(): chords, section names, words, repeats,
endings and jumps, with the notes of the melody. Bars without a melody have a slash on every beat.
"""
import re

from . import __version__, chord_names, notation, repeat_signs, singing
from . import words as words_mod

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
            word, sign, value = m.group(1), chord_names._acc(m.group(2)), int(m.group(3))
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
    alter = chord_names._acc(sign)
    return '<%s><%s-step>%s</%s-step>%s</%s>' % (
        tag, tag, 'B' if letter == 'H' else letter, tag, '<%s-alter>%d</%s-alter>' % (tag, alter, tag) if alter else '', tag)


def _harmony(name, offset):
    """A chord as chord_names.display() writes it, `offset` after the start of the bar."""
    m = chord_names._CHORD.match(name)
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
            sung.setdefault(k, {})[id(cell)] = singing.said(words[i])
    lines = []
    for k in sorted(sung):
        if any(sung[k].values()):
            same = next((x for x in lines if all(sung[k][c] == sung[q][c] for q in x for c in sung[k] if c in sung[q])), None)
            if same:
                same.append(k)
            else:
                lines.append([k])
    after = next((c for c in cells if c['jump']), None)
    name = lambda k: repeat_signs.time_name(after, k) if k >= repeat_signs.JUMP else '%d.' % (k + 1)
    times = sorted({k for cell in cells for k in cell['passes']})
    first = [k for k in times if k < repeat_signs.JUMP]
    # when the repeats are played again after the jump, '1.' is clear enough for both times
    same = dict(zip([k for k in times if k >= repeat_signs.JUMP], first)) if len(times) == 2 * len(first) else {}
    return [(' '.join(name(k) for k in x if same.get(k) not in x) if len(lines) > 1 else '', x)
            for x in lines]


def _numbers(cell):
    return ','.join(str(k + 1) for k in cell['ending'])


def _slashes(beats, beat, fifths, lyrics):
    """A bar without a melody: a slash on every beat. lyrics: for every beat the <lyric> elements."""
    pitch = '<pitch><step>B</step>%s<octave>4</octave></pitch>' % ('<alter>-1</alter>' if fifths < 0 else '')
    return ['<note>%s<duration>%d</duration><voice>1</voice><type>%s</type><stem>none</stem><notehead>slash</notehead>%s</note>'
            % (pitch, beat, 'eighth' if beat < QUARTER else 'quarter', ''.join(lyrics[b])) for b in range(beats)]


def _melody(sheet, cells, key, semis):
    """The notes of every written bar, from notation.written(), or None where nobody sings."""
    up, spell, fifths = singing.written_up(sheet, semis) + semis, notation.spelling(key), chord_names.key_signature(key)
    at = [singing.sung_bar(sheet, cell) for cell in cells]
    out = []
    for n, i in enumerate(at):
        bar = sheet['bars'][i]
        beats = sheet['meter'] if n + 1 == len(at) else int(bar['beats'])
        out.append(notation.written(bar['notes'], beats, sheet['meter'] == 6, spell, fifths, up, bar['tied'])
                   if bar['notes'] else None)
    # a note only goes on in the next written bar when that is also the next one in the song
    for n, events in enumerate(out):
        after = out[n + 1] if n + 1 < len(out) and at[n + 1] == at[n] + 1 else None
        joined = bool(events and after and events[-1]['tie'] and after[0]['tied'] and events[-1]['midi'] == after[0]['midi'])
        if events:
            events[-1]['tie'] = joined
        if n + 1 < len(out) and out[n + 1]:
            out[n + 1][0]['tied'] = joined
        if n == 0 and events:
            events[0]['tied'] = False
    return out


def _beams(events):
    """The <beam> elements of every note."""
    out = [''] * len(events)
    count = [notation.BEAMS.get(e['value'], 0) if e['group'] is not None else 0 for e in events]
    for level in range(1, max(count, default=0) + 1):
        joins = lambda a, b: (0 <= a and b < len(events) and events[a]['group'] == events[b]['group']
                              and min(count[a], count[b]) >= level)
        for i in range(len(events)):
            if count[i] >= level:
                before, after = joins(i - 1, i), joins(i, i + 1)
                first = i == 0 or events[i - 1]['group'] != events[i]['group']
                word = ('continue' if before and after else 'end' if before else 'begin' if after else
                        'forward hook' if first else 'backward hook')
                out[i] += '<beam number="%d">%s</beam>' % (level, word)
    return out


def _tuplets(events):
    """Where the brackets of triplets start and end: ({first notes}, {last notes})."""
    starts, stops, size = set(), set(), 0
    for i, e in enumerate(events):
        if e['three']:
            if not size:
                starts.add(i)
            size += e['ticks']
            after = events[i + 1] if i + 1 < len(events) else None
            if not after or not after['three'] or after['at'] // notation.BEAT != e['at'] // notation.BEAT:
                stops.add(i)
                size = 0
    return starts, stops


def _notes(events, beat, lyrics):
    """The notes and rests of a bar with a melody. lyrics: for every event the <lyric> elements."""
    beams, (starts, stops) = _beams(events), _tuplets(events)
    out = []
    for i, e in enumerate(events):
        rest = e['midi'] is None
        m = '<rest/>' if rest else '<pitch><step>%s</step>%s<octave>%d</octave></pitch>' % (
            notation.LETTERS[e['letter']], '<alter>%d</alter>' % e['alter'] if e['alter'] else '', e['octave'])
        m += '<duration>%d</duration>' % (e['ticks'] * beat // notation.BEAT)
        ties = ('stop',) * bool(e['tied']) + ('start',) * bool(e['tie'])
        m += ''.join('<tie type="%s"/>' % t for t in ties)
        m += '<voice>1</voice><type>%s</type>%s' % (e['value'], '<dot/>' * e['dots'])
        if e['sign'] is not None:
            m += '<accidental>%s</accidental>' % {1: 'sharp', -1: 'flat', 0: 'natural'}[e['sign']]
        if e['three']:
            m += '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
        m += beams[i]
        more = ''.join('<tied type="%s"/>' % t for t in ties)
        more += '<tuplet type="start"/>' if i in starts else ''
        more += '<tuplet type="stop"/>' if i in stops else ''
        out.append('<note>%s%s%s</note>' % (m, '<notations>%s</notations>' % more if more else '', ''.join(lyrics[i])))
    return out


def _under(words, places):
    """Which note each word of a bar goes under. words: from singing.sung_words(); places: the beats of the notes.
    The words of another time may be sung a little earlier or later than the notes that are written: they go to the
    notes near them, in order and each to its own while there are enough notes."""
    best = [(0.0, [])]  # best[j]: the words so far, with the last one under note j - 1
    for at, *_ in words:
        row = []
        for j, place in enumerate(places):
            options = [(cost + (1.5 if j + 1 == k else 0.0), under) for k, (cost, under) in enumerate(best)
                       if under is not None and k <= j + 1]
            cost, under = min(options, key=lambda x: x[0], default=(0.0, None))
            row.append((cost + abs(place - at), under + [j]) if under is not None else (0.0, None))
        best = [(0.0, None)] + row
    return min((x for x in best if x[1] is not None), key=lambda x: x[0])[1]


def document(sheet, blocks, names, semis, info, words=None, rows=(), melody=False):
    """The text of a MusicXML file.
    sheet: from leadsheet.build(); blocks: from repeat_signs.plain() or compact(); info: title, artist, key and bpm as
    the window shows them; words: from singing.sung_words() or timed_words(); rows: numbers of the written bars that start a row;
    melody: write the notes, where there are any."""
    meter = sheet['meter']
    eighths = meter == 6  # 6/8, as on the page
    beat = QUARTER // 2 if eighths else QUARTER
    fifths = chord_names.key_signature(info.get('key'))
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
    sung_bars = _melody(sheet, [cell for cell, *_ in cells], info.get('key'), semis) if melody else [None] * len(cells)
    slashes = False
    ended = {cell['group'] for cell, *_ in cells if cell['ending'] is not None}
    again = any('with repeats' in mark for cell, *_ in cells for mark in cell['marks'])
    upbeat = len(cells) > 1 and sheet['bars'][cells[0][0]['show']]['beats'] < meter
    time, verses, part = None, [], None
    inside = {}  # line of words: whether it is in the middle of a word
    for n, (cell, name, ends, run) in enumerate(cells):
        bar = sheet['bars'][cell['show']]
        last, first = n + 1 == len(cells), n == 0
        beats = meter if last else int(bar['beats'])  # the recording may stop in the middle of the last bar
        if part != (id(run), cell['ending']):
            part = id(run), cell['ending']
            verses, labelled = _verses([c for c in run if c['ending'] == cell['ending']], words), set()
            inside = {}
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
        events = sung_bars[n]
        quiet = (not events and all(c in ('N', 'N.C.') for _, c in bar['chords'])
                 and not any(words[i] for i in cell['bars']))  # nothing to write but a rest
        style = ''
        if slashes == bool(events or quiet):  # MuseScore makes no sound in these bars
            slashes = not slashes
            style = '<measure-style><slash type="%s" use-stems="no"/></measure-style>' % ('start' if slashes else 'stop')
        # clef, key and time
        shown = meter if first and upbeat else beats  # an upbeat is a short bar, not another time signature
        change = '<time><beats>%d</beats><beat-type>%d</beat-type></time>' % (shown, 8 if eighths else 4) if shown != time else ''
        time = shown
        if first:
            m.append('<attributes><divisions>%d</divisions><key><fifths>%d</fifths><mode>%s</mode></key>%s'
                     '<clef><sign>G</sign><line>2</line></clef>'
                     '%s</attributes>' % (QUARTER, fifths, 'minor' if minor else 'major', change, style))
        elif change or style:
            m.append('<attributes>%s%s</attributes>' % (change, style))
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
        note = '  '.join(repeat_signs.note_texts(sheet, cell, names, semis))
        if note:
            m.append(_direction(_words(note, 'font-style="italic" font-size="8"'), 'below'))
        for at, (_, label) in zip(_chord_times(bar['chords'], beats), bar['chords']):
            m.append(_harmony(chord_names.display(label, names, semis), round(at * beat)))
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
        starts = [i for i, e in enumerate(events or ()) if e['midi'] is not None and not e['tied']]
        starts = starts or [i for i, e in enumerate(events or ()) if e['midi'] is not None]
        lyrics = [[] for _ in (events or range(beats))]
        for v, (label, times) in enumerate(verses):
            k = next((k for k in times if k in cell['passes']), None)
            if k is None:
                continue
            sung = [x for x in words[cell['bars'][cell['passes'].index(k)]] if x[1]]
            if starts:
                under = [starts[j] for j in _under(sung, [events[i]['at'] / notation.BEAT for i in starts])]
            else:
                under = [min(int(x[0]), beats - 1) for x in sung]
            said = {}
            for i, x in zip(under, sung):
                said.setdefault(i, []).append(x)
            for i in sorted(said):
                text, goes_on, end = singing.said(said[i]), inside.get(v), said[i][-1]
                inside[v] = end[2] == words_mod.HYPHEN or (end[2] and text.endswith('-'))
                if inside[v]:
                    text = text.rstrip('-')  # the program draws it
                if label and v not in labelled:
                    labelled.add(v)
                    text = label + '\u00a0' + text
                lyrics[i].append('<lyric number="%d"><syllabic>%s</syllabic><text>%s</text>%s</lyric>' % (
                    v + 1, ('middle' if inside[v] else 'end') if goes_on else 'begin' if inside[v] else 'single',
                    _text(text), '<extend/>' if end[3] and starts else ''))
        if quiet:
            m += ['<note><rest measure="yes"/><duration>%d</duration><voice>1</voice></note>' % (beats * beat)] + jumps
        else:
            notes = _notes(events, beat, lyrics) if events else _slashes(beats, beat, fifths, lyrics)
            half = next((i for i, e in enumerate(events) if 2 * e['at'] >= beats * notation.BEAT), len(events)) if events else (beats + 1) // 2
            m += notes[:half] + jumps + notes[half:]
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
