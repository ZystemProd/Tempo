"""How chords and keys are written: spelled for the key, moved to another key, and read as the user typed them."""
import re

_SHARP = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
_FLAT = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']
_MIXED = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
_PC = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11, 'H': 11}
_QUALITY = {'maj': '', 'min': 'm', 'sus4': 'sus4', 'sus2': 'sus2', 'dim': 'dim', 'aug': 'aug', '7': '7',
            'maj7': 'maj7', 'min7': 'm7', 'hdim7': 'm7b5', 'dim7': 'dim7', 'sus4(b7)': '7sus4', '9': '9',
            'maj9': 'maj9', 'min9': 'm9'}
_BASS = {'2': 2, 'b3': 3, '3': 4, '5': 7, 'b7': 10}
_CHORD = re.compile(r'^([A-Ha-h])([#b♯♭]?)([^/\s]*)(?:/([A-Ha-h])([#b♯♭]?))?$')
_KEY = re.compile(r'^\s*([A-Ga-g])([#b♯♭]?)\s*(.*)$')


def _acc(a):
    return {'#': 1, '♯': 1, 'b': -1, '♭': -1}.get(a, 0)


def note_names(key, semis=0):
    """Names for the 12 notes that suit the key (as text, e.g. 'Bb major') after transposing."""
    m = _KEY.match(key or '')
    if not m:
        return _MIXED
    tonic = (_PC[m.group(1).upper()] + _acc(m.group(2)) + semis) % 12
    rest = m.group(3)
    minor = rest.lower().startswith('min') or rest.strip() == 'm' or rest.startswith('moll')
    major = (tonic + 3) % 12 if minor else tonic
    if major in (0, 7):  # C, G: F# and C#, but Eb, Ab and Bb
        return _MIXED
    if major in (5, 10, 3, 8, 1, 6):  # F, Bb, Eb, Ab, Db, Gb
        return _FLAT
    return _SHARP


def key_signature(key, semis=0):
    """Sharps (above 0) or flats (below 0) of the key after transposing; 0 when the key is not known."""
    m = _KEY.match(key or '')
    if not m:
        return 0
    rest = m.group(3)
    minor = rest.lower().startswith('min') or rest.strip() == 'm' or rest.startswith('moll')
    tonic = _PC[m.group(1).upper()] + _acc(m.group(2)) + semis + (3 if minor else 0)
    return (0, -5, 2, -3, 4, -1, -6, 1, -4, 3, -2, 5)[tonic % 12]


def display(label, names=_MIXED, semis=0):
    """'A:maj/3' (as recognised) or 'A/C#' (as typed) -> 'A/C#', transposed by semis."""
    if label in ('N', 'N.C.', ''):
        return 'N.C.' if label else ''
    if ':' in label:
        root, q = label.split(':', 1)
        q, _, bass = q.partition('/')
        r = _MIXED.index(root)
        out = names[(r + semis) % 12] + _QUALITY.get(q, q)
        return out + ('/' + names[(r + _BASS[bass] + semis) % 12] if bass else '')
    m = _CHORD.match(label)
    if not m or semis % 12 == 0:  # typed in this key: keep the user's spelling
        return label
    r = _PC[m.group(1).upper()] + _acc(m.group(2)) + semis
    out = names[r % 12] + m.group(3)
    if m.group(4):
        out += '/' + names[(_PC[m.group(4).upper()] + _acc(m.group(5)) + semis) % 12]
    return out


def typed(text, semis=0):
    """Check the chords a user typed ('G  A/C#') and move them back to the recording's key.
    Returns the cleaned-up text, or None when a word is not a chord."""
    words = []
    for w in re.split(r'[\s,|]+', text.strip()):
        if not w:
            continue
        if w.upper().replace('.', '') in ('NC', 'N') or w == '-':
            words.append('N')
        elif _CHORD.match(w):
            w = w[0].upper() + w[1:]
            words.append(display(w, _MIXED, -semis) if semis % 12 else w)
        else:
            return None
    return ' '.join(words)
