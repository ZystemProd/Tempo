"""Prints what is new in a version, from WHATS-NEW.md. It becomes the text of the release, which Tempo shows in
its update window."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def notes(version):
    with open(os.path.join(ROOT, 'WHATS-NEW.md'), encoding='utf-8') as f:
        parts = re.split(r'^## +(\S+)\s*$', f.read(), flags=re.M)
    return dict(zip(parts[1::2], (p.strip() for p in parts[2::2]))).get(version.lstrip('v'), '')


if __name__ == '__main__':
    text = notes(sys.argv[1])
    if not text:
        sys.exit('WHATS-NEW.md says nothing about %s.' % sys.argv[1])
    sys.stdout.reconfigure(encoding='utf-8')
    print(text)
