// Tests of the resolver in third_party/patches/llvm-libc/0007-*.patch built against the host C
// library (tests/unit/test_libc_resolver.py extracts getaddrinfo.cpp from the patch and
// includes it here, so the anonymous-namespace functions are reachable).
//
//   resolver_test unit                 the wire format, RFC 6724 ordering and AI_ADDRCONFIG
//   resolver_test dns PORT NAME [46]   NAME through a DNS server at 127.0.0.1:PORT, printing
//                                      "rc N" and one address per line
#include "src/netdb/linux/getaddrinfo.cpp"

#include <arpa/inet.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

namespace LIBC_NAMESPACE {
void freeaddrinfo(struct addrinfo *res) {
  while (res != nullptr) {
    struct addrinfo *next = res->ai_next;
    delete[] res->ai_canonname;
    delete reinterpret_cast<netdb::AddrInfoNode *>(res);
    res = next;
  }
}
} // namespace LIBC_NAMESPACE

using namespace LIBC_NAMESPACE;

static int failures = 0;

#define CHECK(cond)                                                            \
  do {                                                                         \
    if (!(cond)) {                                                             \
      std::printf("FAIL line %d: %s\n", __LINE__, #cond);                      \
      ++failures;                                                              \
    }                                                                          \
  } while (0)

static Address v4(uint8_t a, uint8_t b, uint8_t c, uint8_t d) {
  Address r = {};
  r.family = AF_INET;
  r.bytes[0] = a;
  r.bytes[1] = b;
  r.bytes[2] = c;
  r.bytes[3] = d;
  return r;
}

static Address v6(const char *text) {
  Address r = {};
  r.family = AF_INET6;
  CHECK(parse_ipv6(text, std::strlen(text), r.bytes, r.scope_id));
  return r;
}

// A destination with its source, as sort_destinations would find them.
static Candidate candidate(const Address &dest, const Address &source) {
  Candidate c = {};
  to_ipv6(dest, c.dest);
  to_ipv6(source, c.source);
  c.reachable = true;
  return c;
}

static void test_query_has_an_opt_record() {
  uint8_t plain[MAX_QUERY];
  uint8_t edns[MAX_QUERY];
  size_t plain_len = build_query(plain, 0x1234, "a.test", 6, DNS_TYPE_A, false);
  size_t edns_len = build_query(edns, 0x1234, "a.test", 6, DNS_TYPE_A, true);
  CHECK(plain_len == 12 + 8 + 4);
  CHECK(edns_len == plain_len + OPT_RECORD);
  CHECK(get16(plain + 10) == 0 && get16(edns + 10) == 1); // ARCOUNT
  const uint8_t *opt = edns + plain_len;
  CHECK(opt[0] == 0);                       // the root name
  CHECK(get16(opt + 1) == DNS_TYPE_OPT);    // type OPT
  CHECK(get16(opt + 3) == EDNS_UDP_SIZE);   // the class field: payload size
  CHECK(get16(opt + 9) == 0);               // no options
  // The question is the same with and without it.
  CHECK(std::memcmp(plain + 12, edns + 12, plain_len - 12) == 0);
}

// A reply to |query| with |rcode|, optional TC and one A record.
static size_t make_reply(uint8_t *reply, const uint8_t *query, size_t query_len,
                         int rcode, bool truncated, bool with_answer) {
  size_t question_end = skip_name(query, query_len, DNS_HEADER) + 4;
  std::memcpy(reply, query, question_end);
  reply[2] = static_cast<uint8_t>(0x80 | 0x01 | (truncated ? FLAG_TC : 0));
  reply[3] = static_cast<uint8_t>(0x80 | rcode);
  put16(reply + 6, with_answer ? 1 : 0);
  put16(reply + 10, 0);
  size_t at = question_end;
  if (with_answer) {
    const uint8_t rr[16] = {0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192, 0, 2, 7};
    std::memcpy(reply + at, rr, sizeof(rr));
    at += sizeof(rr);
  }
  return at;
}

static void test_answer_to_a_query_with_opt() {
  uint8_t query[MAX_QUERY];
  size_t query_len = build_query(query, 7, "a.test", 6, DNS_TYPE_A, true);
  uint8_t reply[MAX_UDP_REPLY];
  AddressList out;
  char canon[MAX_NAME + 1] = "";
  size_t n = make_reply(reply, query, query_len, 0, false, true);
  CHECK(parse_answer(reply, n, query, query_len, out, canon) == Answer::FOUND);
  CHECK(out.count == 1 && out.items[0].bytes[0] == 192 && out.items[0].bytes[3] == 7);
}

static void test_formerr_to_opt_asks_again_without_it() {
  uint8_t with_opt[MAX_QUERY];
  uint8_t without[MAX_QUERY];
  size_t with_len = build_query(with_opt, 7, "a.test", 6, DNS_TYPE_A, true);
  size_t without_len = build_query(without, 7, "a.test", 6, DNS_TYPE_A, false);
  uint8_t reply[MAX_UDP_REPLY];
  AddressList out;
  char canon[MAX_NAME + 1] = "";
  size_t n = make_reply(reply, with_opt, with_len, RCODE_FORMERR, false, false);
  CHECK(parse_answer(reply, n, with_opt, with_len, out, canon) == Answer::NO_EDNS);
  n = make_reply(reply, with_opt, with_len, RCODE_NOTIMP, false, false);
  CHECK(parse_answer(reply, n, with_opt, with_len, out, canon) == Answer::NO_EDNS);
  // A FORMERR to a query without OPT is an ordinary failure.
  n = make_reply(reply, without, without_len, RCODE_FORMERR, false, false);
  CHECK(parse_answer(reply, n, without, without_len, out, canon) == Answer::FAILED);
}

static void test_policy_table() {
  uint8_t a[16];
  to_ipv6(v4(10, 0, 0, 1), a);
  CHECK(policy_of(a).precedence == 35 && policy_of(a).label == 4);
  to_ipv6(v6("::1"), a);
  CHECK(policy_of(a).precedence == 50 && policy_of(a).label == 0);
  to_ipv6(v6("2002:c633:6401::1"), a);
  CHECK(policy_of(a).precedence == 30 && policy_of(a).label == 2);
  to_ipv6(v6("2001::1"), a);
  CHECK(policy_of(a).precedence == 5 && policy_of(a).label == 5);
  to_ipv6(v6("fd00::1"), a);
  CHECK(policy_of(a).precedence == 3 && policy_of(a).label == 13);
  to_ipv6(v6("2001:db8::1"), a);
  CHECK(policy_of(a).precedence == 40 && policy_of(a).label == 1);
  to_ipv6(v6("fe80::1"), a);
  CHECK(address_scope(a) == SCOPE_LINK);
  to_ipv6(v6("fec0::1"), a);
  CHECK(address_scope(a) == SCOPE_SITE);
  to_ipv6(v4(169, 254, 1, 1), a);
  CHECK(address_scope(a) == SCOPE_LINK);
  to_ipv6(v4(192, 168, 1, 1), a);
  CHECK(address_scope(a) == SCOPE_GLOBAL);
}

// RFC 6724 section 10.2's examples.
static void test_rfc_examples() {
  Candidate native6 = candidate(v6("2001:db8:1::1"), v6("2001:db8:1::2"));
  Candidate native4 = candidate(v4(198, 51, 100, 121), v4(192, 0, 2, 1));
  CHECK(prefer(native6, native4) && !prefer(native4, native6)); // rule 6
  Candidate link6 = candidate(v6("fe80::1"), v6("fe80::2"));
  Candidate link_vs4 = candidate(v4(198, 51, 100, 121), v4(198, 51, 100, 117));
  CHECK(prefer(link6, link_vs4)); // rule 6: precedence 40 over 35
  // Rule 1: a destination with no source address goes last.
  Candidate none = candidate(v6("2001:db8:1::1"), v6("2001:db8:1::2"));
  none.reachable = false;
  CHECK(prefer(native4, none) && !prefer(none, native4));
  // Rule 2: a source of another scope loses.
  Candidate scope_mismatch = candidate(v6("fe80::1"), v6("2001:db8::2"));
  Candidate scope_match = candidate(v6("2001:db8:2::1"), v6("2001:db8::2"));
  CHECK(prefer(scope_match, scope_mismatch) && !prefer(scope_mismatch, scope_match));
  // Rule 5: a 6to4 destination reached from a native source loses.
  Candidate tunnel = candidate(v6("2002:c633:6401::1"), v6("2001:db8:1::2"));
  Candidate label_match = candidate(v6("2001:db8:1::1"), v6("2001:db8:1::2"));
  CHECK(prefer(label_match, tunnel) && !prefer(tunnel, label_match));
  // Rule 6: loopback before the IPv4 loopback.
  Candidate lo6 = candidate(v6("::1"), v6("::1"));
  Candidate lo4 = candidate(v4(127, 0, 0, 1), v4(127, 0, 0, 1));
  CHECK(prefer(lo6, lo4) && !prefer(lo4, lo6));
  // Rule 9: the longer common prefix with the source wins.
  Candidate near_ = candidate(v6("2001:db8:1::1"), v6("2001:db8:1::99"));
  Candidate far_ = candidate(v6("2001:db8:2::1"), v6("2001:db8:1::99"));
  CHECK(prefer(near_, far_) && !prefer(far_, near_));
  // Rule 10: equal candidates keep their order.
  CHECK(!prefer(near_, near_));
}

static void test_addrconfig() {
  AddressList list;
  list.add(AF_INET, v4(1, 2, 3, 4).bytes);
  list.add(AF_INET, v4(127, 0, 0, 1).bytes);
  list.add(AF_INET6, v6("::1").bytes);
  list.add(AF_INET6, v6("2001:db8::1").bytes);
  AddressList only6 = list;
  apply_addrconfig(only6, false, true);
  CHECK(only6.count == 3 && only6.items[0].family == AF_INET &&
        only6.items[0].bytes[0] == 127 && only6.items[2].family == AF_INET6);
  AddressList only4 = list;
  apply_addrconfig(only4, true, false);
  CHECK(only4.count == 3 && only4.items[0].bytes[0] == 1 && only4.items[2].family == AF_INET6 &&
        only4.items[2].bytes[15] == 1);
  AddressList neither = list;
  apply_addrconfig(neither, false, false);
  CHECK(neither.count == 2); // the two loopback addresses
  AddressList both = list;
  apply_addrconfig(both, true, true);
  CHECK(both.count == 4);
}

// The kernel's answer for loopback, whatever the network: a route exists
// and the source address is the loopback itself.
static void test_sort_loopback() {
  AddressList list;
  list.add(AF_INET, v4(127, 0, 0, 1).bytes);
  uint8_t source[16];
  CHECK(source_for(list.items[0], source));
  uint8_t mapped[16];
  to_ipv6(v4(127, 0, 0, 1), mapped);
  CHECK(std::memcmp(source, mapped, 16) == 0);
  sort_destinations(list);
  CHECK(list.count == 1);
}

static void print_addresses(const AddressList &out) {
  for (size_t i = 0; i < out.count; ++i) {
    char text[64];
    const Address &a = out.items[i];
    inet_ntop(a.family, a.bytes, text, sizeof(text));
    std::printf("%s\n", text);
  }
}

static int dns(uint16_t port, const char *name, const char *families) {
  ResolverConfig cfg;
  cfg.servers[0] = v4(127, 0, 0, 1);
  cfg.server_count = 1;
  cfg.port = port;
  cfg.attempts = 1;
  cfg.timeout_s = 5; // only a guard against a hung test; the server answers at once
  AddressList out;
  char canon[MAX_NAME + 1] = "";
  bool want4 = std::strchr(families, '4') != nullptr;
  bool want6 = std::strchr(families, '6') != nullptr;
  int rc = lookup_dns_with(cfg, name, std::strlen(name), want4, want6, out, canon);
  std::printf("rc %s\n", rc == 0 ? "0" : rc == EAI_NONAME ? "NONAME" : rc == EAI_AGAIN ? "AGAIN" : "OTHER");
  print_addresses(out);
  return 0;
}

int main(int argc, char **argv) {
  if (argc >= 4 && std::strcmp(argv[1], "dns") == 0)
    return dns(static_cast<uint16_t>(std::atoi(argv[2])), argv[3], argc > 4 ? argv[4] : "4");
  test_query_has_an_opt_record();
  test_answer_to_a_query_with_opt();
  test_formerr_to_opt_asks_again_without_it();
  test_policy_table();
  test_rfc_examples();
  test_addrconfig();
  test_sort_loopback();
  std::printf(failures == 0 ? "ok\n" : "%d failures\n", failures);
  return failures == 0 ? 0 : 1;
}
