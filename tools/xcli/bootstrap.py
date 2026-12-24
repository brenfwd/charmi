"""`./x bootstrap`: the new compiler (`charmi`, compiler/) from nothing but the wasm seed (docs/bootstrap.md "The
frozen bootstrap").

    ./x bootstrap            the chain, each step cached (xcli/stage0.py):
                               old   the wasm seed -> stage 1 -> the old compiler of the pinned bootstrap commit
                                     (third_party/deps.toml [bootstrap]; bootstrap/wasm_bootstrap.sh --head-src)
                               boot  the old compiler builds that commit's charmc2/ (its `charmi`)
                               steps each commit of [bootstrap-step-N] is built by the compiler before it
                             then the last one builds this tree's compiler/ (stage 1), which builds itself twice (stages 2
                             and 3, build/bootstrap/); exits 0 only when stages 2 and 3 are byte-identical
    ./x bootstrap --pin      the same, then stage 2 builds the tree at -O2, and that `charmi` (it must build the tree to
                             stage 2's bytes) becomes this host's pinned stage 0: build/bootstrap/charmi-HOST.gz, deps.toml [stage0-HOST] (url of its release asset, sha256), adopted into the deps cache;
                             prints the command that publishes the asset
    ./x bootstrap --old      only the old compiler; prints its path

One scope (charmi.slice); a packager without `./x` runs these steps by hand (docs/bootstrap.md)."""

from __future__ import annotations

import gzip
import os
import shutil
import subprocess
import sys
import time

from xcli import compiler_gate, stage0
from xcli.common import ROOT

HELP = __doc__
OUT_DIR = os.path.join(ROOT, "build", "bootstrap")
BACKEND = "native"
OPTIMIZED = os.path.join(OUT_DIR, "stage2-optimized")  # the pin: it compiles over four times faster than stage 2
RELEASES = "https://github.com/brenfwd/charmi/releases/download"
USAGE = "usage: ./x bootstrap [--pin | --old]"


def timed(label: str, step):  # type: ignore[no-untyped-def]
    began = time.monotonic()
    result = step()
    stage0.say(f"{label}: {time.monotonic() - began:.0f} s")
    return result


def chain() -> str | None:
    """The whole chain; the verified stage-2 `charmi`, or None when stages 2 and 3 differ or a stage failed."""
    old = timed("old compiler", stage0.old_compiler)
    boot = timed("boot charmi", lambda: stage0.boot_compiler(old))
    last = timed("steps", lambda: stage0.chain_compiler(boot))
    if timed("stages 1-3", lambda: compiler_gate.selfhost(last, OUT_DIR, BACKEND)) != 0:
        return None
    return os.path.join(OUT_DIR, f"stage2-{BACKEND}")


def optimized(stage2: str) -> str | None:
    """This tree's `charmi` built by `stage2` at -O2; None when it does not build, or when the tree it builds in turn
    is not byte-identical to `stage2` (the optimizer changed what the compiler does)."""
    check = OPTIMIZED + "-check"
    for compiler, out, backend, flags in ((stage2, OPTIMIZED, "llvm", ("-O2",)), (OPTIMIZED, check, BACKEND, ())):
        status, seconds = compiler_gate.build_stage(compiler, out, backend, out + ".log", flags)
        if status != 0 or not os.path.exists(out):
            print(f"{os.path.basename(out)}: FAILED (exit {status}, {seconds:.0f} s); log {os.path.relpath(out, ROOT)}.log")
            return None
        print(f"{os.path.basename(out)}: {os.path.getsize(out)} bytes, {seconds:.0f} s")
    if compiler_gate.sha256(check) != compiler_gate.sha256(stage2):
        print("the optimized charmi builds other bytes than stage 2: not pinned")
        return None
    print("the optimized charmi builds stage 2's bytes: identical")
    return OPTIMIZED


def head_version() -> str:
    """The pin's version: the commit the stage-2 compiler was built from."""
    done = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return done.stdout.strip()[:12]


def pin_table(name: str, version: str, url: str, sha: str) -> str:
    return (f"[{name}]   # the pinned stage 0: `charmi` for this host, gzip'd (`./x bootstrap --pin`; docs/bootstrap.md)\n"
            f'version = "{version}"\nlicense = "Apache-2.0 WITH LLVM-exception"   # charmi built from this repository\n'
            f'license_text = "LICENSE"\nurl = "{url}"\nsha256 = "{sha}"\nunpack = false\n')


def write_pin(manifest_path: str, name: str, version: str, url: str, sha: str) -> None:
    """Sets deps.toml's `[name]` to the new asset (appending the table when it is missing)."""
    with open(manifest_path, encoding="utf-8") as f:
        text = f.read()
    if f"\n[{name}]" in "\n" + text:
        text = stage0.deps_module().set_entry(text, name, {"version": version, "url": url, "sha256": sha})
    else:
        text = text.rstrip("\n") + "\n\n" + pin_table(name, version, url, sha)
    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write(text)


def pin(binary: str, manifest_path: str = "") -> str:
    """Makes `binary` this host's pinned stage 0 (the module doc); returns the publishing command."""
    deps = stage0.deps_module()
    name, version = stage0.pin_entry(), head_version()
    asset = os.path.join(os.path.dirname(binary), f"charmi-{stage0.host()}.gz")
    with open(binary, "rb") as f, gzip.GzipFile(asset, "wb", mtime=0) as out:  # mtime 0: the same bytes each time
        shutil.copyfileobj(f, out)
    sha = stage0.sha256_file(asset)
    tag = f"stage0-{version}"
    url = f"{RELEASES}/{tag}/{os.path.basename(asset)}"
    manifest_path = manifest_path or deps.MANIFEST
    write_pin(manifest_path, name, version, url, sha)
    deps.adopt(name, deps.manifest(manifest_path)[name], asset)
    return (f"gh release create {tag} {asset} --repo brenfwd/charmi --title 'charmi stage 0 {version}' "
            f"--notes 'Pinned stage 0 (third_party/deps.toml [{name}]), sha256 {sha}'")


def main(cmd: str, argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        print(HELP)
        return 0
    os.chdir(ROOT)
    if argv == ["--old"]:
        print(stage0.old_compiler())
        return 0
    if argv not in ([], ["--pin"]):
        print(USAGE, file=sys.stderr)
        return 2
    stage2 = timed("bootstrap", chain)
    if stage2 is None:
        return 1
    print(f"charmi: {os.path.relpath(stage2, ROOT)}")
    if argv == ["--pin"]:
        fast = timed("optimized charmi", lambda: optimized(stage2))
        if fast is None:
            return 1
        command = pin(fast)
        print(f"pinned [{stage0.pin_entry()}] in third_party/deps.toml; publish the asset with:\n  {command}")
    return 0


HANDLERS = {"bootstrap": main}
