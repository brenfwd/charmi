"""The magic-number check of the new compiler (tools/magic_numbers.py)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import magic_numbers as mn  # noqa: E402


def numbers(text: str, rel: str = "a/b.charmi") -> list[str]:
    return [f.split(": ", 1)[1] for f in mn.file_findings(rel, text)]


class Findings(unittest.TestCase):
    def test_numbers_in_code_and_patterns(self) -> None:
        text = "fn f(x: u32) u32 {\n    match x {\n        7 => 0x1F,\n        _ => x * 3 + 2.5,\n    }\n}\n"
        self.assertEqual(numbers(text), ["7", "0x1F", "3", "2.5"])

    def test_small_values_pass(self) -> None:
        self.assertEqual(numbers("fn f() i32 { g(0, 1, 2, -1, 0x0, 1.0, 2_u8, 0b10) }\n"), [])

    def test_lines_are_reported(self) -> None:
        self.assertEqual(mn.file_findings("a.charmi", "fn f() u32 {\n    g(10)\n}\n"), ["a.charmi:2: 10"])

    def test_struct_field_defaults_are_checked(self) -> None:
        self.assertEqual(numbers("const S = struct {\n    size: u32 = 64,\n}\n"), ["64"])

    def test_indexing_and_shifts_by_bits_are_checked(self) -> None:
        self.assertEqual(numbers("fn f() u32 { xs[5] + (y << 3) + ys()[4] }\n"), ["5", "3", "4"])


class Exempt(unittest.TestCase):
    def test_const_initializers(self) -> None:
        text = "const LIMIT: u32 = 4096\npub const MASKS = [\n    0xFF,\n    0xFF00,\n]\nconst X = f(3) + 7\n"
        self.assertEqual(numbers(text), [])

    def test_a_const_ends_with_its_line(self) -> None:
        self.assertEqual(numbers("fn f() u32 {\n    const K = 8\n    K * 9\n}\n"), ["9"])

    def test_a_type_body_is_checked_inside(self) -> None:
        text = "pub const S = struct {\n    const SIZE = 16\n    fn f() u32 { 17 }\n}\n"
        self.assertEqual(numbers(text), ["17"])

    def test_enum_discriminants(self) -> None:
        text = "const E = enum(u8) {\n    A = 3,\n    B = 0x40,\n    fn f() u8 { 5 }\n}\n"
        self.assertEqual(numbers(text), ["5"])

    def test_array_lengths_in_types(self) -> None:
        self.assertEqual(numbers("fn f(a: [16]u8, b: &[4][3]u32, c: ?[8]?u8) void {}\n"), [])

    def test_attribute_arguments(self) -> None:
        self.assertEqual(numbers("@align(64)\nconst S = struct {}\nfn f() u32 { @as(u32, 7) }\n"), ["7"])

    def test_shifts_by_whole_bytes(self) -> None:
        self.assertEqual(numbers("fn f(x: u64) u64 { (x << 8) | (x >> 48) | (x >> 12) }\n"), ["12"])

    def test_test_code(self) -> None:
        text = 'test "t" {\n    expect f(5) == 25\n}\npub(test) fn g() u32 { 7 }\nfn h() u32 { 9 }\n'
        self.assertEqual(numbers(text), ["9"])

    def test_a_test_function_with_a_split_signature(self) -> None:
        text = "pub(test) fn g(\n    a: u32,\n    b: u32,\n) u32 {\n    a * 7\n}\nfn h() u32 { 9 }\n"
        self.assertEqual(numbers(text), ["9"])

    def test_test_files(self) -> None:
        for rel in ("x/a_test.charmi", "x/suite.charmi", "x/build_suite.charmi", "x/testkit.charmi"):
            self.assertEqual(numbers("fn f() u32 { 7 }\n", rel), [], rel)

    def test_strings_comments_and_tuple_indexes(self) -> None:
        self.assertEqual(numbers('fn f() u32 { // 77\n    g("88", t.3)\n}\n'), [])


class Values(unittest.TestCase):
    def test_bases_suffixes_and_separators(self) -> None:
        self.assertEqual([mn.value(t) for t in ("0x1f", "0b101", "0o17", "1_000", "7u8", "2.5_f32", "1e3")],
                         [31, 5, 15, 1000, 7, 2.5, 1000.0])


if __name__ == "__main__":
    unittest.main()
