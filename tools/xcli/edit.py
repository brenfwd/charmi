"""./x sub: the core's checked literal replacement (tools/xcore/edit.py), under its old name: `xcli.edit` is
`xcore.edit`, so `./x py`, the tests and their mocks see one module."""

import sys

from xcore import edit

sys.modules[__name__] = edit
