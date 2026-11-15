#ifndef SHIM_FREEADDRINFO_H
#define SHIM_FREEADDRINFO_H
#include "src/__support/common.h"
#include <netdb.h>

namespace LIBC_NAMESPACE {
void freeaddrinfo(struct addrinfo *res); // defined by the test
}
#endif
