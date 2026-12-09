"""Step 0 of docs/design/agent-lsp-cli.md: baselines of the engine behind `charmi code`.

Per target (a small file, a small package, a std file, a charmc file): process start-up, the phase split of
`charmc check --timings`, and, from one `charmc lsp` session, the held-analysis RSS and the cold/warm latency of hover,
references and rename.  Prints one Markdown table; nothing here is a test (no timing assertions).
Run: ./x run -- uv run python3 tools/code_baseline.py [--charmc PATH] [--std DIR]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUEST_SECONDS = 120
# (label, file, word to ask about; the first occurrence on its line)
TARGETS = [
    ("hello", "examples/01_hello.charmi", "main"),
    ("package pkg/errors", "pkg/errors/src/serve.charmi", None),
    ("std file", "std/compress/lz4.charmi", None),
    ("charmc file", "charmc/src/lsp/server.charmi", None),
]
DECLARATION = re.compile(r"^\s*(?:pub\s+)?(?:fn|const|struct|enum)\s+([A-Za-z_]\w*)")


class Session:
    """One `charmc lsp` over stdio."""

    def __init__(self, charmc: str, std: str | None):
        env = dict(os.environ)
        if std:
            env["CHARMI_STD"] = std
        self.proc = subprocess.Popen(
            [charmc, "lsp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=ROOT
        )
        self.next_id = 0

    def send(self, message: dict) -> None:
        body = json.dumps(message).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    def read(self) -> dict:
        length = 0
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise EOFError("server closed")
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
            if line in (b"\r\n", b"\n"):
                break
        return json.loads(self.proc.stdout.read(length))

    def request(self, method: str, params: dict) -> tuple[object, float]:
        self.next_id += 1
        started = time.monotonic()
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        while True:
            message = self.read()
            if message.get("id") == self.next_id and "method" not in message:
                return message.get("result"), time.monotonic() - started

    def rss_mib(self) -> float:
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024
        return 0.0

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait()


def start_seconds(charmc: str, runs: int = 5) -> float:
    times = []
    for _ in range(runs):
        started = time.monotonic()
        subprocess.run([charmc, "--version"], stdout=subprocess.DEVNULL, check=False)
        times.append(time.monotonic() - started)
    return sorted(times)[len(times) // 2]


def check_phases(charmc: str, path: str) -> tuple[float, float, str]:
    """Wall seconds, peak RSS MiB and the `--timings` lines of a cold `charmc check`."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    started = time.monotonic()
    run = subprocess.run([charmc, "check", "--timings", "--no-cache", path], capture_output=True, text=True, cwd=ROOT)
    wall = time.monotonic() - started
    peak = max(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, before) / 1024
    lines = [l.strip() for l in run.stderr.splitlines() if re.search(r"\d+(\.\d+)? ?(ms|s)\b", l)]
    return wall, peak, "; ".join(lines[:8])


def pick_word(path: Path) -> tuple[int, int, str]:
    """The first function-like declaration: (line, character, name), 0-based."""
    for number, line in enumerate(path.read_text().splitlines()):
        found = DECLARATION.match(line)
        if found:
            return number, found.start(1), found.group(1)
    return 0, 0, ""


def session_numbers(charmc: str, std: str | None, path: str) -> dict[str, float]:
    file = ROOT / path
    line, col, _ = pick_word(file)
    uri = file.as_uri()
    at = {"textDocument": {"uri": uri}, "position": {"line": line, "character": col}}
    session = Session(charmc, std)
    out: dict[str, float] = {}
    try:
        session.request("initialize", {"processId": None, "rootUri": ROOT.as_uri(), "capabilities": {},
                                       "initializationOptions": {"diagnosticsDelayMs": 600000}})
        session.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        session.send({"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
            "uri": uri, "languageId": "charmi", "version": 1, "text": file.read_text()}}})
        for name, method, extra in (
            ("hover_cold", "textDocument/hover", {}),
            ("hover_warm", "textDocument/hover", {}),
            ("refs", "textDocument/references", {"context": {"includeDeclaration": True}}),
            ("refs_warm", "textDocument/references", {"context": {"includeDeclaration": True}}),
            ("rename", "textDocument/rename", {"newName": "renamed_by_baseline"}),
        ):
            try:
                _, seconds = session.request(method, {**at, **extra})
            except EOFError:
                break
            out[name] = seconds
        out["rss_mib"] = session.rss_mib()
    finally:
        session.close()
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--charmc", default=str(ROOT / "build/bin/charmc"))
    parser.add_argument("--std", default=None)
    parser.add_argument("--only", default=None, help="a label substring")
    args = parser.parse_args()
    print(f"charmc start-up (`--version`, median of 5): {start_seconds(args.charmc) * 1000:.0f} ms")
    print("| target | check wall s | check peak MiB | lsp hover cold s | hover warm s | refs s | refs warm s | rename s | lsp RSS MiB |")
    print("|---|---|---|---|---|---|---|---|---|")
    phases = []
    for label, path, _ in TARGETS:
        if args.only and args.only not in label:
            continue
        wall, peak, lines = check_phases(args.charmc, path)
        n = session_numbers(args.charmc, args.std, path)
        cells = [f"{n[k]:.2f}" if k in n else "-" for k in ("hover_cold", "hover_warm", "refs", "refs_warm", "rename")]
        print(f"| {label} | {wall:.1f} | {peak:.0f} | " + " | ".join(cells) + f" | {n.get('rss_mib', 0):.0f} |")
        phases.append(f"{label}: {lines}")
    print()
    print("\n".join(phases))
    return 0


if __name__ == "__main__":
    sys.exit(main())
