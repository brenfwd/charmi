# syntax/: error tolerance (after the cutover)

The parser is complete.  After the cutover (`compiler/ROADMAP.md` area 8, item 1) it gains resilient recovery: recovery
sets from follow sets and indentation-guided brace recovery, so a tree is complete and later items parse as they
do without the error.  Precedent: matklad "Resilient LL Parsing Tutorial", tree-sitter cost-based recovery.
Verify: `syntax.corpus_test` unchanged, new fixtures for an unclosed brace or paren.  First step: list the parser's
recovery points here, then a fixture for an unclosed `{`.
