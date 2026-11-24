"""Publish one reviewed definition delta within the Pharos package."""
from __future__ import annotations

import argparse
import json
import re

from pharos.core._util import atomic_text
from pharos.platform import file_lock
from .catalog import DEFINITIONS, _load_release, release_digest


def publish(directory, version):
    """Check the entire proposed release before atomically switching the current one."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', version):
        raise ValueError('Use a version made of letters, digits, hyphens or underscores')
    path = directory / 'versions.json'
    with file_lock(directory / '.publish.lock'):
        index = json.loads(path.read_text(encoding='utf-8'))
        doc = json.loads((directory / (version + '.json')).read_text(encoding='utf-8'))
        if version in index['releases']:
            _load_release(directory, index, version, check_readers=True)
            if index['current'] != version:
                raise ValueError('Version already released. Choose a new name for the delta.')
            return version
        if doc.get('extends') != index['current']:
            raise ValueError('The proposed delta must extend the current release ' + index['current'])
        index['releases'][version] = release_digest(doc)
        index['current'] = version
        _load_release(directory, index, version, check_readers=True)
        atomic_text(path, json.dumps(index, ensure_ascii=False, indent=2) + '\n')
    return version


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['publish'])
    parser.add_argument('version', help='Name of the new JSON file in pharos/knowledge/definitions')
    args = parser.parse_args()
    try:
        print(publish(DEFINITIONS, args.version))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, str(exc) + '\n')
