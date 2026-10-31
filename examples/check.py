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
* An example with `test` blocks (phase 5a, decisions D-216) is also run
  with `charmi0 test` at each of those builds: it must exit 0 and print
  exactly its `// expect-test-output:` block.

A block ends at the first line that is not a `//` comment or is another
`// expect-...:` directive.

The examples are checked ``CHARMI_EXAMPLES_JOBS`` at a time (default: the
CPU count; ``-j N`` overrides it), each example's builds in order; the
report is printed in the same fixed order whatever the parallelism.
"""

import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPILER = [sys.executable, "-m", "charmi0"]

# Extra `build` flags; each build of an example must print the expected output.
VARIANTS = [[], ["-O2"], ["-Os"], ["-g"], ["-O2", "-g"]]


def expected_output(text, directive="// expect-output:"):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == directive:
            out = []
            for rest in lines[i + 1:]:
                if not rest.startswith("//") or re.match(r"^// expect-[a-z-]+:", rest):
                    break
                out.append(rest[3:] if rest.startswith("// ") else rest[2:])
            return "\n".join(out) + "\n"
    return None


TEST_BLOCK = re.compile(r'^test\s+"', re.MULTILINE)


def check_tests(path, text):
    """`charmi0 test` of an example with `test` blocks: exit 0 and the
    `// expect-test-output:` block, at every variant."""
    want = expected_output(text, "// expect-test-output:")
    if want is None:
        return "has `test` blocks but no `// expect-test-output:` block"
    for flags in VARIANTS:
        proc = subprocess.run(COMPILER + ["test", path] + flags, cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=300)
        label = " ".join(flags) if flags else "-O0"
        if proc.returncode != 0:
            return f"[test {label}] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
        if proc.stdout != want:
            return f"[test {label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def expected_errors(text):
    return {(m.group(1), int(m.group(2)))
            for m in re.finditer(r"// expect-error: (\w+) at line (\d+)", text)}


def check_run(path):
    text = open(path).read()
    want = expected_output(text)
    if TEST_BLOCK.search(text) is not None:
        err = check_tests(path, text)
        if err is not None:
            return err
    for flags in VARIANTS:
        proc = subprocess.run(COMPILER + ["run", path] + flags, cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL,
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
        proc = subprocess.run(COMPILER + ["run"] + flags, cwd=pkg_dir, env=package_env(), capture_output=True, stdin=subprocess.DEVNULL,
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


def parallel_jobs(argv):
    """-j N, else CHARMI_EXAMPLES_JOBS, else the CPU count."""
    raw = os.environ.get("CHARMI_EXAMPLES_JOBS", "")
    if len(argv) == 2 and argv[0] == "-j":
        raw = argv[1]
    elif len(argv) != 0:
        sys.exit("usage: check.py [-j N]")
    try:
        n = int(raw)
    except ValueError:
        n = 0
    return n if n > 0 else (os.cpu_count() or 1)


def main(argv=()):
    workers = parallel_jobs(list(argv))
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
    with ThreadPoolExecutor(max_workers=workers) as pool:
        errs = [pool.submit(fn, path) for path, fn in jobs]
        for (path, fn), fut in zip(jobs, errs):
            err = fut.result()
            rel = os.path.relpath(path, ROOT)
            if err is None:
                print(f"PASS  {rel}", flush=True)
            else:
                failed += 1
                print(f"FAIL  {rel}\n{err}", flush=True)
    print(f"\n{len(jobs) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
