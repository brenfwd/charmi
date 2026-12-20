# Agent skills

Task-specific instructions for coding agents that work in this repository or write Charmi code.
[AGENTS.md](../../AGENTS.md) holds the rules that apply to every task here; a skill is the procedure for one kind
of task, loaded only when the task calls for it.  Each skill is a directory with a `SKILL.md`: YAML front matter
(`name`, and a `description` that says when to use it) followed by the instructions.

| Skill | Load it when you |
|---|---|
| [charmi](charmi/SKILL.md) | write, read, review or debug Charmi code: the language itself (a link to [skills/charmi](../../skills/charmi/SKILL.md)) |
| [charmi-nav](charmi-nav/SKILL.md) | need to find code, a declaration or a doc section here without reading whole files |
| [charmi-inner-loop](charmi-inner-loop/SKILL.md) | edit, type-check, build or test the compiler, std, the tests or the examples |
| [charmi-language-feature](charmi-language-feature/SKILL.md) | design or change syntax, semantics, a diagnostic, a lint or a user-facing std API |
| [charmi-docs](charmi-docs/SKILL.md) | change documentation or examples, or behaviour that they describe |
| [charmi-seed](charmi-seed/SKILL.md) | see "stage 1 cannot compile charmc/ or std/", or must refresh the bootstrap seed |
| [charmi-tla](charmi-tla/SKILL.md) | change concurrent code in std.sync, the fiber scheduler or another multi-step protocol |

Agents that work on Charmi code can also call the `charmi code` verbs (find, refs, hover, members, diag, fix, rename, ...)
as Model Context Protocol tools: register `charmi code mcp` with the harness ([docs/tooling.md](../../docs/tooling.md)).

## Using them

- **Claude Code** finds them by itself: `.claude/skills` is a link to this directory.
- **Other agents** (Codex, Cursor, Gemini CLI, and any tool that reads `AGENTS.md`): AGENTS.md names the skills,
  so an agent that follows it reads the `SKILL.md` it needs.  A tool with its own skills directory can be pointed
  at this one with a link, as `.claude/skills` is.
- **In your own Charmi project** only the `charmi` skill matters: one directory, `skills/charmi`.  Copy it
  where your agent looks for skills, or reference it from your project's `AGENTS.md`:

  ```sh
  mkdir -p .claude/skills
  cp -r /path/to/charmi/skills/charmi .claude/skills/charmi
  ```

## Changing them

- One job per skill, and a `description` that names the moment to load it: an agent decides from that sentence
  alone.
- Every command in a skill must run as written, and every path must exist: `tests/unit/test_agent_skills.py`
  checks the front matter, this table and the `./x` commands, and `tests/unit/test_docs_drift.py` the paths, std
  names and diagnostic codes the skills mention.
- Say what to do now.  History, reasons that no longer apply and notes to particular people do not belong here.
- `charmi` is a link to `skills/charmi` (its SKILL.md and references); edit those files (skill `charmi-docs` says how
  they are tested).
