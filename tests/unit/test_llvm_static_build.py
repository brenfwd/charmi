"""tools/llvm_static_build.py: LLVM, clang and lld as static archives over LLVM-libc and libc++ (charmi's own LLVM:
charmi is fully static), and tools/llvm_config.py's use of the entry.  The recipe tests run everywhere; the entry
tests run when `make vendored` built it."""

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cbuild  # noqa: E402
import deps  # noqa: E402
import llvm_config  # noqa: E402
import llvm_libc_build  # noqa: E402
import llvm_static_build  # noqa: E402

TIMEOUT = 120


class RecipeTests(unittest.TestCase):
    def test_lto_is_a_separate_entry(self) -> None:
        plain = llvm_static_build.recipe_hash("x86_64", "r", "libcxx-a", "clang 22", False)
        lto = llvm_static_build.recipe_hash("x86_64", "r", "libcxx-a", "clang 22", True)
        self.assertNotEqual(plain, lto)
        self.assertIn("-lto-", llvm_static_build.entry_name("x86_64", lto, True))
        self.assertNotIn("-lto", llvm_static_build.entry_name("x86_64", plain, False))

    def test_recipe_names_its_inputs(self) -> None:
        text = llvm_static_build.recipe_text("x86_64", "libc-recipe", "/c/libcxx-x", "clang 22", False)
        for want in ("libc libc-recipe", "libcxx libcxx-x", llvm_libc_build.LLVM_COMMIT, cbuild.TRIPLE["x86_64"]):
            self.assertIn(want, text)

    def test_static_no_pic_libcxx(self) -> None:
        opts = dict(llvm_static_build.OPTIONS)
        self.assertEqual(opts["LLVM_ENABLE_PIC"], "OFF")
        self.assertEqual(opts["LLVM_ENABLE_LIBCXX"], "ON")
        self.assertEqual(opts["LLVM_ENABLE_PROJECTS"], "clang;lld")
        for target in ("X86", "AArch64", "WebAssembly"):
            self.assertIn(target, opts["LLVM_TARGETS_TO_BUILD"])

    def test_the_commit_is_pinned_in_deps_toml(self) -> None:
        pin = deps.manifest()["llvm"]
        self.assertTrue(deps.is_git(pin))
        self.assertEqual(llvm_libc_build.LLVM_COMMIT, pin["commit"])
        self.assertNotIn("llvm", [n for n, d in deps.manifest().items() if not deps.is_git(d)])

    def test_the_lto_entry_is_chosen_by_the_environment(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"CHARMI_LLVM_LTO": "1"}):
            self.assertTrue(llvm_static_build.lto_wanted())
        with unittest.mock.patch.dict(os.environ, {"CHARMI_LLVM_LTO": ""}):
            self.assertFalse(llvm_static_build.lto_wanted())

    def test_runtime_libs_end_with_crtn(self) -> None:
        words = llvm_static_build.runtime_libs("x86_64", "/libc", "/cxx").split()
        self.assertEqual(words[-1], "/libc/lib/crtn.o")
        self.assertIn("/cxx/lib/libc++.a", words)
        self.assertIn("/libc/lib/libc.a", words)

    def test_a_tree_missing_a_directory_is_fetched_again(self) -> None:
        # the marker alone once hid that libunwind (lld MachO's headers) was never fetched
        with tempfile.TemporaryDirectory() as out:
            root = os.path.join(out, llvm_libc_build.SRC_PREFIX.rstrip("/"))
            os.makedirs(os.path.join(root, "llvm"))
            with open(os.path.join(out, ".fetched-" + llvm_libc_build.LLVM_COMMIT[:12]), "w") as f:
                f.write(llvm_libc_build.LLVM_COMMIT + "\n")
            self.assertTrue(llvm_libc_build.has_tree(out, ("llvm",)))
            self.assertFalse(llvm_libc_build.has_tree(out, ("llvm", "libunwind")))

    def test_system_libs_resolve_to_llvm_libc_not_the_host(self) -> None:
        # -lm once found the host's libm-2.43.a (glibc: undefined _dl_x86_cpu_features)
        words = llvm_static_build.link_flags("/libc", "/lld", "/stubs").split()
        self.assertLess(words.index("-L/libc/lib"), words.index("/libc/lib/crt1.o"))
        self.assertIn("-L/stubs", words)
        with tempfile.TemporaryDirectory() as tmp:
            llvm_static_build.write_stub_system_libs(tmp)
            for name in llvm_static_build.STUB_SYSTEM_LIBS:
                with open(os.path.join(tmp, name), "rb") as f:
                    self.assertEqual(f.read(), b"!<arch>\n")

    def test_check_entry_names_what_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("libLLVMCore.a", llvm_static_build.check_entry(d))
            for rel in llvm_static_build.REQUIRED:
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                open(os.path.join(d, rel), "w").close()
            self.assertEqual(llvm_static_build.check_entry(d, llvm_static_build.LINUX), "")

    def test_linux_has_no_dynamic_link(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux only")
        with self.assertRaises(RuntimeError):
            llvm_config.link_words("/nonexistent/bin/llvm-config", "dynamic")

    def test_a_static_link_is_charmis_static_link(self) -> None:
        # the entry's archives need LLVM-libc: a host-libc link of them fails on __llvm_libc_errno
        # and names the pinned LLVM-libc, which an older linking charmi might not pick itself
        from unittest import mock
        staticlink = llvm_config.tools_import("staticlink")
        with mock.patch.object(staticlink, "find_libc", lambda arch, explicit: ("/c/libc", "")):
            words = llvm_config.charmc_words(["-L/e/lib", "-lLLVMCore"], "static")
        tail = ["--link-arg=-L/e/lib", "--link-arg=-lLLVMCore"]
        head = ["--static", "--llvm-libc", "/c/libc"] if sys.platform.startswith("linux") else []
        self.assertEqual(words, head + tail)
        self.assertEqual(llvm_config.charmc_words(["-lLLVMCore"], "cc"), ["--link-arg=-lLLVMCore"])

    def test_probes_use_the_libcxx_make_vendored_built(self) -> None:
        # Under CHARMI_LLVM_LTO=1 (the release) `make vendored` builds only the LTO libc++; the bootstrap's struct
        # stat probe and the lld shim named the non-LTO one and failed (release.yml, x86_64-linux).
        seen = []

        class Build:
            @staticmethod
            def cache_root() -> str:
                return "/cache"

            @staticmethod
            def lto_wanted() -> bool:
                return True

            @staticmethod
            def libcxx_entry_path(arch: str, cache: str, libc_dir: str, lto: bool) -> str:
                seen.append(lto)
                return "/entry"
        self.assertEqual(llvm_config.host_libcxx(Build, "/libc"), "/entry")
        self.assertEqual(seen, [True])


class DarwinRecipeTests(unittest.TestCase):
    """The macOS path's cmake arguments and entry, built on any host (no real build)."""

    def args(self, lto: bool = False) -> list[str]:
        with unittest.mock.patch.object(cbuild, "find_tools", return_value=cbuild.Tools("/cc", "/ar", "/ranlib")):
            return llvm_static_build.darwin_cmake_args("aarch64", "/src", "/inst", "/rt", "/ninja", lto)

    def defines(self, args: list[str]) -> dict[str, str]:
        return dict(a[2:].split("=", 1) for a in args if a.startswith("-D"))

    def test_options_are_linuxs_with_macos_overrides(self) -> None:
        mac = dict(llvm_static_build.options(llvm_static_build.DARWIN))
        linux = dict(llvm_static_build.options(llvm_static_build.LINUX))
        self.assertEqual(linux, dict(llvm_static_build.OPTIONS))
        self.assertEqual(mac["LLVM_ENABLE_PIC"], "ON")
        self.assertEqual(mac["LLVM_BUILD_STATIC"], "OFF")
        self.assertEqual(mac["LIBCLANG_BUILD_STATIC"], "ON")
        self.assertEqual(mac["LLVM_TARGETS_TO_BUILD"], linux["LLVM_TARGETS_TO_BUILD"])
        for off in ("LLVM_ENABLE_ZLIB", "LLVM_ENABLE_ZSTD", "LLVM_ENABLE_LIBXML2"):
            self.assertEqual(mac[off], "OFF")

    def test_stage2_links_the_entrys_libcxx_not_the_sdks(self) -> None:
        d = self.defines(self.args())
        self.assertEqual(d["CMAKE_OSX_ARCHITECTURES"], "arm64")
        self.assertEqual(d["CMAKE_OSX_DEPLOYMENT_TARGET"], llvm_static_build.targets.MACOS_MIN)
        self.assertIn("-nostdinc++ -isystem/rt/include/c++/v1", d["CMAKE_CXX_FLAGS"])
        self.assertEqual(d["CMAKE_CXX_STANDARD_LIBRARIES"].split(),
                         ["-nostdlib++", "/rt/lib/libc++.a", "/rt/lib/libc++abi.a"])
        self.assertNotIn("CMAKE_EXE_LINKER_FLAGS", d)  # no -static, no LLVM-libc start files
        self.assertNotIn("LLVM_HOST_TRIPLE", d)
        self.assertNotIn("-flto", " ".join(self.args()))

    def test_lto_compiles_bitcode_and_archives_it(self) -> None:
        d = self.defines(self.args(lto=True))
        self.assertIn("-flto=full", d["CMAKE_C_FLAGS"])
        self.assertIn("-flto=full", d["CMAKE_CXX_FLAGS"])
        self.assertEqual((d["CMAKE_AR"], d["CMAKE_RANLIB"]), ("/ar", "/ranlib"))

    def test_stage1_is_a_static_libcxx_runtimes_build(self) -> None:
        args = llvm_static_build.darwin_runtime_args("aarch64", "/src", "/rt", "/ninja", False)
        self.assertEqual(args[args.index("-S") + 1], "/src/runtimes")
        d = self.defines(args)
        self.assertEqual(d["LLVM_ENABLE_RUNTIMES"], "libcxxabi;libcxx")
        for off in ("LIBCXX_ENABLE_SHARED", "LIBCXXABI_ENABLE_SHARED"):
            self.assertEqual(d[off], "OFF")
        self.assertEqual(d["CMAKE_INSTALL_PREFIX"], "/rt")

    def test_the_macos_entry_is_its_own(self) -> None:
        mac = llvm_static_build.recipe_hash("aarch64", "", "", "clang 22", False, llvm_static_build.DARWIN)
        linux = llvm_static_build.recipe_hash("aarch64", "", "", "clang 22", False)
        self.assertNotEqual(mac, linux)
        name = llvm_static_build.entry_name("aarch64", mac, True, llvm_static_build.DARWIN)
        self.assertTrue(name.startswith(llvm_static_build.PREFIX))  # tools/llvm_config.py is_static_entry
        self.assertIn("-aarch64-macos-lto-", name)
        self.assertIn("arm64-apple-macosx", llvm_static_build.recipe_text("aarch64", "", "", "c", False, "darwin"))

    def test_the_macos_entry_holds_its_runtime_and_libclang(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for rel in llvm_static_build.REQUIRED:
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                open(os.path.join(d, rel), "w").close()
            self.assertEqual(llvm_static_build.check_entry(d, llvm_static_build.LINUX), "")
            self.assertIn("libc++.a", llvm_static_build.check_entry(d, llvm_static_build.DARWIN))

    def test_charmi_links_the_entrys_libcxx_by_path(self) -> None:
        self.assertEqual(llvm_config.darwin_static_runtime_words("/e/lib"),
                         ["-nostdlib++", "/e/lib/libc++.a", "/e/lib/libc++abi.a"])


def host_entry() -> str:
    if not sys.platform.startswith("linux"):
        return ""
    return llvm_config.static_entry()


@unittest.skipUnless(host_entry(), "no tools/llvm_static_build.py entry (make vendored)")
class EntryTests(unittest.TestCase):
    def test_llvm_config_is_a_static_program_that_runs(self) -> None:
        config = os.path.join(host_entry(), "bin", "llvm-config")
        static = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "check_static.py"), config],
                                capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(static.returncode, 0, static.stdout + static.stderr)
        out = subprocess.run([config, "--version"], capture_output=True, text=True, timeout=TIMEOUT, check=True)
        self.assertTrue(out.stdout.startswith(llvm_libc_build.LLVM_VERSION.split("git")[0]))

    def test_link_words_name_libcxx_not_libstdcxx(self) -> None:
        words = llvm_config.link_words(llvm_config.find_config() or "", "static")
        self.assertTrue(any(w.endswith("libc++.a") for w in words))
        self.assertFalse(any("libstdc++" in w or w in ("-lstdc++", "-lc", "-lm") for w in words))
        self.assertTrue(llvm_config.is_static_entry(llvm_config.find_config() or ""))
        libdirs = {os.path.realpath(w[2:]) for w in words if w.startswith("-L")}
        self.assertIn(os.path.realpath(os.path.join(host_entry(), "lib")), libdirs)  # the entry is on no search path

    def test_probe_words_build_a_static_c_program_over_llvm_libc(self) -> None:
        # wasm_bootstrap.sh's C facts are LLVM-libc's: glibc's would name its own errno and addchdir_np
        head, tail = llvm_config.probe_words(True), llvm_config.probe_words(False)
        self.assertIn("-nostdinc", head)
        with tempfile.TemporaryDirectory() as d:
            src, exe = os.path.join(d, "p.c"), os.path.join(d, "p")
            with open(src, "w", encoding="utf-8") as f:
                f.write("#include <errno.h>\n#include <stdio.h>\nint main(void) { errno = 0; puts(\"ok\"); return 0; }\n")
            cc = subprocess.run([cbuild.find_clang(), *head, src, "-o", exe, *tail], capture_output=True, text=True,
                                timeout=TIMEOUT)
            self.assertEqual(cc.returncode, 0, cc.stderr)
            self.assertEqual(subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT).stdout, "ok\n")
            static = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "check_static.py"), exe],
                                    capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(static.returncode, 0, static.stdout + static.stderr)


if __name__ == "__main__":
    unittest.main()
