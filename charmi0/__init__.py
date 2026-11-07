"""charmi0: the Charmi bootstrap compiler."""

import sys

# comptime_int is exact at any size (D-025): lift Python 3.12's 4300-digit
# limit on int(text) and str(int), which made a longer literal an I001
# (decisions D-601).  Every entry point imports this package first.
sys.set_int_max_str_digits(0)
