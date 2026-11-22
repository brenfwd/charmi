# The trunk's name from tools/TRUNK (POSIX sh; source with `. "$S/trunk.sh"`, S = tools/coord).  Sets TRUNK and
# ORIGIN_TRUNK; tools/trunk.py is the Python side.
TRUNK=$(cat "$S/../TRUNK")
ORIGIN_TRUNK=origin/$TRUNK
