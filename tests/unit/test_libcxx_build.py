"""tools/libcxx_build.py: the libc++ / libc++abi / libunwind entry built against LLVM-libc (the C++ runtime of a
static charmc).  The recipe and layout tests run everywhere; the link test runs when the entry is built
(`make vendored`) and links a C++ program that throws, catches and uses the heap into a static executable."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cbuild  # noqa: E402
import libcxx_build  # noqa: E402
import staticlink  # noqa: E402
import targets  # noqa: E402

TIMEOUT = 120
PROGRAM = r"""
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

static int parse(const std::string &s) {
    if (s.empty()) throw std::runtime_error("empty");
    return static_cast<int>(s.size());
}

int main() {
    std::vector<std::unique_ptr<std::string>> words;
    words.push_back(std::make_unique<std::string>("static"));
    int n = parse(*words[0]);
    try {
        parse("");
    } catch (const std::exception &e) {
        std::printf("caught %s %d\n", e.what(), n);
    }
    return 0;
}
"""


class RecipeTests(unittest.TestCase):
    def test_lto_is_a_separate_entry(self) -> None:
        plain = libcxx_build.recipe_hash("x86_64", "r", "clang 22", False)
        lto = libcxx_build.recipe_hash("x86_64", "r", "clang 22", True)
        self.assertNotEqual(plain, lto)
        self.assertIn("-lto-", libcxx_build.entry_name("x86_64", lto, True))
        self.assertNotIn("-lto", libcxx_build.entry_name("x86_64", plain, False))

    def test_recipe_names_the_libc_and_options(self) -> None:
        text = libcxx_build.recipe_text("aarch64", "libc-recipe", "clang 22", False)
        self.assertIn("libc libc-recipe", text)
        self.assertIn("RUNTIMES_USE_LIBC=llvm-libc", text)
        self.assertIn(cbuild.TRIPLE["aarch64"], text)

    def test_thread_locals_need_no_tls_get_addr(self) -> None:
        # general-dynamic TLS (the PIC default) calls __tls_get_addr, which charmc's --static link refuses
        flags = libcxx_build.compile_flags("x86_64", "/libc", "/res", False).split()
        self.assertIn("-ftls-model=initial-exec", flags)
        self.assertIn("-ftls-model=initial-exec", libcxx_build.recipe_text("x86_64", "r", "clang 22", False))

    def test_static_only(self) -> None:
        opts = dict(libcxx_build.OPTIONS)
        for k in ("LIBUNWIND_ENABLE_SHARED", "LIBCXXABI_ENABLE_SHARED", "LIBCXX_ENABLE_SHARED"):
            self.assertEqual(opts[k], "OFF")

    def test_the_llvm_profile_is_its_own_entry_with_localization(self) -> None:
        plain = libcxx_build.recipe_hash("x86_64", "r", "clang 22", False)
        llvm = libcxx_build.recipe_hash("x86_64", "r", "clang 22", False, "llvm")
        self.assertNotEqual(plain, llvm)
        self.assertIn("-llvm-", libcxx_build.entry_name("x86_64", llvm, False, "llvm"))
        self.assertEqual(dict(libcxx_build.options("llvm"))["LIBCXX_ENABLE_LOCALIZATION"], "ON")
        self.assertEqual(dict(libcxx_build.options(""))["LIBCXX_ENABLE_LOCALIZATION"], "OFF")
        self.assertEqual(dict(libcxx_build.options("llvm"))["LIBCXX_ENABLE_WIDE_CHARACTERS"], "ON")

    def test_check_entry_names_what_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("libc++.a", libcxx_build.check_entry(d))
            for rel in [os.path.join("lib", n) for n in libcxx_build.LIBRARIES] + ["include/c++/v1/__config_site"]:
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                open(os.path.join(d, rel), "w").close()
            self.assertEqual(libcxx_build.check_entry(d), "")


def host_entry() -> tuple[str, str, str]:
    """(arch, the libc entry, the libc++ entry) of the host, or "" for each when one is not built."""
    arch = targets.parse_triple(targets.host_triple_guess()).arch
    if sys.platform != "linux" or arch not in cbuild.TRIPLE or shutil.which("clang") is None:
        return "", "", ""
    libc, _ = staticlink.find_libc(arch, None)
    if libc == "":
        return "", "", ""
    try:
        entry = libcxx_build.entry_path(arch, libcxx_build.cache_root(), libc)
    except SystemExit:
        return "", "", ""
    if libcxx_build.check_entry(entry) != "":
        return "", "", ""
    return arch, libc, entry


class LinkTests(unittest.TestCase):
    def test_static_cxx_program_throws_and_catches(self) -> None:
        arch, libc, entry = host_entry()
        if entry == "":
            self.skipTest("no libc++ entry for this host (make vendored)")
        clang = cbuild.find_clang()
        resource = cbuild.clang_resource_dir(clang)
        libs = os.path.join(libc, "lib")
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "t.cpp")
            with open(src, "w") as f:
                f.write(PROGRAM)
            exe = os.path.join(d, "t")
            cmd = [clang, "--target=" + cbuild.TRIPLE[arch], "-x", "c++", "-std=c++20", "-O1", "-static",
                   "-nostdinc", "-nostdinc++", "-nostdlib",
                   "-isystem" + os.path.join(entry, "include", "c++", "v1"),
                   "-isystem" + os.path.join(resource, "include"), "-isystem" + os.path.join(libc, "include"),
                   src, "-x", "none", "-o", exe, os.path.join(libs, "crt1.o"), os.path.join(libs, "crti.o"),
                   "-L" + os.path.join(entry, "lib"), "-L" + libs, "-Wl,--start-group", "-lc++", "-lc++abi",
                   "-lunwind", "-lc", "-lm", os.path.join(libs, staticlink.builtins_name(arch)),
                   "-Wl,--end-group", os.path.join(libs, "crtn.o")]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(out.stdout, "caught empty 6\n", out.stderr)
            check = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "check_static.py"), exe],
                                   capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
