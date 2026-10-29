"""Build and run every example; check outputs and expected rejections.

Usage (from the repo root):  uv run python examples/check.py

* examples/*.charmi must compile and print exactly the `// expect-output:`
  block at the end of the file -- built at -O0 (the default), -O2 and -Os,
  and with DWARF debug information (-g), every build printing the same.
* examples/rejected/*.charmi must fail to compile with exactly the
  `// expect-error: CODE at line N` errors listed in their header.
* examples/packages/*/ are packages (a directory with charmi.toml + src/,
  spec 7.6): each is run without FILE from its own directory (so it builds
  its entry module, src/main.charmi), at the same optimization levels, and
  must print the `// expect-output:` block of src/main.charmi.
"""

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPILER = [sys.executable, "-m", "charmi0"]

# Extra `build` flags; each build of an example must print the expected output.
VARIANTS = [[], ["-O2"], ["-Os"], ["-g"], ["-O2", "-g"]]


def expected_output(text):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "// expect-output:":
            out = []
            for rest in lines[i + 1:]:
                if not rest.startswith("//"):
                    break
                out.append(rest[3:] if rest.startswith("// ") else rest[2:])
            return "\n".join(out) + "\n"
    return None


def expected_errors(text):
    return {(m.group(1), int(m.group(2)))
            for m in re.finditer(r"// expect-error: (\w+) at line (\d+)", text)}


def check_run(path):
    want = expected_output(open(path).read())
    for flags in VARIANTS:
        proc = subprocess.run(COMPILER + ["run", path] + flags, cwd=ROOT, capture_output=True, text=True,
                              timeout=300)
        label = " ".join(flags) if flags else "-O0"
        if proc.returncode != 0:
            return f"[{label}] exit status {proc.returncode}\n{proc.stderr}"
        if want is not None and proc.stdout != want:
            return f"[{label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def package_env():
    """`python -m charmi0` from a package directory needs the repo on PYTHONPATH."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


def check_package(pkg_dir):
    want = expected_output(open(os.path.join(pkg_dir, "src", "main.charmi")).read())
    for flags in VARIANTS:
        proc = subprocess.run(COMPILER + ["run"] + flags, cwd=pkg_dir, env=package_env(), capture_output=True,
                              text=True, timeout=300)
        label = " ".join(flags) if flags else "-O0"
        if proc.returncode != 0:
            return f"[{label}] exit status {proc.returncode}\n{proc.stderr}"
        if proc.stderr != "":
            return f"[{label}] unexpected diagnostics\n{proc.stderr}"
        if want is not None and proc.stdout != want:
            return f"[{label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def check_rejected(path):
    want = expected_errors(open(path).read())
    proc = subprocess.run(COMPILER + ["check", path, "--error-format=short"], cwd=ROOT,
                          capture_output=True, text=True, timeout=300)
    got = {(m.group(2), int(m.group(1)))
           for m in re.finditer(r":(\d+):\d+: error\[(\w+)\]", proc.stderr)}
    if proc.returncode == 0:
        return "compiled, but it should have been rejected"
    if got != want:
        return f"expected errors {sorted(want)}, got {sorted(got)}\n{proc.stderr}"
    return None


def main():
    jobs = []
    for name in sorted(os.listdir(HERE)):
        if name.endswith(".charmi"):
            jobs.append((os.path.join(HERE, name), check_run))
    rej = os.path.join(HERE, "rejected")
    for name in sorted(os.listdir(rej)):
        if name.endswith(".charmi"):
            jobs.append((os.path.join(rej, name), check_rejected))
    pkgs = os.path.join(HERE, "packages")
    for name in sorted(os.listdir(pkgs)):
        if os.path.isfile(os.path.join(pkgs, name, "charmi.toml")):
            jobs.append((os.path.join(pkgs, name), check_package))
    failed = 0
    for path, fn in jobs:
        err = fn(path)
        rel = os.path.relpath(path, ROOT)
        if err is None:
            print(f"PASS  {rel}")
        else:
            failed += 1
            print(f"FAIL  {rel}\n{err}")
    print(f"\n{len(jobs) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
