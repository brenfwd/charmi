"""tools/coord/smoke.sh with a fake CHARMC script: a failing check prints `FAIL     smoke/<check>` and the compiler's
first error lines and exits 1; a missing WASI SDK or LLVM-libc cache skips; named checks run alone."""

import os
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SMOKE = os.path.join(ROOT, "tools", "coord", "smoke.sh")


# a `charmc build ... -o OUT` that writes a program that runs
BUILD_OK = 'case "$1" in build) while [ "$1" != "-o" ]; do shift; done; printf "#!/bin/sh\\n" > "$2"; chmod +x "$2";; esac'


class SmokeShTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.log = os.path.join(self.tmp, "calls")
        self.sdk = os.path.join(self.tmp, "sdk")
        self.libc = os.path.join(self.tmp, "libc")
        os.makedirs(os.path.join(self.sdk, "bin"))
        open(os.path.join(self.sdk, "bin", "clang"), "w", encoding="utf-8").close()
        os.makedirs(self.libc)

    def fake_charmc(self, body):
        path = os.path.join(self.tmp, "charmc")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\necho "$@" >> "{self.log}"\n{body}\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def smoke(self, charmc, *checks, sdk=None, libc=None):
        env = {**os.environ, "CHARMC": charmc, "CHARMI_WASI_SDK": sdk or self.sdk,
               "CHARMI_LLVM_LIBC_CACHE": libc or self.libc, "PATH": f"{self.tmp}/nowasmtime:/usr/bin:/bin"}
        done = subprocess.run(["sh", SMOKE, *checks], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
                              check=False)
        return done.returncode, done.stdout + done.stderr

    def calls(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_a_std_link_failure_names_the_check_and_the_first_error_lines(self):
        charmc = self.fake_charmc('case "$1" in test) echo "error[P0202]: `charmi:test_main` frame is 9 MiB" >&2; exit 1;; esac\n'
                                  + BUILD_OK)
        code, out = self.smoke(charmc)
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"SMOKE std-link FAIL \d+ s\nFAIL     smoke/std-link\nerror\[P0202\]")
        self.assertRegex(out, r"SMOKE wasm PASS")  # the others still run
        self.assertRegex(out, r"SMOKE static PASS")
        self.assertIn("test std --filter no such test anywhere", self.calls()[0])

    def test_all_green_prints_one_line_per_check_and_exits_zero(self):
        charmc = self.fake_charmc(BUILD_OK)
        code, out = self.smoke(charmc)
        self.assertEqual(code, 0, out)
        self.assertEqual([line.split()[:3] for line in out.splitlines()],
                         [["SMOKE", "std-link", "PASS"], ["SMOKE", "wasm", "PASS"], ["SMOKE", "static", "PASS"]])
        self.assertNotIn("FAIL", out)
        wasm_builds = [c for c in self.calls() if "--target wasm32-wasi" in c]
        self.assertEqual(len(wasm_builds), 2)  # hello and the by-example page
        self.assertTrue(any(c.startswith("build examples/01_hello.charmi --static") for c in self.calls()))

    def test_a_missing_wasi_sdk_or_libc_skips_with_the_reason_and_passes(self):
        charmc = self.fake_charmc("exit 0")
        code, out = self.smoke(charmc, "wasm", "static", sdk=os.path.join(self.tmp, "none"), libc=os.path.join(self.tmp, "none"))
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"SMOKE wasm SKIP \d+ s \(no WASI SDK in ")
        self.assertRegex(out, r"SMOKE static SKIP \d+ s \(no LLVM-libc in ")
        self.assertFalse(os.path.exists(self.log))  # the compiler was not asked

    def test_named_checks_run_alone(self):
        charmc = self.fake_charmc("exit 0")
        code, out = self.smoke(charmc, "wasm")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertTrue(all("wasm32-wasi" in c for c in self.calls()))

    def test_an_unknown_check_is_an_error(self):
        code, out = self.smoke(self.fake_charmc("exit 0"), "nope")
        self.assertEqual(code, 2)
        self.assertIn("unknown check nope", out)


if __name__ == "__main__":
    unittest.main()
