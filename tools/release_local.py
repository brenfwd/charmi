"""Run one job of .github/workflows/release.yml on this machine, step by step, as the GitHub runner would.

    uv run --group libcbuild python tools/release_local.py --work DIR --job vendored --matrix os=linux
    uv run --group libcbuild python tools/release_local.py --work DIR --job build --matrix target=x86_64-linux

The workflow file is the script: every `run:` step runs as written (bash -eo pipefail, or its `shell:`), with the
workflow's, the job's and the step's `env:`, its `${{ }}` expressions and `if:` conditions evaluated, and
GITHUB_ENV / GITHUB_PATH / GITHUB_OUTPUT carried between steps.  The actions it `uses:` are emulated:

    actions/checkout             DIR/repo, cloned from --repo (default: this repository) at --ref (default HEAD)
    astral-sh/setup-uv           the uv on PATH
    mlugg/setup-zig              zig ZIG_VERSION from ziglang.org into DIR/tools
    bytecodealliance/.../wasmtime  wasmtime WASMTIME_VERSION from its GitHub release into DIR/tools
    actions/cache                a restore is a hit when its first path exists (DIR/home persists across runs)
    actions/upload-artifact      copies into DIR/artifacts/NAME
    actions/download-artifact    copies DIR/artifacts/PATTERN (another machine's artifacts are copied there by hand)

HOME is DIR/home (an empty runner home; the caches live there), RUNNER_TEMP is DIR/temp.  The `plan` job's outputs
(sha, the build matrix) are computed by running the plan job first.  --from N / --to N run a slice of the steps
(numbered as printed), for resuming a job whose environment files are already in DIR.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from collections.abc import Mapping

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = ".github/workflows/release.yml"
EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
CONTEXT_PATH = re.compile(r"[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)+|\b(?:true|false)\b")
DEFAULT_SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]
# Host cgroup harness knobs under CHARMI_* that are not build settings and must survive env scrubbing (e.g. a caller
# already running release_local.py inside its own memory-capped systemd scope).
PASSTHROUGH_ENV = frozenset({"CHARMI_X_NO_SLICE"})
# A setup action's tool version: `0.14.1`, `v30.0.2`, `0.15.0-dev.1+abc`.
TOOL_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]*")
# The sha256 of every tool tarball, from the upstream release (see the file's header).
PINS = os.path.join(ROOT, "tools", "release_local_pins.toml")


def pinned_sha256(tool: str, version: str, host: str) -> str:
    """The pinned sha256 of TOOL VERSION's tarball for HOST (`x86_64-linux`); exits when there is none."""
    with open(PINS, "rb") as f:
        pins = tomllib.load(f)
    want = pins.get(tool, {}).get(version, {}).get(host, "")
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise SystemExit(f"release_local: no sha256 pin for {tool} {version} on {host} in {PINS}: add the upstream "
                         "release's published checksum")
    return want


