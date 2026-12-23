"""The melody and the words in the bars of a lead sheet."""
import bisect
import re

from . import notation, words as words_mod


def _add_melody(bars, melody, begins, mine):
    """Put the melody in the bars, and then the user's own bars. -> how many of those fit nowhere."""
    k = 0
    for bar in bars:
        a, b = bar['at'] * notation.BEAT, (bar['at'] + bar['beats']) * notation.BEAT
        while k < len(melody) and melody[k][0] + melody[k][1] <= a:
            k += 1
        for n, (tick, ticks, midi) in enumerate(melody[k:], k):
            if tick >= b:
                break
            start, end = max(tick, a), min(tick + ticks, b)
            if end > start:
                bar['notes'].append([start - a, end - start, midi, tick + ticks > b])
                bar['clear'].append(begins[n] / 100 if n < len(begins) else 0.8)
    lost = 0
    for t, notes in mine:
        bar = min(bars, key=lambda b: abs(b['t'] - t), default=None)
        if bar and abs(bar['t'] - t) < 0.3 * (bar['end'] - bar['t']):
            bar['notes'], bar['sung_edited'] = [list(n) for n in notes if n[0] < bar['beats'] * notation.BEAT], True
            bar['clear'] = [0.8] * len(bar['notes'])
        else:
            lost += 1
    for bar, after in zip(bars, bars[1:] + [None]):  # a tie needs the same note on both sides
        if bar['notes']:
            tick, ticks, midi, on = bar['notes'][-1]
            on = bool(on and tick + ticks >= bar['beats'] * notation.BEAT and after and after['notes']
                      and after['notes'][0][0] == 0 and after['notes'][0][2] == midi)
            bar['notes'][-1][3] = on
            if on:
                after['tied'] = True
    return lost


def written_up(sheet, semis):
    """How many semitones higher the melody is written than it sounds, for a sheet that is transposed by `semis`."""
    return notation.octaves([(n[1], n[2]) for b in sheet['bars'] for n in b['notes']], semis)


def sung_bar(sheet, cell):
    """The bar whose melody is written in a cell of plain() or compact(): the first time it is played, unless the user
    corrected another one."""
    bars = sheet['bars']
    here = [i for i in cell['bars'] if bars[i]['beats'] == bars[cell['show']]['beats']]
    return next((i for i in here if bars[i]['sung_edited']), next((i for i in here if bars[i]['notes']), cell['show']))


def timed_words(lines, offset, bars):
    """Timed lyrics divided over the bars: -> for every bar a list of (beat, word, 0, 0), in the form of sung_words().
    Only the start of a line is known, so the time of each word in it is worked out from the length of the line."""
    out = [[] for _ in bars]
    if not bars:
        return out
    starts = [b['t'] for b in bars]
    lines = sorted((t + offset, text.strip()) for t, text in lines if t is not None)
    for k, (t, text) in enumerate(lines):
        if not re.search(r'\w', text) or t >= bars[-1]['end']:
            continue
        gap = lines[k + 1][0] - t if k + 1 < len(lines) else 1e9
        words = text.split()
        size = sum(len(w) + 1 for w in words)
        length = min(0.9 * gap, 0.11 * size)
        i = max(0, bisect.bisect_right(starts, t) - 1)
        if i + 1 < len(bars) and starts[i + 1] - t < 0.4 * (bars[i]['end'] - bars[i]['t']) / bars[i]['beats']:
            t = starts[i + 1]  # just before a bar line: it belongs to the next bar
        done = 0
        for w in words:
            at = t + length * done / size
            done += len(w) + 1
            i = max(0, bisect.bisect_right(starts, at + 0.02) - 1)
            b = bars[i]
            beat = b['beats'] * (at - b['t']) / (b['end'] - b['t'])
            out[i].append((min(b['beats'] - 1.0, max(0.0, beat)), w, 0, 0.0))
    return out


def sung_words(lines, sheet):
    """Timed lyrics under the notes of the melody: -> for every bar a list of (beat, syllable, how it goes on: 0 when
    the word ends or see words.syllables(), the beat until which it is held or 0). A syllable that is still held in the
    next bar comes back there without text. Bars without notes get whole words, as from timed_words()."""
    bars = sheet['bars']
    out = [[] for _ in bars]
    if not bars:
        return out
    starts = [b['t'] for b in bars]
    seconds = lambda i, tick: bars[i]['t'] + (bars[i]['end'] - bars[i]['t']) * tick / notation.BEAT / bars[i]['beats']
    notes, where = [], []
    for i, bar in enumerate(bars):
        for k, ((tick, ticks, _, _), clear) in enumerate(zip(bar['notes'], bar['clear'])):
            stop = seconds(i, tick + ticks)
            if k == 0 and bar['tied'] and notes:
                notes[-1][1] = stop
            else:
                notes.append([seconds(i, tick), stop, clear])
                where.append((i, tick / notation.BEAT))
    items = words_mod.align([(t, x) for t, x in lines if re.search(r'\w', x) and t < bars[-1]['end']], notes, bars[-1]['end'])
    put = []  # [bar, beat, text, how it goes on, note or None]
    for k, x in enumerate(items):
        n, before = x['note'], items[k - 1] if k else None
        if n is not None:
            put.append([*where[n], x['text'], x['more'], n])
            continue
        last = put[-1] if put else None
        if last and before['more']:  # the word goes on on the same note
            last[2:4] = last[2] + x['text'], x['more']
        elif last and last[4] is not None and (x['time'] < notes[last[4]][0] or (
                before['line'] == x['line'] and x['time'] < notes[last[4]][1] + 0.2)):
            last[2:4] = last[2] + ' ' + x['text'], x['more']
        else:
            i = max(0, bisect.bisect_right(starts, x['time'] + 0.02) - 1)
            beat = bars[i]['beats'] * (x['time'] - starts[i]) / (bars[i]['end'] - starts[i])
            put.append([i, min(bars[i]['beats'] - 1.0, max(0.0, beat)), x['text'], x['more'], None])
    sung = [p[4] for p in put if p[4] is not None] + [len(notes)]
    after = dict(zip(sung, sung[1:]))
    for i, beat, text, more, n in put:
        held = []  # where the notes begin that are sung on this syllable too
        if n is not None and not more:
            for q in range(n + 1, after[n]):
                if notes[q][0] - notes[q - 1][1] > 0.12:
                    break
                held.append(where[q])
        last = held[-1] if held else (i, 0.0)
        out[i].append((beat, text, more, (last[1] if last[0] == i else float(bars[i]['beats'])) if held else 0.0))
        for j in range(i + 1, last[0] + 1):
            out[j].append((0.0, '', 0, last[1] if j == last[0] else float(bars[j]['beats'])))
    return [sorted(b, key=lambda x: x[0]) for b in out]


def said(words):
    """The words of a bar as one text. words: a list from timed_words() or sung_words()."""
    out = ''
    for _, text, more, _ in words:
        out += text + ('' if more or not text else ' ')
    return out.strip()
