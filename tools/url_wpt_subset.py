#!/usr/bin/env python3
"""Writes tests/run/url_wpt_data/urltestdata.tsv, the subset of WPT's url/resources/urltestdata.json that std.url's
differential test (tests/run/url_wpt.charmi) checks.

    curl -sSfLo /tmp/wpt/urltestdata.json \\
        https://raw.githubusercontent.com/web-platform-tests/wpt/master/url/resources/urltestdata.json
    uv run python tools/url_wpt_subset.py /tmp/wpt/urltestdata.json COMMIT

Kept: every case whose input, base and expected parts are ASCII and that names no `xn--` label, but a case that\nparses a host whose percent-encoded bytes decode to non-ASCII (IDNA maps `%C2%AD`, a soft hyphen, away).  Dropped: the rest,
because std.url does no IDNA (UTS 46) mapping (a non-ASCII domain is `UrlError.NonAsciiDomain`) and keeps an ASCII
`xn--` label as written without checking its Punycode.  A case with `relativeTo` is checked with its null base only.

One case per line, tab-separated: input, base (empty for none), then either `FAIL` or href, protocol, username,
password, host, hostname, port, pathname, search, hash.  A tab, newline, CR, backslash or other control byte in a
field is written `\\t`, `\\n`, `\\r`, `\\\\`, `\\xHH`.  WPT is under the 3-Clause BSD License (LICENSE.md beside it).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "run", "url_wpt_data", "urltestdata.tsv")
PARTS = ["href", "protocol", "username", "password", "host", "hostname", "port", "pathname", "search", "hash"]


def escape(s: str) -> str:
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\x{ord(ch):02X}")
        else:
            out.append(ch)
    return "".join(out)


def host_is_non_ascii(text: str) -> bool:
    """Whether the authority of ``text`` percent-decodes to non-ASCII bytes (a domain IDNA would map)."""
    start = text.find("//")
    if start < 0:
        return False
    authority = re.split(r"[/?#\\\\]", text[start + 2 :], maxsplit=1)[0].rsplit("@", 1)[-1]
    return any(b >= 0x80 for b in urllib.parse.unquote_to_bytes(authority))


def kept(case: dict) -> bool:
    text = json.dumps(case, ensure_ascii=False)
    ascii_only = all(ord(ch) < 0x80 for ch in text) and "xn--" not in text.lower()
    return ascii_only and (case.get("failure") or not host_is_non_ascii(case["input"]))


def line(case: dict) -> str:
    base = "" if case.get("base") is None else escape(case["base"])
    fields = [escape(case["input"]), base]
    fields += ["FAIL"] if case.get("failure") else [escape(case[p]) for p in PARTS]
    return "\t".join(fields)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        cases = [c for c in json.load(f) if isinstance(c, dict)]
    keep = [c for c in cases if kept(c)]
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# WPT url/resources/urltestdata.json at web-platform-tests/wpt {argv[2]}: {len(keep)} of {len(cases)}\n")
        f.write("# cases (tools/url_wpt_subset.py says which and why).  3-Clause BSD License: LICENSE.md here.\n")
        for c in keep:
            f.write(line(c) + "\n")
    print(f"{len(keep)} of {len(cases)} cases -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
