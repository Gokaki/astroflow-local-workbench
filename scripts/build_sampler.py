"""Build the retained analytic kernel locally, without vendor software."""
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
output = ROOT / '.local/native'
output.mkdir(parents=True, exist_ok=True)
suffix = '.dylib' if sys.platform == 'darwin' else '.so'
argv = shlex.split(os.environ.get('CC', 'cc')) + [
    '-std=c99', '-O3', '-fno-fast-math', '-ffp-contract=off', '-Wall', '-Wextra', '-Werror',
    '-dynamiclib' if sys.platform == 'darwin' else '-shared', '-fPIC',
    str(ROOT / 'app/native/lanczos4.c'), '-o', str(output / ('libanalytic_lanczos4' + suffix)), '-lm']
subprocess.run(argv, check=True)
print('Built .local/native/libanalytic_lanczos4' + suffix)
