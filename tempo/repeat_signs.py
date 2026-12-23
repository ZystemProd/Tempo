"""A lead sheet written short, with repeat signs, endings and jumps, or with every bar written out."""
import re

from .chord_names import _CHORD, _PC, _acc, display

_BASE_NAME = re.compile(r'^(.*?)\s*(\d+)?$')


def _parts_of(label):
    """'A:maj/3' or 'A/C#' -> (root, kind, colour, bass): kind is the chord without its 7th, 9th..."""
    m = _CHORD.match(display(label))
    if not m:
        return (None, '', label if label not in ('N', 'N.C.', '') else 'N', None)
    root = (_PC[m.group(1).upper()] + _acc(m.group(2))) % 12
    bass = (_PC[m.group(4).upper()] + _acc(m.group(5))) % 12 if m.group(4) else root
    q = m.group(3).lower() if m.group(3) != 'M7' else 'maj7'
    if 'b5' in q or q.startswith(('dim', 'o', '°', 'ø')):
        kind = 'dim'
    elif 'sus' in q:
        kind = 'sus'
    elif q.startswith(('aug', '+')):
        kind = 'aug'
    elif q.startswith(('m', '-')) and not q.startswith('maj'):
        kind = 'min'
    else:
        kind = 'maj'
    return root, kind, q, bass


def _alike(a, b):
    """How two bars compare: 0 the same, 1 the same but for a detail worth a small note (a 7th, the bass
    note, a change one beat earlier or later), 2 different. A bar the user corrected is never seen
    as 'almost' another chord."""
    if a['beats'] != b['beats'] or len(a['parts']) != len(b['parts']):
        return 2
    out = 0
    for (s, x), (t, y) in zip(a['parts'], b['parts']):
        if abs(s - t) > 1.01 or x[:2] != y[:2]:
            return 2
        if x != y:
            if a['edited'] or b['edited'] or x[0] is None:
                return 2
            out = 1
        elif abs(s - t) > 0.01:
            out = 1
    return out


def _merge(bars, at):
    """One written bar for the bars `at` (one for each time it is played), or None when they differ too much.
    -> (index of the bar to show, [([times it differs, from 0], index of a bar that shows how), ...])."""
    votes = [(any(bars[i]['edited'] and _alike(bars[i], bars[j]) == 0 for j in at),
              sum(_alike(bars[i], bars[j]) == 0 for j in at), -k) for k, i in enumerate(at)]
    show = at[-max(votes)[2]]
    notes = []
    for k, i in enumerate(at):
        d = _alike(bars[show], bars[i])
        if d == 2:
            return None
        if d == 1:
            same = next((n for n in notes if _alike(bars[n[1]], bars[i]) == 0), None)
            if same:
                same[0].append(k)
            else:
                notes.append(([k], i))
    return (show, notes) if len(notes) <= 2 else None


def _repeat(bars, a, size, times):
    """Write bars a .. a + size * times as one repeat, with endings if the last bars differ.
    -> (cost, item) or None. The cost is about the number of written bars."""
    rows = [list(range(a + k * size, a + (k + 1) * size)) for k in range(times)]
    if size < 4 and all(_alike(bars[a], bars[i]) < 2 for i in rows[0]):
        return None  # one chord all the time: count in fours
    body = []
    for c in range(size):
        m = _merge(bars, [r[c] for r in rows])
        if m is None:
            break
        body.append((m, [r[c] for r in rows]))
    n = len(body)
    if 2 * n < size:
        return None
    endings = []  # the times each ending is for
    for k in range(times if n < size else 0):
        for e in endings:
            if all(_merge(bars, [rows[q][c] for q in e + [k]]) for c in range(n, size)):
                e.append(k)
                break
        else:
            endings.append([k])
    if len(endings) > 3 or (size < 4 and endings and endings[1:] != [[times - 1]]):
        return None  # short repeats only get a different last time: more is hard to follow
    ends = [(e, [(_merge(bars, [rows[q][c] for q in e]), [rows[q][c] for q in e]) for c in range(n, size)])
            for e in endings]
    noted = sum(bool(m[1]) for m, _ in body + [x for _, cells in ends for x in cells])
    if noted > size // 2:
        return None
    cost = n + (size - n) * len(ends) + 2.0 + (0.25 if size >= 4 else 0.5) * len(ends) + 0.4 * noted
    cost += 1.5 if size % 2 else 0.5 if size % 4 and size > 2 else 0.0
    return cost, {'times': times, 'body': body, 'endings': ends}


