"""bin/omatrade as a module, on state and configuration of its own: nothing a
test does reaches the watchlist or caches of whoever runs it."""

import atexit
import importlib.machinery
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "omatrade"
HOME = Path(tempfile.mkdtemp(prefix="omatrade-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
# What other programs a test runs should see: a version manager's node finds
# its settings through these too.
OUTER_ENV = dict(os.environ)
os.environ["XDG_STATE_HOME"] = str(HOME / "state")
os.environ["XDG_CONFIG_HOME"] = str(HOME / "config")

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("omatrade", str(BIN))
spec = importlib.util.spec_from_loader("omatrade", loader)
omatrade = importlib.util.module_from_spec(spec)
loader.exec_module(omatrade)
