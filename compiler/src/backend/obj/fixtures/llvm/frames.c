/* Compiled by clang into the objects beside it; see backend.obj.llvm_test. */
static _Thread_local int depth;
int leaf(int x);

__attribute__((noinline)) int leaf(int x) {
    volatile char buffer[64];
    buffer[x & 63] = (char)x;
    return buffer[0] + depth;
}

int caller(int x) {
    depth += 1;
    return leaf(x) + leaf(x + 1);
}