def _fold(bars, a, b):
    """The shortest way to write bars a..b-1: -> (cost, [item, ...])."""
    best = [None] * (b - a) + [(0.0, None, None)]
    for i in range(b - 1, a - 1, -1):
        k = i - a
        best[k] = (1.0 + best[k + 1][0], None, i + 1)
        for size in range(2, (b - i) // 2 + 1):
            for times in range(2, (b - i) // size + 1):
                r = _repeat(bars, i, size, times)
                if r is None:
                    break  # more times will not fit either
                end = i + size * times
                cost = r[0] + best[end - a][0] + (1.2 if k % min(size, 4) else 0.0)  # keep phrases whole
                if cost < best[k][0] - 1e-6:
                    best[k] = (cost, r[1], end)
    items, i = [], a
    while i < b:
        _, item, end = best[i - a]
        if item is None:
            if not items or 'times' in items[-1]:
                items.append({'bars': []})
            items[-1]['bars'].append(i)
        else:
            items.append(item)
        i = end
    return best[0][0], items


def compact(sheet):
    """The sheet written as short as possible: repeat signs, 1st/2nd endings, and one jump back (D.C. or D.S.,
    al Fine or al Coda). -> a list of blocks {'name', 'a', 'b', 'runs'}.
    A block is a section, or sections with the same name and the same chords. Its runs are
    lists of written bars that belong together:
    {'bars': [the bars it stands for], 'passes': [the time each of them is played, from 0], 'show': the bar whose
    chords are written, 'notes': [([times], bar), ...], 'group': id of the repeat or None, 'times': how often it is played,
    'open', 'close': repeat signs, 'ending': [times] on the bars of an ending, 'first', 'last': of the ending,
    'length': bars in the ending, on its first bar, 'marks': the signs of the jump, 'jump': 'D.C.' or 'D.S.'}.
    Bars that are played after the jump back have JUMP added to their time."""
    bars = [dict(b, parts=[(at, _parts_of(c)) for at, c in b['chords']]) for b in sheet['bars']]
    secs = sheet['sections']
    w = _Writer(bars)
    best = None
    for start, size, times in [(0, 0, 0)] + _returning(secs):
        def upto(m):
            """The first m sections, with this repeat of several sections in them."""
            if not times:
                return w.write(secs[:m])
            end = start + size * times
            whole = w.long_repeat(secs, start, size, times) if m >= end else None
            if whole is None:
                return None
            parts = [w.write(secs[:start]), whole, w.write(secs[end:m])]
            return sum(p[0] for p in parts), [b for p in parts for b in p[1]]
        for m in range(1, len(secs) + 1):
            head = upto(m)
            if head is None:
                continue
            if m == len(secs):
                if best is None or head[0] < best[0] - 1e-6:
                    best = (head[0], head[1], None)
                continue
            for jump in w.jumps(head[1], secs, m):
                rest = w.write(jump['rest'])
                cost = head[0] + rest[0] + jump['cost']
                if best is None or cost < best[0] - 1e-6:
                    best = (cost, head[1] + rest[1], dict(jump, head=len(head[1])))
    _, blocks, jump = best
    if jump:
        _mark(blocks, jump)
    return blocks


JUMP = 100  # added to the times of bars that are played after D.C. or D.S.


def _base(name):
    return _BASE_NAME.match(name).group(1)


def _joined(names):
    """One name for sections that are written once: 'Verse 1–2', 'Verse 1, 3', 'Chorus'."""
    numbers = [_BASE_NAME.match(x).group(2) for x in names]
    if len(set(names)) == 1:
        return names[0]
    if not all(numbers):
        return _base(names[0])
    row = [int(n) for n in numbers] == list(range(int(numbers[0]), int(numbers[0]) + len(numbers)))
    return '%s %s' % (_base(names[0]), '%s–%s' % (numbers[0], numbers[-1]) if row else ', '.join(numbers))


def _returning(secs):
    """Two or more sections that come back at once in the same order: [(first section, sections, times), ...]."""
    out = []
    key = [(_base(s['name']), s['b'] - s['a']) for s in secs]
    for size in range(2, len(secs) // 2 + 1):
        for i in range(len(secs) - 2 * size + 1):
            part = key[i:i + size]
            if len(set(part)) < 2 or not all(k[0] for k in part):
                continue
            times = 1
            while key[i + times * size:i + (times + 1) * size] == part:
                times += 1
                if times > 1:
                    out.append((i, size, times))
    return out


class _Writer:
    """Writes sections as short as possible, and finds where a jump back saves more."""

    def __init__(self, bars):
        self.bars = bars
        self.folds, self.wholes, self.group = {}, {}, 0

    def _fold(self, a, b):
        if (a, b) not in self.folds:
            self.folds[a, b] = _fold(self.bars, a, b)
        return self.folds[a, b]

    def _whole(self, a, size, times):
        """Neighbouring sections with the same chords as one repeat."""
        if (a, size, times) not in self.wholes:
            found = [r for r in (_repeat(self.bars, a, n, size * times // n)
                                 for n in range(2, size + 1) if size % n == 0) if r]
            self.wholes[a, size, times] = min(found, key=lambda r: r[0], default=(None, None))
        return self.wholes[a, size, times]

    def write(self, secs):
        """-> (cost, blocks), with repeats inside sections and of neighbouring sections."""
        total, blocks, k = 0.0, [], 0
        while k < len(secs):
            a, size = secs[k]['a'], secs[k]['b'] - secs[k]['a']
            cost, items = self._fold(a, secs[k]['b'])
            alone, end, j, base = cost, k + 1, k + 1, _base(secs[k]['name'])
            while base and j < len(secs) and _base(secs[j]['name']) == base and secs[j]['b'] - secs[j]['a'] == size:
                alone += self._fold(secs[j]['a'], secs[j]['b'])[0]
                j += 1
                c, item = self._whole(a, size, j - k)
                if item and c < alone - 1e-6:
                    cost, items, end = c, [item], j
            names = [s['name'] for s in secs[k:end]]
            name = _joined(names) + (' ×%d' % len(names) if len(names) > 1 and not _BASE_NAME.match(names[0]).group(2) else '')
            blocks.append({'name': name, 'color': secs[k]['name'], 'a': a, 'b': secs[end - 1]['b'],
                           'runs': [self._run(item) for item in items]})
            total += cost
            k = end
        return total, [b for b in blocks if b['runs']]

    def _run(self, item):
        if 'bars' in item:
            return [_written([i], [0], (i, []), None, 1) for i in item['bars']]
        n = item['times']
        self.group += 1
        run = [_written(at, list(range(n)), m, self.group, n) for m, at in item['body']]
        run[0]['open'] = True
        if not item['endings']:
            run[-1]['close'] = True
        for passes, cells in item['endings']:
            part = [dict(_written(at, passes, m, self.group, n), ending=passes) for m, at in cells]
            part[0]['first'] = part[-1]['last'] = True
            part[0]['length'] = len(part)
            part[-1]['close'] = passes != [n - 1]  # after the last time the music goes on
            run += part
        return run

    def long_repeat(self, secs, start, size, times):
        """Several sections between one pair of repeat signs, such as |: Verse Chorus :|. -> (cost, blocks) or None."""
        self.group += 1
        n = secs[start + size - 1]['b'] - secs[start]['a']
        blocks, noted, other = [], 0, 0
        for k in range(start, start + size):
            same = secs[k:start + size * times:size]
            cells = []
            for c in range(secs[k]['b'] - secs[k]['a']):
                at = [s['a'] + c for s in same]
                m = _merge(self.bars, at)
                if m is None:
                    if len({self.bars[i]['beats'] for i in at}) > 1:
                        return None
                    other += 1
                    m = (at[0], [([q], i) for q, i in enumerate(at) if _alike(self.bars[at[0]], self.bars[i])])
                noted += bool(m[1])
                cells.append(_written(at, list(range(times)), m, self.group, times))
            blocks.append({'name': _joined([s['name'] for s in same]), 'color': secs[k]['name'], 'a': secs[k]['a'],
                           'b': secs[k]['b'], 'runs': [cells]})
        if other > n // 8 or noted > n // 2:
            return None
        blocks[0]['runs'][0][0]['open'] = True
        blocks[-1]['runs'][0][-1]['close'] = True
        return n + 2.5 + 0.4 * noted + other, blocks

    def jumps(self, blocks, secs, m):
        """Ways to play the bars from section m on by jumping back into blocks. The bars played after the jump follow
        the written ones; repeats are not taken again unless that is what the song does ('with repeats').
        The chords decide, not the names of the sections: those are guesses, and often wrong.
        A jump is harder to read than a repeat, so it has to save more: least of all right where it would leave again."""
        begin, n = secs[m]['a'], secs[-1]['b']
        section = {i: s for s in secs[m:] for i in range(s['a'], s['b'])}
        for s, first in enumerate(blocks):
            if not first['name']:
                continue
            for again in (False, True):
                path = _path(blocks, s, again)
                if path is None:
                    continue
                best, noted, other = None, 0, 0
                for k, (cell, _, starts, ends, whole) in enumerate(path):
                    i = begin + k
                    if (i >= n or self.bars[cell['show']]['beats'] != self.bars[i]['beats']
                            or (i == section[i]['a'] and not (starts or cell['open']))):
                        break
                    d = _alike(self.bars[cell['show']], self.bars[i])
                    noted, other = noted + (d > 0), other + (d == 2)
                    done = i + 2 >= section[i]['b'] or ends or (k + 1) % 4 == 0
                    if done and whole and d < 2 and k >= 7 and other <= (k + 1) // 8 and noted <= (k + 1) // 3:
                        best = (k + 1, noted, other)
                if best:
                    size, noted, other = best
                    stop = begin + size
                    rest = [dict(x, a=max(x['a'], stop), name=x['name'] if x['a'] >= stop else 'Coda')
                            for x in secs[m:] if x['b'] > stop]
                    last = path[size - 1][0] is blocks[-1]['runs'][-1][-1]
                    yield {'path': [c[0] for c in path[:size]], 'begin': begin, 'rest': rest, 'again': again,
                           'top': s == 0, 'cost': 4.0 + 0.4 * noted + other + (4.0 if last else 0.0), 'bars': self.bars}


def _path(blocks, s, again):
    """The written bars from block s on in the order they are played after a jump: every repeat once with its last
    ending, or (again) all times. -> [(cell, block, starts the block, ends the block, no repeat is unfinished), ...],
    or None when playing the repeats again makes no difference or is not possible."""
    flat = [(c, b, c is b['runs'][0][0], c is b['runs'][-1][-1]) for b in blocks[s:] for r in b['runs'] for c in r]
    if not again:
        return [x + (True,) for x in flat if x[0]['ending'] is None or x[0]['times'] - 1 in x[0]['ending']]
    out, k = [], 0
    if flat[0][0]['group'] is not None and not flat[0][0]['open']:
        return None  # in the middle of a repeat
    while k < len(flat):
        g = flat[k][0]['group']
        j = k + 1
        while g is not None and j < len(flat) and flat[j][0]['group'] == g:
            j += 1
        if g is None:
            out.append(flat[k] + (True,))
        else:
            times = flat[k][0]['times']
            for q in range(times):
                mine = [x for x in flat[k:j] if x[0]['ending'] is None or q in x[0]['ending']]
                out += [x + (q == times - 1 and x is mine[-1],) for x in mine]
        k = j
    return out if len(out) > len(flat) else None


def _mark(blocks, jump):
    """Write the signs of a jump back, and add the bars that are played after it to the written ones."""
    word = 'D.C.' if jump['top'] else 'D.S.'
    path, head = jump['path'], blocks[:jump['head']]
    for k, cell in enumerate(path):
        i = jump['begin'] + k
        t = JUMP + sum(p >= JUMP for p in cell['passes'])
        cell['bars'].append(i)
        cell['passes'].append(t)
        cell['jump'] = word
        if _alike(jump['bars'][cell['show']], jump['bars'][i]):
            cell['notes'].append(([t], i))
    coda = bool(jump['rest'])
    if not jump['top']:
        path[0]['marks'].append('segno')
    path[-1]['marks'].append('to coda' if coda else 'fine')
    repeats = jump['again'] and any(c['group'] is not None for c in path)
    head[-1]['runs'][-1][-1]['marks'].append('%s al %s%s' % (word, 'Coda' if coda else 'Fine', ', with repeats' if repeats else ''))
    if coda:
        blocks[jump['head']]['runs'][0][0]['marks'].append('coda')


def _written(at, passes, merged, group, times):
    show, notes = merged
    return {'bars': list(at), 'passes': list(passes), 'show': show, 'notes': [([passes[k] for k in ks], i) for ks, i in notes],
            'group': group, 'times': times, 'open': False, 'close': False, 'ending': None, 'first': False, 'last': False,
            'marks': [], 'jump': ''}


def plain(sheet):
    """The sheet with every bar written out, in the same form as compact()."""
    return [{'name': s['name'], 'color': s['name'], 'a': s['a'], 'b': s['b'],
             'runs': [[_written([i], [0], (i, []), None, 1) for i in range(s['a'], s['b'])]]} for s in sheet['sections']]


def unsure(sheet, cell):
    """The numbers of the chords in a written bar that Tempo is not sure of: in at least half of the times it is played."""
    bars = sheet['bars']
    show = bars[cell['show']]
    if show['edited']:
        return []
    same = [bars[i] for i in cell['bars'] if [_parts_of(c)[:2] for _, c in bars[i]['chords']]
            == [_parts_of(c)[:2] for _, c in show['chords']]]
    return [k for k in range(len(show['chords'])) if 2 * sum(k in b['unsure'] for b in same) >= len(same)]


def ordinal(n):
    return '%d%s' % (n, 'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))


def _signs(text):
    """'Bbm7b5/F#' with real flat and sharp signs."""
    return re.sub(r'(?<=[A-G])b|b(?=\d)', '♭', text).replace('#', '♯')


def time_name(cell, k):
    """Which time a written bar is played: '2nd', or 'D.S.' after the jump back."""
    if k < JUMP:
        return ordinal(k + 1)
    return cell['jump'] + (' %d' % (k - JUMP + 1) if cell['passes'].count(JUMP + 1) else '')


def note_texts(sheet, cell, names, semis):
    """What differs in some of the times a written bar is played: ['2nd: G7', '3rd: C♯ on beat 4', 'D.S.: Em']."""
    out = []
    main = sheet['bars'][cell['show']]['chords']
    for passes, i in cell['notes']:
        other = sheet['bars'][i]['chords']
        a, b = ([_signs(display(c, names, semis)) for _, c in x] for x in (main, other))
        if a == b:
            what = ', '.join('%s on beat %d' % (c, at + 1) for (at, _), (was, _), c in zip(other, main, b) if at != was)
        else:
            what = ' '.join(b)
        out.append('%s: %s' % (', '.join(time_name(cell, p) for p in passes), what))
    return out
