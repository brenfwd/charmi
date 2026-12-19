#!/usr/bin/env python3
"""Environment & host health diagnostics for Charmi (`./x doctor` / `make doctor`).

Checks required toolchain components, speed accelerators (`lld`, `wasmtime`), optional
cross/editor tools, Linux `charmi.slice` cgroup configuration, and disk/`/tmp` health.
`--clean-tmp` safely removes leaked `/tmp/charmi-ci.*` and stale `/tmp/claude-*`
session directories that have no open file descriptors and are older than `--min-age` minutes.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS_DIR)


def _prepend_user_path() -> None:
    home = os.path.expanduser("~")
    extras = [
        os.path.join(home, ".local", "bin"),
        os.path.join(home, ".bun", "bin"),
        os.path.join(home, ".cargo", "bin"),
    ]
    cur = os.environ.get("PATH", "").split(os.pathsep)
    merged = [p for p in extras if os.path.isdir(p) and p not in cur] + cur
    os.environ["PATH"] = os.pathsep.join(merged)


def _run_line(cmd: list[str], timeout: float = 10.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
        text = (p.stdout or p.stderr).strip().splitlines()
        return p.returncode, (text[0].strip() if text else "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def _dir_size_bytes(path: str) -> int:
    total = 0
    for dp, _dn, fns in os.walk(path, followlinks=False):
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _has_open_fds(path: str) -> bool:
    """Return True if any live process holds an open fd or cwd under ``path`` (fail-closed if unsure)."""
    real = os.path.realpath(path)
    prefix = real.rstrip(os.sep) + os.sep
    if os.path.isdir("/proc"):
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            proc_dir = os.path.join("/proc", entry)
            try:
                cwd = os.readlink(os.path.join(proc_dir, "cwd"))
                if cwd == real or cwd.startswith(prefix):
                    return True
            except OSError:
                pass
            fd_dir = os.path.join(proc_dir, "fd")
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    target = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if target == real or target.startswith(prefix):
                    return True
        return False
    if shutil.which("lsof"):
        p = subprocess.run(["lsof", "+D", real], capture_output=True, text=True, timeout=15)
        # a listed process holds it; macOS's lsof exits 1 even then (a warning about +D), so the exit status says
        # only whether lsof itself failed (above 1: unsure, so held)
        return bool(p.stdout.strip()) or p.returncode > 1
    return True


def clean_stale_tmp(tmp_root: str = "/tmp", min_age_minutes: float = 60.0, dry_run: bool = False) -> dict:
    """Remove leaked `/tmp/charmi-ci.*` and stale `/tmp/claude-<uid>/*` dirs not open by any live process."""
    uid = os.getuid() if hasattr(os, "getuid") else -1
    cutoff = time.time() - (min_age_minutes * 60.0)
    removed: list[str] = []
    skipped_active: list[str] = []
    freed_bytes = 0

    candidates: list[str] = sorted(glob.glob(os.path.join(tmp_root, "charmi-ci.*")))
    claude_dir = os.path.join(tmp_root, f"claude-{uid}")
    if os.path.isdir(claude_dir):
        for proj in sorted(glob.glob(os.path.join(claude_dir, "*"))):
            if os.path.isdir(proj):
                for sub in sorted(glob.glob(os.path.join(proj, "*"))):
                    candidates.append(sub)

    for cand in candidates:
        try:
            st = os.lstat(cand)
        except OSError:
            continue
        if uid >= 0 and st.st_uid != uid:
            continue
        if st.st_mtime > cutoff:
            continue
        if _has_open_fds(cand):
            skipped_active.append(cand)
            continue
        sz = _dir_size_bytes(cand) if os.path.isdir(cand) and not os.path.islink(cand) else st.st_size
        if not dry_run:
            try:
                if os.path.isdir(cand) and not os.path.islink(cand):
                    shutil.rmtree(cand)
                else:
                    os.unlink(cand)
            except OSError:
                continue
        removed.append(cand)
        freed_bytes += sz
    return {
        "removed": removed,
        "skipped_active": skipped_active,
        "freed_bytes": freed_bytes,
    }


def collect_checks() -> list[dict]:
    _prepend_user_path()
    sys.path.insert(0, TOOLS_DIR)
    import llvm_config  # noqa: E402
    import staticlink  # noqa: E402

    checks: list[dict] = []

    def add(name: str, status: str, detail: str, required: bool = False) -> None:
        checks.append({"name": name, "status": status, "detail": detail, "required": required})

    # 1. Python + uv + C compiler
    py_ok = sys.version_info >= (3, 11)
    add("python", "ok" if py_ok else "fail", f"{sys.version.split()[0]} ({sys.executable})", required=True)

    uv = shutil.which("uv")
    if uv:
        _, uv_ver = _run_line([uv, "--version"])
        add("uv", "ok", f"{uv_ver} ({uv})", required=True)
    else:
        add("uv", "fail", "missing `uv` (install from https://docs.astral.sh/uv/)", required=True)

    cc = shutil.which("clang") or shutil.which("cc")
    if cc:
        _, cc_ver = _run_line([cc, "--version"])
        add("c-compiler", "ok", f"{cc_ver} ({cc})", required=True)
    else:
        add("c-compiler", "fail", "missing `clang` or `cc`", required=True)

    # 2. LLVM (on Linux and macOS tools/llvm_static_build.py's entry) + lld
    cfg = llvm_config.find_config()
    if cfg is None:
        add("llvm-22", "fail", "missing LLVM (" + staticlink.vendored_hint() + ": tools/llvm_static_build.py's entry; or set "
            "CHARMI_LLVM_CONFIG)", required=True)
    else:
        rc, link_line = _run_line([sys.executable, "-I", os.path.join(TOOLS_DIR, "llvm_config.py"), "--link", "static"])
        if rc == 0:
            ver_str = llvm_config.run_config(cfg, ["--version"])
            add("llvm-22", "ok", f"{ver_str} ({cfg})", required=True)
            if not llvm_config.is_static_entry(cfg):
                add("llvm-static", "warn", f"{cfg} is not tools/llvm_static_build.py's entry: a charmc linked "
                    "against it is not fully static (" + staticlink.vendored_hint() + ")")
        else:
            add("llvm-22", "fail", f"{cfg}: static link flags failed ({link_line})", required=True)
        lld = llvm_config.lld_flags(cfg)
        if lld:
            add("lld", "ok", f"active ({' '.join(lld)})")
        elif sys.platform.startswith("linux"):
            add("lld", "warn", "ld.lld not found on the PATH; falling back to slower system ld")
        else:
            add("lld", "ok", f"platform linker ({sys.platform})")

    # 3. Wasmtime + cached bootstrap artifacts
    wt = shutil.which("wasmtime")
    if wt:
        _, wt_ver = _run_line([wt, "--version"])
        add("wasmtime", "ok", f"{wt_ver} ({wt})")
    else:
        add("wasmtime", "note", "not on PATH; Stage 0 falls back to C interpreter (~6.5m cold vs ~10s with wasmtime)")

    home = os.path.expanduser("~")
    s1_dir = os.environ.get("CHARMI_WASM_STAGE1_CACHE") or os.path.join(home, ".cache", "charmi-chain", "wasm-stage1")
    head_dir = os.environ.get("CHARMI_WASM_HEAD") or os.path.join(home, ".cache", "charmi-chain", "wasm-head")
    s1_count = len(glob.glob(os.path.join(s1_dir, "*", "charmc")))
    head_count = len(glob.glob(os.path.join(head_dir, "*", "charmc")))
    add("wasm-cache", "ok", f"stage1={s1_count} cached, head={head_count} cached ({head_dir})")

    # 4. Optional stage tools
    for tool_name, desc in (
        ("bun", "VS Code extension tests & packaging"),
        ("code", "VS Code CLI extension installer"),
        ("zig", "cross-compilation (`zig cc`)"),
        ("qemu-aarch64", "aarch64-linux user-mode test execution"),
    ):
        found = shutil.which(tool_name)
        if found:
            add(tool_name, "ok", found)
        else:
            add(tool_name, "opt", f"not installed ({desc} will skip)")

    try:
        import llvm_libc_wasm_build  # noqa: E402
        wasi = llvm_libc_wasm_build.find_wasm_libc()
    except Exception:
        wasi = ""
    if wasi:
        add("llvm-libc-wasm", "ok", wasi)
    else:
        add("llvm-libc-wasm", "opt", "not built (" + staticlink.vendored_hint("wasm32-wasi") + " for wasm32-wasi / bundled LSP)")

    # 4b. The vendored C libraries (LLVM-libc, aws-lc, SQLite) of the build host: `make vendored` builds them.
    try:
        import vendored  # noqa: E402
        host = vendored.host_target()
        entries = vendored.report([host], host)
        for step, found, why in entries:
            if not found:
                add("vendored", "warn", f"{step.label}: {why}; {staticlink.vendored_hint()}")
        if all(found for _, found, _ in entries):
            add("vendored", "ok", f"{len(entries)} entries for {host} (" + ", ".join(s.label for s, _, _ in entries) + ")")
    except (Exception, SystemExit) as e:  # a builder that cannot even compute its entry (no clang, no zig)
        add("vendored", "warn", f"cannot check the vendored libraries ({e}); {staticlink.vendored_hint()}")

    # 5. Linux memory safety slice
    if sys.platform.startswith("linux"):
        in_slice = False
        try:
            with open("/proc/self/cgroup", encoding="utf-8") as f:
                in_slice = "/charmi.slice/" in f.read()
        except OSError:
            pass
        sd_run = shutil.which("systemd-run")
        if sd_run:
            rc, mem_max = _run_line(["systemctl", "--user", "show", "charmi.slice", "-p", "MemoryMax", "--value"])
            slice_info = f"MemoryMax={mem_max}" if rc == 0 and mem_max else "default"
            where = "active in current process" if in_slice else "ready via `./x`"
            add("charmi.slice", "ok", f"{where} ({slice_info})")
        else:
            add("charmi.slice", "note", "systemd-run not available; running uncapped")

    # 6. Disk & /tmp space
    for label, target_path, warn_pct in (("disk-root", ROOT, 90), ("disk-tmp", "/tmp", 80)):
        if os.path.exists(target_path):
            usage = shutil.disk_usage(target_path)
            pct = int(round(100.0 * usage.used / max(usage.total, 1)))
            free_gb = usage.free / (1024 ** 3)
            status = "warn" if pct >= warn_pct else "ok"
            add(label, status, f"{pct}% used ({free_gb:.1f} GiB free on {target_path})")

    return checks


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ap.add_argument("--clean-tmp", action="store_true", help="remove stale /tmp/charmi-ci.* and /tmp/claude-* dirs")
    ap.add_argument("--min-age", type=float, default=60.0, help="minimum age in minutes for --clean-tmp (default: 60)")
    ap.add_argument("--dry-run", action="store_true", help="with --clean-tmp, report what would be removed")
    ap.add_argument("--strict", action="store_true", help="return non-zero on warnings too")
    args = ap.parse_args(argv)

    sweep = None
    if args.clean_tmp:
        sweep = clean_stale_tmp(min_age_minutes=args.min_age, dry_run=args.dry_run)

    checks = collect_checks()
    failed = any(c["status"] == "fail" for c in checks)
    warned = any(c["status"] == "warn" for c in checks)

    if args.json:
        payload: dict = {"ok": not failed and not (args.strict and warned), "checks": checks}
        if sweep is not None:
            payload["clean_tmp"] = sweep
        print(json.dumps(payload, indent=2))
    else:
        badges = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL", "note": "NOTE", "opt": "OPT "}
        for c in checks:
            print(f"  [{badges.get(c['status'], c['status'].upper()):4}] {c['name']:14} {c['detail']}")
        if sweep is not None:
            mib = sweep["freed_bytes"] / (1024 * 1024)
            verb = "would remove" if args.dry_run else "removed"
            print(f"  [TMP ] {verb} {len(sweep['removed'])} stale dir(s), {mib:.1f} MiB "
                  f"(skipped {len(sweep['skipped_active'])} active)")

    if failed or (args.strict and warned):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
