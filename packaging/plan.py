"""Decides what a release has to build and in which order. Prints lines for $GITHUB_OUTPUT.

app, splitter  the computers to build for (packaging/targets.json). The splitter add-on is left out
               where the newest one that was published is still right: Tempo finds it in that release.
quick          true when installed apps can take this version as a quick code-only update. It is then
               published right away, and the apps are added to the release when they are built.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Everything that decides what is in the add-on.
SPLITTER = ['splitter.py', 'tempo/stems_worker.py', 'tempo/audio.py', 'requirements-splitter.txt',
            'constraints-mac-intel.txt', '.github/workflows/release.yml']


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'tempo-build'})
    if url.startswith('https://api.github.com/') and os.environ.get('GH_TOKEN'):
        req.add_header('Authorization', 'Bearer ' + os.environ['GH_TOKEN'])
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def numbers(version):
    return tuple(int(x) for x in re.findall(r'\d+', version))


def asset(release, name):
    return next((a['browser_download_url'] for a in release['assets'] if a['name'] == name), None)


def is_quick(releases, runtime):
    """Whether the newest release has the same built-in libraries."""
    url = asset(releases[0], 'Tempo-update.json') if releases else None
    return bool(url) and get(url).get('runtime') == runtime


def splitter_is_current(releases, name):
    """Whether the newest published add-on with this file name is the one this version would build."""
    with open(os.path.join(ROOT, 'tempo', 'addons.py'), encoding='utf-8') as f:
        oldest = re.search(r"^ADDON_VERSION = '(.+)'", f.read(), re.M).group(1)
    tag = next((r['tag_name'] for r in releases if asset(r, name)), None)
    if not tag or numbers(tag) < numbers(oldest):
        return False
    return subprocess.run(['git', 'diff', '--quiet', tag, 'HEAD', '--'] + SPLITTER, cwd=ROOT).returncode == 0


def main(repo, runtime):
    releases = [r for r in get('https://api.github.com/repos/%s/releases?per_page=100' % repo)
                if not r['draft'] and not r['prerelease']]
    releases.sort(key=lambda r: numbers(r['tag_name']), reverse=True)
    with open(os.path.join(ROOT, 'packaging', 'targets.json'), encoding='utf-8') as f:
        targets = json.load(f)
    rows = [targets['available'][name] for name in targets['build']]
    print('app=' + json.dumps([r['app'] for r in rows]))
    print('splitter=' + json.dumps([r['splitter'] for r in rows
                                    if not splitter_is_current(releases, r['splitter']['asset'])]))
    print('quick=' + str(is_quick(releases, runtime)).lower())


if __name__ == '__main__':
    main(*sys.argv[1:])