def check_sha256(path: str, want: str) -> None:
    """Exits unless the file PATH hashes to WANT."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != want:
        raise SystemExit(f"release_local: {path} has sha256 {h.hexdigest()}, the pin is {want}: refusing to unpack it")


def unpack_stripped(tarball: str, dest: str) -> None:
    """Unpacks `tarball` into `dest` without its top directory (`tar --strip-components=1`), with the `data`
    filter: no member outside `dest`, no absolute or device member, no link leading out."""
    with tarfile.open(tarball) as t:
        members = []
        for m in t.getmembers():
            parts = m.name.split("/", 1)
            if len(parts) < 2 or parts[1] == "":
                continue
            m.name = parts[1]
            members.append(m)
        t.extractall(dest, members=members, filter="data")


def arch() -> str:
    """The runner.arch spelling of this machine."""
    return {"x86_64": "X64", "amd64": "X64", "aarch64": "ARM64", "arm64": "ARM64"}[platform.machine().lower()]


def runner_os() -> str:
    return "macOS" if sys.platform == "darwin" else "Linux"


def github_token() -> str:
    """`github.token`: $GH_TOKEN, else `gh auth token` (a step sees it only where the workflow passes it on)."""
    if os.environ.get("GH_TOKEN"):
        return os.environ["GH_TOKEN"]
    gh = shutil.which("gh")
    return subprocess.run([gh, "auth", "token"], capture_output=True, text=True).stdout.strip() if gh else ""


class Runner:
    def __init__(self, work: str, repo: str, ref: str, inputs: dict[str, str]):
        self.work = os.path.abspath(work)
        self.repo_src, self.ref, self.inputs = repo, ref, inputs
        self.checkout = os.path.join(self.work, "repo")
        self.home = os.path.join(self.work, "home")
        self.temp = os.path.join(self.work, "temp")
        self.tools = os.path.join(self.work, "tools")
        self.artifacts = os.path.join(self.work, "artifacts")
        for d in (self.home, self.temp, self.tools, self.artifacts):
            os.makedirs(d, exist_ok=True)

    # ---- expressions ----------------------------------------------------------------------------------------------

    def lookup(self, path: str, ctx: dict) -> object:
        if path in ("true", "false"):
            return path == "true"
        value: object = ctx
        for part in path.split("."):
            value = value.get(part, "") if isinstance(value, dict) else ""
        return value

    def evaluate(self, expr: str, ctx: dict) -> object:
        """GitHub's expression subset this workflow uses: context paths, string literals, ==, !=, ||, &&, !."""
        if re.fullmatch(r"hashFiles\(.*\)", expr):
            return "local"
        literals: list[str] = []

        def keep(m: re.Match) -> str:
            literals.append(m.group(1))
            return f"__lit{len(literals) - 1}__"

        py = re.sub(r"'([^']*)'", keep, expr)
        values: dict[str, object] = {}

        def name(m: re.Match) -> str:
            values[f"__v{len(values)}__"] = self.lookup(m.group(0), ctx)
            return f"__v{len(values) - 1}__"

        py = CONTEXT_PATH.sub(name, py)
        if re.fullmatch(r"fromJSON\((__v\d+__)\)", py):
            return json.loads(str(values[py[len("fromJSON("):-1]]))
        py = py.replace("||", " or ").replace("&&", " and ").replace("!=", " __ne__ ").replace("!", " not ")
        py = py.replace(" __ne__ ", " != ")
        for i, lit in enumerate(literals):
            values[f"__lit{i}__"] = lit
        if re.search(r"[^\w\s=!<>()]", py.replace("__", "")):
            raise SystemExit(f"release_local: unsupported expression: {expr}")
        result = eval(py, {"__builtins__": {}}, values)  # noqa: S307 -- names and literals only, checked above
        # GitHub's `a || b` yields the first truthy operand, as Python's `or` does.
        return result

    def substitute(self, text: str, ctx: dict) -> str:
        def one(m: re.Match) -> str:
            v = self.evaluate(m.group(1), ctx)
            return ("true" if v else "false") if isinstance(v, bool) else str(v)
        return EXPR.sub(one, text)

    def condition(self, cond: object, ctx: dict) -> bool:
        if cond is None:
            return True
        text = str(cond)
        m = EXPR.fullmatch(text.strip())
        return bool(self.evaluate(m.group(1) if m else text, ctx))

    # ---- environment files ----------------------------------------------------------------------------------------

    def env_file(self, job_id: str, kind: str) -> str:
        return os.path.join(self.work, f"{job_id}.{kind}")

    def read_kv(self, path: str) -> dict[str, str]:
        out: dict[str, str] = {}
        if not os.path.exists(path):
            return out
        lines = open(path, encoding="utf-8").read().splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            if "<<" in line and "=" not in line.split("<<", 1)[0]:
                key, delim = line.split("<<", 1)
                body = []
                i += 1
                while i < len(lines) and lines[i] != delim:
                    body.append(lines[i])
                    i += 1
                out[key] = "\n".join(body)
            elif "=" in line:
                k, v = line.split("=", 1)
                out[k] = v
            i += 1
        return out

    def read_paths(self, job_id: str) -> list[str]:
        path = self.env_file(job_id, "path")
        if not os.path.exists(path):
            return []
        return [p for p in open(path, encoding="utf-8").read().splitlines() if p][::-1]  # the last added comes first

    # ---- actions --------------------------------------------------------------------------------------------------

    def fetch(self, url: str, dest: str) -> None:
        print(f"release_local: fetching {url}", flush=True)
        with urllib.request.urlopen(url) as r, open(dest + ".part", "wb") as f:  # noqa: S310 -- pinned https URLs
            shutil.copyfileobj(r, f)
        os.replace(dest + ".part", dest)

    def install_tarball(self, url: str, name: str, sha256: str) -> str:
        """Unpacks a release tarball, checked against its pinned SHA256, into DIR/tools/NAME once; returns that
        directory."""
        dest = os.path.join(self.tools, name)
        if not os.path.isdir(dest):
            tarball = os.path.join(self.temp, os.path.basename(url))
            self.fetch(url, tarball)
            check_sha256(tarball, sha256)
            os.makedirs(dest + ".part", exist_ok=True)
            unpack_stripped(tarball, dest + ".part")
            os.replace(dest + ".part", dest)
        return dest

    def tool_version(self, with_: dict[str, str]) -> str:
        """The `version` of a setup action; it becomes part of a URL and a directory name, so it is a plain
        version and nothing else (no `/`, `..` or query)."""
        v = with_["version"]
        if not TOOL_VERSION.fullmatch(v):
            raise SystemExit(f"release_local: refusing the tool version {v!r}")
        return v

    def action(self, uses: str, step: dict, ctx: dict, job_id: str, env: dict[str, str]) -> None:
        name = uses.split("@", 1)[0]
        with_ = {k: self.substitute(str(v), ctx) for k, v in (step.get("with") or {}).items()}
        machine = {"X64": "x86_64", "ARM64": "aarch64"}[arch()]
        os_word = "macos" if runner_os() == "macOS" else "linux"
        if name == "actions/checkout":
            self.do_checkout()
        elif name == "astral-sh/setup-uv":
            uv = shutil.which("uv", path=env["PATH"])
            if not uv:
                raise SystemExit("release_local: setup-uv: no uv on PATH (install it under the work directory)")
            self.add_path(job_id, os.path.dirname(uv))
        elif name == "mlugg/setup-zig":
            v = self.tool_version(with_)
            d = self.install_tarball(f"https://ziglang.org/download/{v}/zig-{machine}-{os_word}-{v}.tar.xz", f"zig-{v}",
                                     pinned_sha256("zig", v, f"{machine}-{os_word}"))
            self.add_path(job_id, d)
        elif name == "bytecodealliance/actions/wasmtime/setup":
            v = self.tool_version(with_)
            wt_os = "macos" if os_word == "macos" else "linux"
            d = self.install_tarball(f"https://github.com/bytecodealliance/wasmtime/releases/download/{v}/"
                                     f"wasmtime-{v}-{machine}-{wt_os}.tar.xz", f"wasmtime-{v}",
                                     pinned_sha256("wasmtime", v, f"{machine}-{wt_os}"))
            self.add_path(job_id, d)
        elif name == "actions/cache":
            first = os.path.expanduser(with_["path"].split()[0].replace("~", self.home, 1))
            hit = os.path.exists(first)
            if step.get("id"):
                ctx["steps"][step["id"]] = {"outputs": {"cache-hit": "true" if hit else "false"}}
            print(f"release_local: cache {'hit' if hit else 'miss'} ({first})")
        elif name == "actions/upload-artifact":
            dest = os.path.join(self.artifacts, with_["name"])
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest)
            for p in with_["path"].split():
                src = os.path.join(self.checkout, p)
                if os.path.isdir(src):
                    shutil.copytree(src, dest, dirs_exist_ok=True)
                elif os.path.exists(src):
                    shutil.copy2(src, dest)
                elif with_.get("if-no-files-found") == "error":
                    raise SystemExit(f"release_local: upload-artifact: {p} not found")
            print(f"release_local: artifact {with_['name']} -> {dest}")
        elif name == "actions/download-artifact":
            dest = with_["path"]
            names = [n for n in sorted(os.listdir(self.artifacts)) if fnmatch.fnmatch(n, with_.get("pattern", "*"))]
            if not names:
                raise SystemExit(f"release_local: download-artifact: nothing in {self.artifacts} matches "
                                 f"{with_.get('pattern')} (copy the other jobs' artifacts there)")
            for n in names:
                target = dest if with_.get("merge-multiple", "").lower() == "true" else os.path.join(dest, n)
                shutil.copytree(os.path.join(self.artifacts, n), target, dirs_exist_ok=True)
            print(f"release_local: downloaded {names} -> {dest}")
        else:
            raise SystemExit(f"release_local: no emulation of {uses}")

    def add_path(self, job_id: str, d: str) -> None:
        with open(self.env_file(job_id, "path"), "a", encoding="utf-8") as f:
            f.write(d + "\n")

    def do_checkout(self, clean: bool = True) -> None:
        if not os.path.isdir(os.path.join(self.checkout, ".git")):
            subprocess.run(["git", "clone", "-q", "--no-checkout", self.repo_src, self.checkout], check=True)
        subprocess.run(["git", "-C", self.checkout, "fetch", "-q", self.repo_src, self.ref], check=False)
        subprocess.run(["git", "-C", self.checkout, "checkout", "-q", "--detach", self.sha()], check=True)
        if clean:
            subprocess.run(["git", "-C", self.checkout, "clean", "-qfdx"], check=True)

    def sha(self) -> str:
        return subprocess.run(["git", "-C", self.repo_src, "rev-parse", self.ref + "^{commit}"], check=True,
                              capture_output=True, text=True).stdout.strip()

    # ---- jobs -----------------------------------------------------------------------------------------------------

    def base_env(self, environ: Mapping[str, str], sha: str) -> dict[str, str]:
        """The scrubbed runner environment: drops this machine's build settings (CC, CHARMI_*, GitHub files) while
        keeping host cgroup harness knobs in PASSTHROUGH_ENV."""
        base = {k: v for k, v in environ.items()
                if (k in PASSTHROUGH_ENV or not k.startswith(("GITHUB_", "CHARMI_", "RUNNER_")))
                and k not in ("GH_TOKEN", "CC", "CXX", "CFLAGS", "LDFLAGS")}
        base.update(HOME=self.home, RUNNER_TEMP=self.temp, RUNNER_OS=runner_os(), RUNNER_ARCH=arch(), CI="true",
                    GITHUB_ACTIONS="true", GITHUB_WORKSPACE=self.checkout, GITHUB_SHA=sha)
        return base

    def run_job(self, wf: dict, job_id: str, matrix: dict, needs: dict, first: int, last: int) -> dict[str, str]:
        job = wf["jobs"][job_id]
        ctx = {"inputs": self.inputs, "matrix": matrix, "needs": needs, "steps": {},
               "runner": {"temp": self.temp, "os": runner_os(), "arch": arch()},
               "github": {"sha": self.sha(), "token": github_token()}, "env": {}}
        for kind in ("env", "path", "output"):
            if first == 0 and os.path.exists(self.env_file(job_id, kind)):
                os.remove(self.env_file(job_id, kind))
        base = self.base_env(os.environ, ctx["github"]["sha"])
        static_env: dict[str, str] = {}
        for scope in (wf.get("env") or {}, job.get("env") or {}):
            ctx["env"] = dict(static_env)
            static_env.update({k: self.substitute(str(v), ctx) for k, v in scope.items()})
        os.makedirs(self.checkout, exist_ok=True)
        for i, step in enumerate(job["steps"]):
            env = dict(base, **static_env, **self.read_kv(self.env_file(job_id, "env")))
            env["PATH"] = os.pathsep.join(self.read_paths(job_id) + [base["PATH"]])
            ctx["env"] = env
            label = step.get("name") or step.get("uses") or step.get("id") or "run"
            label = self.substitute(str(label), ctx)
            if i < first or i > last:
                if step.get("id") and step.get("uses", "").startswith("actions/cache"):
                    self.action(step["uses"], step, ctx, job_id, env)  # keep its cache-hit output
                continue
            if not self.condition(step.get("if"), ctx):
                print(f"==== [{job_id} {i}] {label}: skipped (if: {step['if']})", flush=True)
                continue
            print(f"==== [{job_id} {i}] {label}", flush=True)
            if "uses" in step:
                self.action(step["uses"], step, ctx, job_id, env)
                continue
            step_env = {k: self.substitute(str(v), ctx) for k, v in (step.get("env") or {}).items()}
            env.update(step_env, GITHUB_ENV=self.env_file(job_id, "env"), GITHUB_PATH=self.env_file(job_id, "path"))
            out_file = self.env_file(job_id, f"step{i}.out")
            open(out_file, "w").close()
            env["GITHUB_OUTPUT"] = out_file
            script = os.path.join(self.temp, f"{job_id}-step{i}")
            with open(script, "w", encoding="utf-8") as f:
                f.write(self.substitute(step["run"], ctx))
            shell = step.get("shell")
            argv = shell.replace("{0}", script).split() if shell else DEFAULT_SHELL + [script]
            if subprocess.run(argv, cwd=self.checkout, env=env, check=False).returncode != 0:
                raise SystemExit(f"release_local: FAILED at [{job_id} {i}] {label}")
            if step.get("id"):
                ctx["steps"][step["id"]] = {"outputs": self.read_kv(out_file)}
        outputs = {k: self.substitute(str(v), ctx) for k, v in (job.get("outputs") or {}).items()}
        print(f"==== [{job_id}] done", flush=True)
        return outputs


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", required=True, help="the work directory (repo, home, temp, tools, artifacts)")
    ap.add_argument("--job", required=True, choices=["vendored", "build"])
    ap.add_argument("--matrix", action="append", default=[], help="KEY=VALUE selecting the job's matrix row")
    ap.add_argument("--repo", default=ROOT, help="the git repository to check out from")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--targets", default="", help="the workflow's `targets` input")
    ap.add_argument("--from", dest="first", type=int, default=0)
    ap.add_argument("--to", dest="last", type=int, default=10**6)
    args = ap.parse_args(argv)
    runner = Runner(args.work, os.path.abspath(args.repo), args.ref,
                    {"ref": "", "targets": args.targets, "publish": False})
    runner.do_checkout(clean=args.first == 0)
    import yaml
    wf = yaml.safe_load(open(os.path.join(runner.checkout, WORKFLOW), encoding="utf-8"))
    plan = runner.run_job(wf, "plan", {}, {}, 0, 10**6)
    needs = {"plan": {"outputs": plan}}
    want = dict(kv.split("=", 1) for kv in args.matrix)
    strategy = wf["jobs"][args.job]["strategy"]["matrix"]
    rows = strategy["include"] if isinstance(strategy, dict) else []
    if isinstance(strategy, str):
        rows = runner.evaluate(EXPR.fullmatch(strategy).group(1), {"needs": needs})["include"]
    chosen = [r for r in rows if all(str(r.get(k)) == v for k, v in want.items())]
    if len(chosen) != 1:
        raise SystemExit(f"release_local: --matrix {want} selects {len(chosen)} of the rows {rows}")
    runner.run_job(wf, args.job, chosen[0], needs, args.first, args.last)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
