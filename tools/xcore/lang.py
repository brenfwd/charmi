"""The language table: what each source language looks like to the navigation commands (outline, at, grep, sym, find,
changed, map).  The core knows Python and Markdown; a plugin adds its own with `x.language(Language(...))`
(Charmi: `.charmi` declarations).  Handlers given as `"pkg.mod:func"` strings are imported when first used."""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable


class Language:
    """One language.

    - `extensions`: file suffixes (`.py`).
    - `decl` / `consts`: line regexes with a named group `indent` and `name` (or `tname`); `consts` matches plain
      constants, outlined only when asked for.  `markdown=True`: the outline is the headings (CommonMark fences).
    - `definitions`: keywords that define a name (`def`, `class`): `sym NAME` greps `\\b(kw) +NAME\\b`.
    - `default=True`: the language of files with an unknown extension.
    - `describe(name, paths) -> int`: prints the signature and doc of NAME's definitions (`find`); `body_signatures(
      root, path, lines, entry)`: prints what a body references (`sym --sigs`).  Both optional.
    """

    def __init__(self, name: str, extensions: tuple[str, ...], *, decl: re.Pattern | None = None,
                 consts: re.Pattern | None = None, markdown: bool = False, definitions: tuple[str, ...] = (),
                 default: bool = False, describe: Callable | str | None = None,
                 body_signatures: Callable | str | None = None):
        self.name = name
        self.extensions = tuple(extensions)
        self.decl = decl
        self.consts = consts
        self.markdown = markdown
        self.definitions = tuple(definitions)
        self.default = default
        self._describe = describe
        self._body_signatures = body_signatures

    @property
    def is_source(self) -> bool:
        """Has declarations (a code language, not Markdown): searched by `sym`, `uses` and `find` by default."""
        return self.decl is not None

    @property
    def describe(self) -> Callable | None:
        return _resolve(self._describe)

    @property
    def body_signatures(self) -> Callable | None:
        return _resolve(self._body_signatures)


def _resolve(handler: Callable | str | None) -> Callable | None:
    if isinstance(handler, str):
        module, _, func = handler.partition(":")
        return getattr(importlib.import_module(module), func)
    return handler


PY_DECL = re.compile(r"^(?P<indent> *)(?:async )?(?:def|class) (?P<name>\w+)")
PYTHON = Language("python", (".py",), decl=PY_DECL, definitions=("def", "class"))
MARKDOWN = Language("markdown", (".md", ".markdown"), markdown=True)

TABLE: list[Language] = [PYTHON, MARKDOWN]


def register(language: Language) -> None:
    """Add `language` before the others (a plugin's language is searched first); one of the same name is replaced."""
    TABLE[:] = [language] + [lang for lang in TABLE if lang.name != language.name]


def for_path(path: str) -> Language | None:
    """The language of `path` by its suffix, else the default one (None when no language is the default)."""
    for lang in TABLE:
        if path.endswith(lang.extensions):
            return lang
    return next((lang for lang in TABLE if lang.default), None)


def source_languages() -> list[Language]:
    return [lang for lang in TABLE if lang.is_source]


def source_globs() -> tuple[str, ...]:
    return tuple("*" + ext for lang in source_languages() for ext in lang.extensions)


def source_extensions() -> tuple[str, ...]:
    return tuple(ext for lang in source_languages() for ext in lang.extensions)


def entry_extensions() -> tuple[str, ...]:
    """Suffixes of the files whose declarations or headings can be outlined (hits show the one they are in)."""
    return tuple(ext for lang in TABLE for ext in lang.extensions)


def definition_keywords() -> str:
    return "|".join(kw for lang in source_languages() for kw in lang.definitions)
