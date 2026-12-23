"""Release tooling: select CPython 3.12 binaries on PyPI, never build on a user's PC."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import re
import sys
from urllib.request import urlopen

from pip._vendor.packaging.tags import compatible_tags, cpython_tags, mac_platforms
from pip._vendor.packaging.utils import parse_wheel_filename

here = Path(__file__).resolve().parent


def lookup(pair):
    name, version = pair
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as res:
        return [u for u in json.load(res)["urls"] if not u['yanked']]


def generate(target, constraints, pool):
    platforms = (["win_amd64"] if target == "windows" else
                 list(mac_platforms(version=(13, 0), arch=target)))
    tags = list(cpython_tags((3, 12), ["cp312"], platforms))
    tags.extend(compatible_tags((3, 12), "cp312", platforms))
    rank = {tag: i for i, tag in enumerate(tags)}
    packages = [tuple(re.sub(r'\[.*?\]', '', line).split('=='))
                for line in constraints.read_text().splitlines() if line and not line.startswith('#')]
    entries = []
    for pair, urls in zip(packages, pool.map(lookup, packages)):
        choices = []
        for item in urls:
            if item['filename'].endswith('.whl'):
                wheel_tags = parse_wheel_filename(item['filename'])[-1]
                matches = [rank[t] for t in wheel_tags if t in rank]
                if matches:
                    choices.append((min(matches), item))
            elif pair[0].replace('_', '-') == 'proxy-tools' and item['filename'] == 'proxy_tools-0.1.0.tar.gz':
                # This release contains a single pure Python module. See bootstrap.py.
                choices.append((len(rank), item))
        if not choices:
            print('No binary', target, pair, flush=True)
            continue
        item = min(choices, key=lambda c: c[0])[1]
        assert item["url"].startswith("https://files.pythonhosted.org/packages/")
        entries.append([item['url'].split('/packages/')[1], item["size"], item['digests']['sha256']])
    print(target, len(entries), round(sum(e[1] for e in entries) / 1048576, 1), flush=True)
    if len(entries) == len(packages):
        (here / (target + '.json')).write_text('[\n' + ',\n'.join(map(json.dumps, entries)) + '\n]\n')
    else:
        raise RuntimeError("Missing wheels")


if __name__ == '__main__':
    with ThreadPoolExecutor(8) as executor:
        for target in sys.argv[1:] or ("windows", "arm64", "x86_64"):
            generate(target, here.parent / ("windows/constraints.txt" if target == "windows"
                     else f"macos/constraints-{target}.txt"), executor)
