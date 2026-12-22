"""How far the analysis of a song has come. The background process writes it to a small file, which the
window reads to show a progress bar.

To add a step to the analysis: give it a line in STEPS, name it in the list passed to start() (see
analysis.analyze) and call step('name', parts) where the work begins and tick() after every part.
Without start() all of this does nothing, and a step that is missing from the list leaves the bar where
it is until the next step begins.
"""
import json
import os
import threading

# step: (roughly how long it takes compared with the others, what the window says meanwhile)
STEPS = {
    'open': (2, 'Opening the song…'),
    'chords': (29, 'Listening to the chords…'),
    'chords2': (2, 'Checking the chords…'),
    'beats': (25, 'Finding the beats…'),
    'bars': (6, 'Finding the bar lines…'),
    'sections': (1, 'Finding the sections…'),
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


def _write():
    plan, at = _run['plan'], _run['at']
    if at < 0 or not _run['parts']:
        return
    done = sum(s[1] for s in plan[:at]) + plan[at][1] * _run['done'] / _run['parts']
    try:
        with open(_run['path'] + '.tmp', 'w', encoding='utf-8') as f:
            json.dump([round(done / sum(s[1] for s in plan), 4), plan[at][2]], f)
        os.replace(_run['path'] + '.tmp', _run['path'])
    except OSError:
        pass  # the window is reading it right now (Windows): the next part will get through


def read(path):
    """(0..1, what is going on), or None when there is nothing to read yet."""
    try:
        with open(path, encoding='utf-8') as f:
            done, text = json.load(f)
        return float(done), str(text)
    except (OSError, ValueError, TypeError):
        return None
