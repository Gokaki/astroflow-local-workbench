"""Import every retained module while forbidding child processes and sockets."""
import importlib
import json
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
# Load scientific dependencies before auditing project modules.
import numpy, astropy, scipy, PIL, astropy_healpix, requests


def deny(*args, **kwargs):
    raise RuntimeError('Process and socket actions are blocked during the import audit')


def snapshot():
    import hashlib
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in ROOT.rglob('*') if p.is_file() and '.git' not in p.parts}

before = snapshot()
passed, failed = [], []
with patch.object(subprocess, 'Popen', deny), patch.object(socket.socket, 'connect', deny), patch.object(socket.socket, 'bind', deny):
    for source in sorted((ROOT / 'app').glob('*.py')):
        try:
            importlib.import_module(source.stem)
            passed.append(source.stem)
        except Exception as error:
            failed.append({'module': source.stem, 'error': str(error)})
result = {'passed': len(passed), 'failed': failed, 'repository_unchanged': before == snapshot()}
print(json.dumps(result, indent=2))
raise SystemExit(bool(failed) or not result['repository_unchanged'])
