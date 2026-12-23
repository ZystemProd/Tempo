"""How a melody is written: note values, rests, ties, beams, and sharps and flats. No Qt and no numpy, so that the page
(staff.py) and the MusicXML file can share it.

The notes of a bar (from leadsheet.build) are [tick, ticks, midi, on]: tick counts from the start of the bar, 12 ticks
to a beat, and `on` says that the note goes on in the next bar.
"""
import re

BEAT = 12
LETTERS = 'CDEFGAB'
NATURAL = (0, 2, 4, 5, 7, 9, 11)  # the notes without sharps and flats
_KEY = re.compile(r'^\s*([A-G])([#b♯♭]?)\s*(.*)$')
_ORDER = 'FCGDAEB'  # sharps are added in this order, flats the other way round

# ticks: (note value, dots, one of three in the time of two); a beat is a quarter note
_VALUES = {48: ('whole', 0, False), 36: ('half', 1, False), 24: ('half', 0, False), 18: ('quarter', 1, False),
           12: ('quarter', 0, False), 9: ('eighth', 1, False), 6: ('eighth', 0, False), 3: ('16th', 0, False),
           8: ('quarter', 0, True), 4: ('eighth', 0, True), 2: ('16th', 0, True), 1: ('32nd', 0, True)}
_HALF = {'whole': 'half', 'half': 'quarter', 'quarter': 'eighth', 'eighth': '16th', '16th': '32nd', '32nd': '64th'}
BEAMS = {'eighth': 1, '16th': 2, '32nd': 3, '64th': 4}


# ---------------------------------------------------------------- names of notes
def spelling(key):
    """How the 12 notes are written in this key: [(letter 0..6 from C, -1 flat / 0 / 1 sharp), ...]."""
    m = _KEY.match(key or '')
    letter, sign = (LETTERS.index(m.group(1)), {'#': 1, '♯': 1, 'b': -1, '♭': -1}.get(m.group(2), 0)) if m else (0, 0)
    minor = bool(m) and (m.group(3).lower().startswith(('min', 'moll')) or m.group(3).strip() == 'm')
    tonic = NATURAL[letter] + sign
    out = [None] * 12
    # the scale, and in minor the raised 6th and 7th; then the notes between
    steps = [(0, 0), (1, 2), (2, 3), (3, 5), (4, 7), (5, 8), (6, 10), (5, 9), (6, 11)] if minor else list(zip(range(7), NATURAL))
    steps += ([(1, 1), (3, 6), (2, 4)] if minor else [(6, 10), (3, 6), (2, 3), (5, 8), (0, 1)])
    for i, (step, up) in enumerate(steps):
        if i > (8 if minor else 6) and (tonic + up) % 12 in NATURAL:
            continue  # C and not B#
        k = (letter + step) % 7
        alter = (tonic + up - NATURAL[k] + 6) % 12 - 6
        if out[(tonic + up) % 12] is None and abs(alter) < 2:
            out[(tonic + up) % 12] = k, alter
    for pc in range(12):
        if out[pc] is None:
            out[pc] = next((k, a) for a in (0, 1, -1) for k in range(7) if (NATURAL[k] + a) % 12 == pc)
    return out


def signature(fifths):
    """The sharps or flats at the start of a staff, for every letter from C. fifths: as chord_names.key_signature()."""
    out = [0] * 7
    for i in range(abs(fifths)):
        out[LETTERS.index(_ORDER[i] if fifths > 0 else _ORDER[-1 - i])] = 1 if fifths > 0 else -1
    return out


def name(midi, spell):
    """-> (letter 0..6, alter, octave)"""
    letter, alter = spell[midi % 12]
    return letter, alter, (midi - alter) // 12 - 1


def octaves(notes, semis=0):
    """How many semitones higher the melody is written than it sounds, on top of `semis`, so that it is easy to read
    from a treble clef: low voices are written an octave up, as is usual. notes: [(ticks, midi), ...]"""
    if not notes:
        return 0
    # ledger lines are hard to read; an octave has to help clearly before the melody is moved
    total = sum(n for n, _ in notes)

    def cost(up):
        far = sum(n * (max(0, 60 - m - semis - up) + max(0, m + semis + up - 81)) for n, m in notes) / total
        return far + 0.04 * abs(up)
    return min((0, 12, 24, -12), key=cost)


