// Host stand-ins for the LLVM-libc internals getaddrinfo.cpp includes, so the
// resolver's own code builds with the host C library (see test_libc_resolver.py).
#ifndef SHIM_COMMON_H
#define SHIM_COMMON_H
#define LIBC_NAMESPACE libc_under_test
#define LIBC_NAMESPACE_DECL libc_under_test
#define LLVM_LIBC_FUNCTION(type, name, args) type name##_under_test args
#endif
