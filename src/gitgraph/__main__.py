"""``python -m gitgraph``."""

import os
import sys

# -m puts the current folder (often the repository) first on sys.path: a json.py or
# secrets.py there must never be imported in place of the standard module
_here = os.path.abspath(os.getcwd())
sys.path[:] = [p for p in sys.path if p not in ("", ".") and os.path.abspath(p) != _here]

from gitgraph.cli import main  # noqa: E402

sys.exit(main())
