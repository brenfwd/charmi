"""The Charmi language for the core's language table (xcore.lang): its declarations, definition keywords, and the
language-server printers behind `find` and `sym --sigs`."""

from __future__ import annotations

import re

from xcore import lang

TYPE_KINDS = "struct|enum|union|interface|distinct"
CHARMI_DECL = re.compile(
    r"^(?P<indent> *)(?:pub )?(?:mut )?(?:unsafe )?(?:extern )?(?:comptime )?"
    rf"(?:(?P<kw>fn|macro|test|bench) *(?P<name>[A-Za-z_]\w*|\"[^\"]*\")?"
    rf"|const (?P<tname>[A-Za-z_]\w*)(?:\([^)]*\))? *= *(?:{TYPE_KINDS})\b)"
)
CHARMI_CONST = re.compile(r"^(?P<indent> *)(?:pub )?const (?P<name>[A-Za-z_]\w*)")

CHARMI = lang.Language("charmi", (".charmi",), decl=CHARMI_DECL, consts=CHARMI_CONST, definitions=("fn", "macro", "const"),
                       default=True, describe="xcli.code:describe_definitions",
                       body_signatures="xcli.code:print_signatures")
