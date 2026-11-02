/* Bound into src/crect.charmi by `charmi0 bindgen` without `--pub`
   (`pub(package)`, used by the package's own modules); tests/unit/
   test_bindgen.py checks it is up to date (phase 6b, decisions D-340). */
#include <stdint.h>

struct rect {
    int32_t w, h;
};

int32_t rect_area(struct rect r);
