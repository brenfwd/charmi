"""Charmi language server (``python -m charmi0.lsp``); see docs/lsp.md.

Modules: ``jsonrpc`` (framing), ``documents`` (text store, UTF-16 positions),
``analysis`` (runs the compiler stages on in-memory text), ``index`` (symbol
index from AST + HIR), ``features`` (hover, definition, completion, ...),
``server`` (LSP dispatch and debounced diagnostics).
"""
