"""Song sections (Intro, Verse, Chorus, ...) as markers: [{'t': seconds, 'name': str}, ...].

* naming.py: from the words, the sound and the harmony together, for songs that have a lead sheet.
* from_lyrics(): from timed lyrics alone. Lines are grouped into blocks at pauses; a block whose words
  come back is the chorus, a short repeated block just before each chorus is the pre-chorus,
  new blocks are verses, a new block late in the song is the bridge; long stretches without
  singing become Intro / Instrumental / Outro.
* Audio-based sections come from parts.py by way of leadsheet.py ('Verse 1', 'Chorus', ...), or as 'A', 'B', ...
  from analysis.py when only the sections were asked for (for songs without timed lyrics).
* Sections the user edited are stored per song and take precedence.
"""
import json
import re

import numpy as np

from . import naming

COLORS = {'intro': '#8f877b', 'outro': '#8f877b', 'verse': '#6fb38a', 'pre-chorus': '#b48ad6',
          'chorus': '#e8a33d', 'bridge': '#e0708f', 'instrumental': '#5fa8c9', 'solo': '#5fa8c9'}
_CYCLE = ['#6fb38a', '#e8a33d', '#b48ad6', '#e0708f', '#5fa8c9', '#c9b458', '#8fa3e8']
_NOTE_ONLY = re.compile(r'^[\W_♪♫]*$')


def color_for(name):
    key = re.sub(r'\s*\d+$', '', (name or '').strip().lower())
    if key in COLORS:
        return COLORS[key]
    if len(key) == 1 and key.isalpha():
        return _CYCLE[(ord(key) - ord('a')) % len(_CYCLE)]
    return _CYCLE[sum(map(ord, key)) % len(_CYCLE)]


def _norm(text):
    return re.sub(r'\s+', ' ', re.sub(r"[^\w\s']", '', text.lower())).strip()


def _overlap(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def from_lyrics(lines, duration):
    """lines: [(seconds, text), ...] from timed lyrics (already shifted by any timing offset)."""
    timed = [(float(t), (x or '').strip()) for t, x in lines if t is not None]
    timed.sort(key=lambda p: p[0])
    sung = [(t, x) for t, x in timed if x and not _NOTE_ONLY.match(x)]
    if len(sung) < 4:
        return []
    times = np.array([t for t, _ in sung])
    med = float(np.median(np.diff(times))) if len(times) > 1 else 3.0
    blank_times = [t for t, x in timed if not x or _NOTE_ONLY.match(x)]
    stanzas = [[sung[0]]]
    for (t0, _), (t1, x1) in zip(sung, sung[1:]):
        pause = t1 - t0 > max(3.5, 2.0 * med)
        blank = any(t0 < b < t1 for b in blank_times)
        if pause or blank:
            stanzas.append([])
        stanzas[-1].append((t1, x1))
    sigs = [{_norm(x) for _, x in st} for st in stanzas]
    group = []
    for i, sg in enumerate(sigs):
        gid = next((group[j] for j in range(i) if _overlap(sg, sigs[j]) >= 0.5), None)
        group.append(gid if gid is not None else i)
    counts = {g: group.count(g) for g in set(group)}
    repeated = [g for g, c in counts.items() if c >= 2]
    chorus = None
    if repeated:
        chorus = max(repeated, key=lambda g: (counts[g], sum(len(stanzas[i]) for i in range(len(group)) if group[i] == g)))
    pre = None
    for g in repeated:
        if g == chorus:
            continue
        idx = [i for i in range(len(group)) if group[i] == g]
        if all(i + 1 < len(group) and group[i + 1] == chorus for i in idx) and \
                np.mean([len(stanzas[i]) for i in idx]) <= 4:
            pre = g
            break
    n_chorus_before = 0
    verse_no = {}
    names = []
    for i, g in enumerate(group):
        start = stanzas[i][0][0]
        if g == chorus:
            name = 'Chorus'
            n_chorus_before += 1
        elif g == pre:
            name = 'Pre-chorus'
        elif counts[g] == 1 and n_chorus_before >= 2 and start > 0.5 * duration and \
                any(group[j] == chorus for j in range(i + 1, len(group))):
            name = 'Bridge'
        else:
            if g not in verse_no:
                verse_no[g] = len(verse_no) + 1
            name = 'Verse %d' % verse_no[g]
        names.append(name)
    if chorus is None:  # nothing repeats: plain numbered parts read better than guesses
        names = ['Verse %d' % (k + 1) for k in range(len(stanzas))]
    out = []
    first = stanzas[0][0][0]
    if first > 6.0:
        out.append({'t': 0.0, 'name': 'Intro'})
    tail = min(6.0, 1.3 * med)
    for i, st in enumerate(stanzas):
        start = max(0.0, st[0][0] - 0.4)
        if not out or out[-1]['name'] != names[i]:
            out.append({'t': 0.0 if (i == 0 and first <= 6.0) else round(start, 2), 'name': names[i]})
        end = st[-1][0] + tail
        nxt = stanzas[i + 1][0][0] if i + 1 < len(stanzas) else None
        if nxt is not None and nxt - end > 10.0:
            out.append({'t': round(end, 2), 'name': 'Instrumental'})
        elif nxt is None and duration - end > 12.0:
            out.append({'t': round(end, 2), 'name': 'Outro'})
    return out


def from_segments(segments):
    """Audio-based segments from analysis: [{'t', 'label'}] -> markers"""
    return [{'t': float(s['t']), 'name': s['label']} for s in segments or []]


def stored(song):
    """Sections the user edited, or None."""
    try:
        d = json.loads(song.get('sections') or '{}') if song else {}
    except ValueError:
        return None
    if isinstance(d, dict) and d.get('edited'):
        return list(d.get('items') or [])
    return None


def for_song(song, lyrics_lines=None, lyrics_synced=False, lyrics_offset=0.0, analysis=None, duration=0.0):
    """The markers to show: edited ones, else from timed lyrics, else from the audio analysis."""
    st = stored(song)
    if st is not None:
        return st, 'edited'
    lines = [(t + lyrics_offset, x) for t, x in lyrics_lines if t is not None] if lyrics_synced and lyrics_lines else None
    if analysis and analysis.get('sheet'):  # everything there is to go by: words, sound and harmony together
        items = naming.sections(analysis['sheet'], lines, (song or {}).get('title') or '')
        if items:
            return items, 'lyrics' if lines else 'audio'
        if analysis['sheet'].get('parts') and analysis.get('segments'):  # from an older Tempo, until its lead sheet opens
            return from_segments(analysis['segments']), 'audio'
    if lines:
        items = from_lyrics(lines, duration)
        if items:
            return items, 'lyrics'
    if analysis and analysis.get('segments'):
        return from_segments(analysis['segments']), 'audio'
    return [], ''
