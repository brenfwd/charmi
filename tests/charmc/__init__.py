"""The charmc tests: every temp file of the test process and its children lands in a per-run dir, never /tmp."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from tests import compiler as _compiler  # noqa: E402

_compiler.use_private_tmp("charmc-tmp-")