# ---------------------------------------------------------------- note values
def _pieces(at, ticks, meter, rest):
    """Cut a length that starts `at` ticks into the bar into lengths that can be written with one note each, so that
    the beats stay easy to see. A beat is a quarter note."""
    middle = 24 if meter == 4 else 0
    out = []
    while ticks > 0:
        a, left = at % BEAT, BEAT - at % BEAT
        whole = min(ticks, left)  # what falls in this beat
        if a % 3 or whole % 3:  # a triplet
            size = next(x for x in (8, 4, 2, 1) if x <= whole)
        elif a:
            if a == 6 and not rest and ticks >= 12:
                sizes = (18, 12)
            else:  # rests end on the half of the beat, or on the next one
                sizes = (3,) if rest and a == 3 else (6, 3) if rest else (9, 6, 3)
            size = next((x for x in sizes if x <= ticks and (x <= left or a == 6)
                         and not at < middle < at + x), 6 if a == 6 else 3)
        elif ticks < BEAT:
            size = next(x for x in ((6, 3) if rest else (9, 6, 3)) if x <= ticks)
        else:
            def fits(x):
                if x > ticks or (rest and x in (36, 18, 9)):
                    return False
                if (at + x) % BEAT % 3:
                    return False
                if not at < middle < at + x:
                    return x != 24 or not rest or middle or at % 24 == 0
                return at == 0 or (at == 12 and x == 24 and not rest)
            size = next(x for x in (48, 36, 24, 18, 12) if fits(x))
        out.append(size)
        at += size
        ticks -= size
    return out


def _pieces_eighths(at, ticks, rest):
    """The same for 6/8, where a beat is an eighth note and three of them belong together."""
    out = []
    while ticks > 0:
        if at % 36 == 0 and ticks >= 36:
            size = 72 if ticks >= 72 and at % 72 == 0 else 36
        else:
            room = min(ticks, 36 - at % 36)
            a = at % BEAT
            if a % 3 or min(ticks, BEAT - a) % 3:
                size = next(x for x in (8, 4, 2, 1) if x <= min(ticks, BEAT - a))
            elif a:
                size = 3 if rest and a == 3 else next(x for x in (6, 3) if x <= min(room, BEAT - a))
            else:
                size = next(x for x in ((24, 12, 6, 3) if rest else (24, 18, 12, 9, 6, 3)) if x <= room)
        out.append(size)
        at += size
        ticks -= size
    return out


def written(notes, beats, eighths, spell, fifths, up=0, tied=False):
    """The notes and rests that are written in a bar, in order. up: how much higher it is written than it sounds.
    tied: the first note was already sounding in the bar before.
    -> [{'at', 'ticks', 'midi': None for a rest, 'letter', 'alter', 'octave', 'sign': the sharp (1), flat (-1) or
    natural (0) in front of it or None, 'value': 'quarter'..., 'dots', 'three': part of a triplet, 'tie': goes on in the
    next note, 'tied': goes on from the one before, 'note': its place in `notes`, 'group': notes with the same number
    share a beam, or None}, ...]"""
    length = beats * BEAT
    out, at = [], 0
    in_key = signature(fifths)
    now = {}  # what the signs in this bar have changed

    def add(k, start, ticks, midi, on):
        rest = midi is None
        parts = _pieces_eighths(start, ticks, rest) if eighths else _pieces(start, ticks, beats, rest)
        for i, size in enumerate(parts):
            if eighths:
                value, dots, three = _VALUES[size] if size != 72 else ('whole', 1, False)
                value = _HALF[value]
            else:
                value, dots, three = _VALUES[size]
            e = {'at': start, 'ticks': size, 'midi': midi, 'value': value, 'dots': dots, 'three': three, 'note': k,
                 'tie': not rest and (i + 1 < len(parts) or on), 'group': None, 'sign': None,
                 'tied': not rest and (i > 0 or (tied and k == 0 and start == 0))}
            if not rest:
                e['letter'], e['alter'], e['octave'] = letter, alter, octave = name(midi + up, spell)
                if now.get((letter, octave), in_key[letter]) != alter and not e['tied']:
                    e['sign'] = now[letter, octave] = alter
            out.append(e)
            start += size
    for k, (start, ticks, midi, on) in enumerate(notes):
        start = max(start, at)
        end = min(start + ticks, length) if start < length else start
        if end <= start:
            continue
        if start > at:
            add(None, at, start - at, None, False)
        add(k, start, end - start, midi, on and end == length)
        at = end
    if 0 < at < length:
        add(None, at, length - at, None, False)
    # beams join what belongs to one beat; in 6/8 that is three eighths
    beat, before = 36 if eighths else BEAT, None
    for i, e in enumerate(out):
        short = e['midi'] is not None and e['value'] in BEAMS
        if short and before and before['at'] // beat == e['at'] // beat:
            before['group'] = e['group'] = before['group'] if before['group'] is not None else i
        before = e if short else None
    return out
