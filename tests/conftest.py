"""Point mithrandir at a throwaway data/state dir before it's imported anywhere.

config.py reads these env vars at import time, and pytest imports conftest before
any test module, so setting them here isolates the whole session from the real
~/.local/share/mithrandir store.
"""

import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="mithrandir-test-")
os.environ["MITHRANDIR_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["MITHRANDIR_STATE_DIR"] = os.path.join(_TMP, "state")
os.environ.setdefault("MITHRANDIR_TRANSCRIPT_ROOT", os.path.join(_TMP, "transcripts"))
