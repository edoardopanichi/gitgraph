"""Runs the JavaScript layout tests when Node.js is available."""

import glob
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_layout_js():
    # explicit files: newer Node versions no longer accept a directory here
    files = sorted(glob.glob(os.path.join(HERE, "js", "*.test.js")))
    assert files
    out = subprocess.run(["node", "--test"] + files, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, timeout=300)
    assert out.returncode == 0, out.stdout.decode("utf-8", "replace")[-4000:]
