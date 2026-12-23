"""The user's own changes to a lead sheet: read, put aside, brought back and told in words (see leadsheet.py)."""
import json

import numpy as np

from . import sections as sections_mod


def stored(song):
    try:
        d = json.loads((song or {}).get('leadsheet') or '{}')
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


# What the user corrected in the song itself; the rest ('per_row') is how they like to read it.
CORRECTIONS = ('chords', 'melody', 'bar_lines', 'shift', 'meter')


def corrections(song):
    """Everything the user corrected, with their own sections as 'sections'. Empty when they changed nothing."""
    d = {k: v for k, v in stored(song).items() if k in CORRECTIONS and v}
    if sections_mod.stored(song) is not None:
        d['sections'] = song['sections']
    return d


def swap_corrections(song, new):
    """-> the song fields 'leadsheet' and 'sections' with `new` (see corrections) in place of the user's present
    corrections. Those are put aside under 'before', so that they can always be brought back."""
    now, d = corrections(song), stored(song)
    before = now or (d.get('before') if not new else None)
    d = {k: v for k, v in d.items() if k not in CORRECTIONS and k != 'before'}
    d.update((k, v) for k, v in new.items() if k != 'sections')
    if before:
        d['before'] = before
    return {'leadsheet': json.dumps(d) if d else '', 'sections': new.get('sections') or ''}


def describe(found):
    """The result of corrections() in words: 'chords in 3 bars, your sections'."""
    n, m = len(found.get('chords') or ()), len(found.get('melody') or ())
    return ', '.join(text for text, there in (
        ('chords in %d bar%s' % (n, '' if n == 1 else 's'), n),
        ('the melody in %d bar%s' % (m, '' if m == 1 else 's'), m),
        ('your sections', found.get('sections')),
        ('moved bar lines', found.get('bar_lines') or found.get('shift')),
        ('beats per bar', found.get('meter'))) if there)


def same_shift(old, new, mine):
    """'All bars start a beat later' counts from the bar lines Tempo found. -> the shift that keeps the user's
    bar lines where they are when a new analysis found others."""
    shift = mine.get('shift') or 0
    a, b = np.array(old.get('beats') or ()), np.array(new['beats'])
    if not shift or not len(a) or not len(b):
        return shift
    near = lambda beats, t: int(np.argmin(np.abs(beats - t)))
    i = near(a, old['bar1']) + shift
    if i >= len(a):
        i -= mine.get('meter') or old['meter']
    return (near(b, a[i]) - near(b, new['bar1'])) % (mine.get('meter') or new['meter'])
