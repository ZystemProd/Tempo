"""How far the analysis of a song has come. The background process writes it to a small file, which the
window reads to show a progress bar.

To add a step to the analysis: give it a line in STEPS, name it in the list passed to start() (see
analysis.analyze) and call step('name', parts) where the work begins and tick() after every part.
Without start() all of this does nothing, and a step that is missing from the list leaves the bar where
it is until the next step begins.

The lead sheet as far as it is known goes to a second file (draft), so that the window can show it being made.
"""
import json
import os
import threading

# step: (roughly how long it takes compared with the others, what the window says meanwhile)
STEPS = {
    'open': (2, 'Opening the song…'),
    'chords2': (2, 'Listening to the chords…'),
    'beats': (27, 'Finding the beats and the first chords…'),
    'chords': (29, 'Listening more closely to the chords…'),
    'bars': (5, 'Finding the bar lines…'),
    'sections': (1, 'Finding the sections…'),
    'melody': (6, 'Writing out the melody…'),
}

_lock = threading.Lock()
_run = None


def start(path, steps):
    """Report to the file `path` from now on. steps: the names of the steps to come, in order; one that is
    done twice is there twice."""
    global _run
    _run = {'path': path, 'plan': [(s,) + STEPS[s] for s in steps], 'at': -1, 'parts': 1, 'done': 0} if path else None


def step(name, parts=1):
    """The next step called `name` begins; tick() will be called `parts` times."""
    with _lock:
        if not _run:
            return
        later = [i for i, s in enumerate(_run['plan']) if s[0] == name and i > _run['at']]
        if later:
            _run.update(at=later[0], parts=max(1, parts), done=0)
        else:  # not in the plan
            _run['parts'] = 0
        _write()


def tick():
    with _lock:
        if _run and _run['at'] >= 0 and _run['parts']:
            _run['done'] = min(_run['done'] + 1, _run['parts'])
            _write()


def wanted():
    """Whether anybody is watching."""
    return _run is not None


def draft(data):
    """Show this unfinished lead sheet (see leadsheet._Draft) from now on."""
    if _run:
        _save(_run['path'] + '.draft', data)


def _save(path, data):
    try:
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(path + '.tmp', path)
    except OSError:
        pass  # the window is reading it right now (Windows): the next part will get through


def _write():
    plan, at = _run['plan'], _run['at']
    if at < 0 or not _run['parts']:
        return
    done = sum(s[1] for s in plan[:at]) + plan[at][1] * _run['done'] / _run['parts']
    _save(_run['path'], [round(done / sum(s[1] for s in plan), 4), plan[at][2]])


class TimeLeft:
    """Works out how long it still takes. expected: seconds for the whole job, going by earlier songs, if known."""

    def __init__(self, expected=None):
        self.expected = expected
        self.done, self.total = 0.0, expected
        self.shown = None

    def seconds(self, done, elapsed):
        """done: 0..1 as in read(). elapsed: seconds since the start. -> seconds left, or None when it is too
        early to say."""
        if done > self.done:  # a part is ready: only then the pace is known
            self.done = done
            pace = elapsed / done
            if self.expected:
                w = min(1.0, 2 * done)  # trust the pace of this song more and more
                self.total = (1 - w) * self.expected + w * pace
            elif done >= 0.08:
                self.total = pace
        if self.total is None:
            return None
        left = max(0.0, self.total - elapsed)
        if self.shown is None or left < self.shown or left > self.shown + 10:  # no small steps back up
            self.shown = left
        return self.shown


def time_text(seconds):
    if seconds is None:
        return ''
    if seconds >= 100:
        n = int(seconds / 60 + 0.5)
        return 'About %d minutes left' % n
    if seconds >= 55:
        return 'About a minute left' if seconds < 75 else 'About a minute and a half left'
    if seconds >= 5:
        return 'About %d seconds left' % (10 * max(1, int(seconds / 10 + 0.5)))
    return 'Almost done'


def read(path):
    """(0..1, what is going on), or None when there is nothing to read yet."""
    try:
        with open(path, encoding='utf-8') as f:
            done, text = json.load(f)
        return float(done), str(text)
    except (OSError, ValueError, TypeError):
        return None


def read_draft(path, seen=None):
    """(stamp, the unfinished lead sheet), or None when there is none or it is the one with the stamp `seen`."""
    try:
        stamp = os.stat(path + '.draft').st_mtime_ns
        if stamp == seen:
            return None
        with open(path + '.draft', encoding='utf-8') as f:
            data = json.load(f)
        return (stamp, data) if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def files(path):
    """Everything that may have been written for `path`."""
    return [path + end for end in ('', '.tmp', '.draft', '.draft.tmp')]
