"""The agent skills (.agents/skills) and the agent instructions (AGENTS.md) describe the repository as it is.

* Every skill is a directory with a `SKILL.md` whose front matter has `name` (the directory's name) and a
  `description`; `.agents/skills/README.md` lists each skill once, and nothing else.
* Every `./x COMMAND` that a skill, AGENTS.md or CONTRIBUTING.md names is a command `./x help` lists.
* `.claude/skills` and `AGENTS.md` are the links other tools follow.

The paths and names the skills mention are checked with the other docs (tests/unit/test_docs_drift.py).
"""

import os
import re
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILLS = os.path.join(REPO, ".agents", "skills")
X_COMMAND = re.compile(r"(?<![\w/])\./x ([a-z][a-z-]*)")


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def skill_names() -> list[str]:
    return sorted(d for d in os.listdir(SKILLS) if os.path.isdir(os.path.join(SKILLS, d)))


class AgentSkills(unittest.TestCase):
    def test_front_matter(self):
        names = skill_names()
        self.assertIn("charmi", names)
        for name in names:
            with self.subTest(skill=name):
                text = read(os.path.join(SKILLS, name, "SKILL.md"))
                self.assertTrue(text.startswith("---\n"), "a skill starts with YAML front matter")
                head = text.split("---\n")[1]
                self.assertRegex(head, rf"(?m)^name: {re.escape(name)}$")
                description = re.search(r"(?ms)^description: (.*?)(?=^\w+:|\Z)", head)
                self.assertIsNotNone(description, "a skill says when to use it")
                words = " ".join(description.group(1).replace(">-", "").split())
                self.assertGreater(len(words), 60, "the description names the moment to load the skill")
                self.assertLess(len(words), 1024, "agents read every description: keep it short")

    def test_index_lists_every_skill(self):
        index = read(os.path.join(SKILLS, "README.md"))
        listed = re.findall(r"\]\(([\w-]+)/SKILL\.md\)", index)
        self.assertEqual(sorted(listed), skill_names(), ".agents/skills/README.md lists each skill once")

    def test_links_for_other_tools(self):
        self.assertEqual(os.readlink(os.path.join(REPO, ".claude", "skills")), "../.agents/skills")
        self.assertEqual(os.readlink(os.path.join(REPO, "AGENTS.md")), "CLAUDE.md")

    def test_x_commands_exist(self):
        out = subprocess.run([os.path.join(REPO, "x"), "help"], cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        known = set(re.findall(r"(?m)^\s+\./x ([a-z][a-z-]*)", out.stdout)) | {"help"}
        self.assertGreater(len(known), 20)
        files = [os.path.join(SKILLS, name, "SKILL.md") for name in skill_names()]
        files += [os.path.join(SKILLS, "README.md"), os.path.join(REPO, "CLAUDE.md"),
                  os.path.join(REPO, "CONTRIBUTING.md"), os.path.join(REPO, "README.md")]
        for path in files:
            for command in sorted(set(X_COMMAND.findall(read(path)))):
                with self.subTest(file=os.path.relpath(path, REPO), command=command):
                    self.assertIn(command, known, f"`./x {command}` is not a command (`./x help`)")


if __name__ == "__main__":
    unittest.main()
