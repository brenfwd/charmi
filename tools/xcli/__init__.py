"""Charmi's ./x commands: the `.xcli/plugins/charmi_x.py` plugin of the generic `x` core (tools/xcore, a pinned copy
of the xcli repository: tools/xcore/PIN)."""

import xcore

xcore.PROG = "./x"  # also when a test or tool imports these modules without the `x` core's dispatcher
