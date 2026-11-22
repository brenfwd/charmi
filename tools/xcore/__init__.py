"""xcli: a small, fast, project-aware command line for humans and agents (`x`).

The core is standard-library Python with no third-party dependencies; a project adds its commands with plugins in
`.xcli/plugins/` (docs/plugins.md).  `PROG` is how help and error messages name the command: `x`, or the project's
`prog` from `.xcli/config.toml` (Charmi: `./x`).
"""

__version__ = "0.1.0"

PROG = "x"
PROJECT = None  # the xcore.project.Project of this run, once found
