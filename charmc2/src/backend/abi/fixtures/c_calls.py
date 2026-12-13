#!/usr/bin/env python3
"""Checks, or rewrites, the expected cells of c_calls.tsv against a C compiler.

Each row of c_calls.tsv names a call: an `extern "c"` function type in the text form of `types.text` (its nominal
types are the items of c_types.txt), how many of its parameters are named (`-`: not variadic; otherwise the rest
are the arguments of one variadic call), the C declaration it stands for, and where every part travels on each
target.  The `test` blocks of backend/abi classify each row and compare the text they write with these cells.

    python3 c_calls.py           compare the file with what clang does; exit 1 on a difference
    python3 c_calls.py --write   rewrite the C declarations and the cells

How the cells are found, without modelling the code generator: for every row the script writes a C caller that
passes a distinct global variable as each argument and stores the result into another global, compiles it with
clang for each target, and follows each global's bytes through the caller's assembly into argument registers,
outgoing stack slots, copies whose address is passed, and from the result registers into the result global.
clang's LLVM IR of the same caller gives the extension attributes (`signext`, `zeroext`).  The size and
alignment of a stack slot are the one fact the assembly does not show; they are the platform documents' rule
(`slot` below), and the script checks that every observed offset agrees with it.

Cell grammar (one cell per target):

    cell   = [ param { " " param } " " ] "->" " " result [ " al=" digits ] [ " va=" part ]
    param  = "-" | part { "," part }                 `-`: zero-sized, nothing is passed
    result = "-" | part { "," part } | "*" loc       `*loc`: the hidden result pointer travels in loc
    part   = loc "<" offset "," bytes ">" [ ext ]     bytes of the value from `offset` travel in loc
           | "*" loc                                 a pointer to a copy the caller made travels in loc
    loc    = "i" k | "f" k                           integer or float argument register k (result register k
                                                     in a result; on wasm32, k is the parameter index)
           | "s" offset ":" size "@" align           a stack slot, from the stack pointer at the call (in the
                                                     variadic buffer for wasm32's variadic arguments)
           | "x"                                     the dedicated result-pointer register (AAPCS64's x8)
    ext    = "s" | "z"                               the caller sign- or zero-extends to 32 bits
           | "n"                                     a 64-bit integer passed as wasm32's 32-bit size_t

`al=N` is the number of float registers a System V variadic call uses, set in `al`; `va=*loc` is where the
pointer to wasm32's buffer of variadic arguments travels.
"""

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "c_calls.tsv")
TYPES = os.path.join(HERE, "c_types.txt")
TARGETS = {
    "x86_64-linux": "x86_64-unknown-linux-gnu",
    "aarch64-linux": "aarch64-unknown-linux-gnu",
    "aarch64-macos": "arm64-apple-macos11",
    "wasm32-wasi": "wasm32-unknown-wasi",
}
C_OF = {
    "bool": "_Bool",
    "i8": "signed char",
    "u8": "unsigned char",
    "i16": "short",
    "u16": "unsigned short",
    "i32": "int",
    "u32": "unsigned int",
    "i64": "long long",
    "u64": "unsigned long long",
    "i128": "__int128",
    "u128": "unsigned __int128",
    "usize": "unsigned long long",
    "isize": "long long",
    "f32": "float",
    "f64": "double",
}
# In a signature `usize` and `isize` are C's `size_t` and `ssize_t` (spec 10.4); in a field they are 64 bits.
C_OF_PARAM = {**C_OF, "usize": "__SIZE_TYPE__", "isize": "__PTRDIFF_TYPE__"}
FLOATS = {"f32": 4, "f64": 8}


# ---- the types ----


def split_top(text: str) -> list[str]:
    """Splits at the commas that are not inside brackets."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    if text[start:].strip():
        parts.append(text[start:].strip())
    return parts


class Defs:
    """The items of c_types.txt: name -> (kind, fields or tag), kind one of struct, packed, union, enum."""

    def __init__(self, path: str):
        self.items: dict[str, tuple[str, list[str]]] = {}
        self.order: list[str] = []
        item = re.compile(r"^(@repr\(c(, packed)?\) )?(struct|union|enum\((\w+)\)) c::(\w+) \{(.*)\}$")
        with open(path, encoding="utf-8") as text:
            for line in text.read().splitlines():
                if not line.strip() or line.startswith("//"):
                    continue
                found = item.match(line)
                if not found:
                    raise SystemExit(f"c_types.txt: not an item this script knows: {line}")
                name = found.group(5)
                if found.group(4):
                    self.items[name] = ("enum", [found.group(4)])
                else:
                    kind = "packed" if found.group(2) else found.group(3)
                    fields = [f.split(":", 1)[1].strip() for f in split_top(found.group(6))]
                    self.items[name] = (kind, fields)
                self.order.append(name)

    def c_type(self, ty: str, param: bool) -> str:
        """The C spelling of a type of the text form."""
        ty = re.sub(r"^(union|enum) ", "", ty)
        if ty.startswith("?"):
            return self.c_type(ty[1:], param)
        if ty.startswith("*"):
            return "void *"
        if ty.startswith('extern "c" fn'):
            return "FnPtr"
        if ty.startswith("c::"):
            return f"T_{ty[3:]}"
        if ty == "void":
            return "void"
        return (C_OF_PARAM if param else C_OF)[ty]

    def typedef(self, name: str) -> str:
        kind, fields = self.items[name]
        if kind == "enum":
            return f"typedef {C_OF[fields[0]]} T_{name};"
        members = []
        for index, field in enumerate(fields):
            count = re.match(r"^\[(\d+)\](.*)$", field)
            element = count.group(2) if count else field
            members.append(f"{self.c_type(element, False)} f{index}" + (f"[{count.group(1)}]" if count else "") + ";")
        keyword = "union" if kind == "union" else "struct"
        attribute = " __attribute__((packed))" if kind == "packed" else ""
        return f"typedef {keyword}{attribute} {{ {' '.join(members)} }} T_{name};"

    def float_members(self, ty: str) -> tuple[str, int] | None:
        """A homogeneous floating-point aggregate's float type and member count (AAPCS64 5.9.5.1)."""
        found = self._floats(ty)
        return found if found and 1 <= found[1] <= 4 else None

    def _floats(self, ty: str) -> tuple[str, int] | None:
        ty = re.sub(r"^(union|enum) ", "", ty)
        count = re.match(r"^\[(\d+)\](.*)$", ty)
        if count:
            inner = self._floats(count.group(2))
            return (inner[0], inner[1] * int(count.group(1))) if inner else None
        if ty in FLOATS:
            return (ty, 1)
        if not ty.startswith("c::"):
            return None
        kind, fields = self.items[ty[3:]]
        if kind == "enum" or not fields:
            return None
        members = [self._floats(f) for f in fields]
        if any(m is None for m in members) or len({m[0] for m in members}) != 1:
            return None
        total = max(m[1] for m in members) if kind == "union" else sum(m[1] for m in members)
        return (members[0][0], total)


def parse_signature(text: str) -> tuple[list[str], str]:
    found = re.match(r'^extern "c" fn\((.*)\) (.*)$', text)
    if not found:
        raise SystemExit(f"c_calls.tsv: not an extern \"c\" fn type: {text}")
    # The parameters end at the `)` that closes the list, which may hold `fn() void` types.
    depth = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                params, result = text[len('extern "c" fn(') : index], text[index + 2 :]
                return split_top(params), result
    raise SystemExit(f"c_calls.tsv: unbalanced signature: {text}")


# ---- the C program ----


def c_name(row: str) -> str:
    """The C name of the function of a row (a row's name may be a C keyword)."""
    return "f_" + row


def declaration(defs: Defs, name: str, params: list[str], result: str, fixed: int | None) -> str:
    named = params if fixed is None else params[:fixed]
    spelled = [defs.c_type(p, True) for p in named]
    if fixed is not None:
        spelled.append("...")
    return f"{defs.c_type(result, True)} {name}({', '.join(spelled) or 'void'});"


def program(defs: Defs, rows: list[list[str]]) -> str:
    lines = ["typedef void (*FnPtr)(void);"] + [defs.typedef(name) for name in defs.order]
    for name in defs.order:
        lines.append(f"const unsigned long long Z_{name}[] = {{ sizeof(T_{name}), _Alignof(T_{name}) }};")
    for row, signature, fixed, *_ in rows:
        name = c_name(row)
        params, result = parse_signature(signature)
        count = None if fixed == "-" else int(fixed)
        lines.append(declaration(defs, name, params, result, count))
        for index, param in enumerate(params):
            lines.append(f"extern {defs.c_type(param, True)} {name}_a{index};")
        args = ", ".join(f"{name}_a{i}" for i in range(len(params)))
        if result == "void":
            lines.append(f"void call_{name}(void) {{ {name}({args}); }}")
        else:
            lines.append(f"extern {defs.c_type(result, True)} {name}_r;")
            lines.append(f"void call_{name}(void) {{ {name}_r = {name}({args}); }}")
    return "\n".join(lines) + "\n"


def clang(triple: str, source: str, ir: bool) -> str:
    command = ["clang", f"--target={triple}", "-std=c23", "-fno-stack-protector", "-ffreestanding", "-nostdinc", "-O1", "-S", "-x", "c", "-", "-o", "-"]
    if ir:
        command.insert(-5, "-emit-llvm")
    if triple.startswith("x86_64"):
        # Direct addresses, and stores to the outgoing area instead of pushes.
        command[1:1] = ["-fno-pic", "-mllvm", "-no-x86-call-frame-opt"]
    done = subprocess.run(command, input=source, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"clang --target={triple} failed:\n{done.stderr}")
    return done.stdout


# ---- values followed through the assembly ----


class Bytes:
    """What a register or a stretch of memory holds: pieces `(symbol, offset, size, at)`, each `size` bytes of the
    global `symbol` from `offset`, held from byte `at` on.  The result registers after the call are the pseudo
    globals `RET:<loc>`."""

    def __init__(self, pieces=()):
        self.pieces = [piece for piece in pieces if piece[2] > 0]

    def union(self, other: "Bytes") -> "Bytes":
        return Bytes(self.pieces + other.pieces)

    def slice(self, start: int, length: int) -> "Bytes":
        """The bytes from `start` for `length`, moved to byte 0."""
        out = []
        for symbol, offset, size, at in self.pieces:
            low, high = max(at, start), min(at + size, start + length)
            if low < high:
                out.append((symbol, offset + low - at, high - low, low - start))
        return Bytes(out)

    def shifted(self, delta: int) -> "Bytes":
        """The bytes moved up by `delta` (down when negative; what falls below byte 0 is lost)."""
        if delta < 0:
            return self.slice(-delta, 1 << 20)
        return Bytes([(s, o, z, a + delta) for s, o, z, a in self.pieces])


def as_bytes(value) -> Bytes:
    return value if isinstance(value, Bytes) else Bytes()


class Addr:
    """An address: of a global (`base` its name) or in the caller's frame (`base` "SP"), plus an offset."""

    def __init__(self, base: str, offset: int):
        self.base, self.offset = base, offset

    def plus(self, delta: int) -> "Addr":
        return Addr(self.base, self.offset + delta)


class Call:
    """What a caller's assembly does around its call: the argument locations and their values, the frame's
    contents at the call, the stores of result registers into the result global, and `al`."""

    def __init__(self, result_symbol: str):
        self.result_symbol = result_symbol
        self.args: list[tuple[str, object]] = []
        self.frame: dict[int, tuple[str, int, int]] = {}  # frame offset -> (symbol, offset, size)
        self.frame_addresses: dict[int, Addr] = {}  # frame offset -> an address stored there
        self.results: list[tuple[str, int, int]] = []  # (loc, offset in the result, bytes)
        self.al = None
        self.sp = 0  # the frame offset of the stack pointer at the call
        self.after = False

    def read(self, address, width: int):
        """What a load of `width` bytes from `address` gives."""
        if not isinstance(address, Addr):
            return None
        if address.base != "SP":
            return Bytes([(address.base, address.offset, width, 0)])
        pieces = []
        for at, (symbol, offset, size) in self.frame.items():
            low, high = max(at, address.offset), min(at + size, address.offset + width)
            if low < high:
                pieces.append((symbol, offset + low - at, high - low, low - address.offset))
        if not pieces and address.offset in self.frame_addresses:
            return self.frame_addresses[address.offset]
        return Bytes(pieces)

    def store(self, value, address, width: int) -> None:
        """A store of `width` bytes of `value` at `address`."""
        if not isinstance(address, Addr):
            raise SystemExit("c_calls: a store to an address this script cannot follow")
        if address.base == "SP" and not self.after:
            for at in [a for a, (_, _, size) in self.frame.items() if address.offset <= a and a + size <= address.offset + width]:
                del self.frame[at]
            if isinstance(value, Addr):
                self.frame_addresses[address.offset] = value
                return
            for symbol, offset, size, at in as_bytes(value).slice(0, width).pieces:
                self.frame[address.offset + at] = (symbol, offset, size)
        elif address.base == self.result_symbol and self.after:
            for symbol, _, size, at in as_bytes(value).slice(0, width).pieces:
                if symbol.startswith("RET:"):
                    self.results.append((symbol[4:], address.offset + at, size))


def results_of(locs: list[str], width: int) -> dict[str, Bytes]:
    return {loc: Bytes([(f"RET:{name}", 0, width, 0)]) for loc, name in locs}


X86_INT = ["rdi", "rsi", "rdx", "rcx", "r8", "r9"]
X86_ALIASES = {
    "rax": ["eax", "ax", "al"], "rbx": ["ebx", "bx", "bl"], "rcx": ["ecx", "cx", "cl"], "rdx": ["edx", "dx", "dl"],
    "rsi": ["esi", "si", "sil"], "rdi": ["edi", "di", "dil"], "rbp": ["ebp", "bp", "bpl"], "rsp": ["esp", "sp", "spl"],
}
X86_CANON = {alias: full for full, aliases in X86_ALIASES.items() for alias in aliases + [full]}
for _n in range(8, 16):
    for _suffix in ["", "d", "w", "b"]:
        X86_CANON[f"r{_n}{_suffix}"] = f"r{_n}"
for _n in range(16):
    for _prefix in ["xmm", "ymm", "zmm"]:
        X86_CANON[f"{_prefix}{_n}"] = f"xmm{_n}"
X86_WIDTH = {"q": 8, "l": 4, "w": 2, "b": 1}
X86_REG_WIDTH = {"r": 8, "e": 4}


def x86_width(op: str, other: str) -> int:
    """The bytes a move transfers; `other` is its register operand."""
    if op in ("movsd",):
        return 8
    if op in ("movss", "movd"):
        return 4
    if op in ("movups", "movaps", "movdqu", "movdqa", "movapd", "movupd"):
        return 16
    if op in ("movlps", "movhps", "movq", "movlpd") and other.startswith("%xmm"):
        return 8
    found = re.match(r"^mov[sz]([bwl])[wlq]$", op) or re.match(r"^mov([bwlq])$", op)
    if found:
        return X86_WIDTH[found.group(1)]
    raise SystemExit(f"c_calls: an x86 move this script does not know: {op}")


def x86_reg(text: str) -> str:
    return X86_CANON[text.lstrip("%")]


def x86_call(lines: list[str], callee: str, result_symbol: str) -> Call:
    regs: dict[str, object] = {}
    call = Call(result_symbol)

    def memory(text: str):
        """The address a memory operand names; None for a register or an immediate."""
        found = re.match(r"^([\w.]+)?([+-]\d+)?\(%rip\)$", text)
        if found:
            return Addr(found.group(1), int(found.group(2) or 0))
        found = re.match(r"^(-?\d+)?\(%(\w+)\)$", text)
        if found:
            base = Addr("SP", 0) if found.group(2) == "rsp" else regs.get(x86_reg(found.group(2)))
            return base.plus(int(found.group(1) or 0)) if isinstance(base, Addr) else None
        return None

    for line in lines:
        parts = line.split(None, 1)
        op = parts[0]
        operands = split_top(parts[1].split("#")[0]) if len(parts) > 1 else []
        if op in ("callq", "call", "jmp"):
            if operands[0].split("@")[0] != callee:
                raise SystemExit(f"c_calls: {callee}: a call of {operands[0]}")
            call.args += [(f"i{k}", regs[r]) for k, r in enumerate(X86_INT) if r in regs]
            call.args += [(f"f{k}", regs[f"xmm{k}"]) for k in range(8) if f"xmm{k}" in regs]
            call.al = regs.get("rax") if isinstance(regs.get("rax"), int) else None
            regs = results_of([("rax", "i0"), ("rdx", "i1")], 8) | results_of([("xmm0", "f0"), ("xmm1", "f1")], 16)
            call.after = True
        elif op in ("retq", "ret", "nop") or (op in ("subq", "addq") and operands[1] == "%rsp"):
            continue
        elif op in ("pushq", "popq") and not call.after and op == "pushq" and operands[0].startswith("%"):
            # Only the frame's alignment: a push before the outgoing area is written.
            continue
        elif op == "popq" and call.after:
            continue
        elif op.startswith("xor") and operands[0] == operands[1]:
            regs[x86_reg(operands[1])] = 0
        elif op.startswith(("shl", "shr")) and operands[0].startswith("$"):
            bits = int(operands[0][1:], 0)
            dst = x86_reg(operands[1])
            regs[dst] = as_bytes(regs.get(dst)).shifted((bits if op.startswith("shl") else -bits) // 8)
        elif op.startswith("and") and operands[0].startswith("$"):
            continue
        elif op.startswith("or") and operands[0].startswith("%"):
            dst = x86_reg(operands[1])
            regs[dst] = as_bytes(regs.get(dst)).union(as_bytes(regs.get(x86_reg(operands[0]))))
        elif op in ("movlhps", "unpcklpd", "punpcklqdq"):
            dst = x86_reg(operands[1])
            high = as_bytes(regs.get(x86_reg(operands[0]))).slice(0, 8).shifted(8)
            regs[dst] = as_bytes(regs.get(dst)).slice(0, 8).union(high)
        elif op == "unpcklps":
            dst, src = as_bytes(regs.get(x86_reg(operands[1]))), as_bytes(regs.get(x86_reg(operands[0])))
            lanes = [dst.slice(0, 4), src.slice(0, 4), dst.slice(4, 4), src.slice(4, 4)]
            merged = Bytes()
            for index, lane in enumerate(lanes):
                merged = merged.union(lane.shifted(4 * index))
            regs[x86_reg(operands[1])] = merged
        elif op.startswith("lea"):
            regs[x86_reg(operands[1])] = memory(operands[0])
        elif op.startswith("mov"):
            src, dst = operands
            if src.startswith("$"):
                regs[x86_reg(dst)] = int(src[1:], 0)
            elif "@GOTPCREL" in src:
                regs[x86_reg(dst)] = Addr(src.split("@")[0], 0)
            elif src.startswith("%") and dst.startswith("%"):
                value = Addr("SP", 0) if src == "%rsp" else regs.get(x86_reg(src))
                regs[x86_reg(dst)] = value.slice(0, x86_width(op, src)) if isinstance(value, Bytes) and op not in ("movaps", "movapd", "movdqa") else value
            elif src.startswith("%"):
                call.store(regs.get(x86_reg(src)), memory(dst), x86_width(op, src))
            else:
                regs[x86_reg(dst)] = call.read(memory(src), x86_width(op, dst))
        else:
            raise SystemExit(f"c_calls: {callee}: an instruction this script does not follow: {line}")
    return call


ARM_WIDTH = {"x": 8, "w": 4, "s": 4, "d": 8, "q": 16, "h": 2, "b": 1, "v": 16}
ARM_LOAD_WIDTH = {"ldrb": 1, "ldrsb": 1, "ldrh": 2, "ldrsh": 2, "ldurb": 1, "ldurh": 2, "ldursb": 1, "ldursh": 2, "ldrsw": 4, "ldursw": 4}
ARM_STORE_WIDTH = {"strb": 1, "strh": 2, "sturb": 1, "sturh": 2}
ARM_LANE = {"b": 1, "h": 2, "s": 4, "d": 8}


def arm_reg(name: str) -> str:
    """`x3`/`w3` -> `x3`; `s2`/`d2`/`q2`/`v2.2s` -> `v2`; `sp` as it is."""
    name = name.split(".")[0]
    if name in ("sp", "xzr", "wzr"):
        return name
    return ("x" if name[0] in "xw" else "v") + name[1:]


def arm_operands(text: str) -> list[str]:
    """The operands of an instruction, a memory operand `[x8, #8]` kept whole."""
    joined, buffer = [], ""
    for item in split_top(text):
        if buffer:
            buffer += ", " + item
            if "]" in item:
                joined.append(buffer)
                buffer = ""
        elif item.startswith("[") and "]" not in item:
            buffer = item
        else:
            joined.append(item)
    return joined


def arm_symbol(text: str) -> str:
    return re.sub(r"^:(got:|got_lo12:|lo12:)?|@(GOTPAGE|GOTPAGEOFF|PAGE|PAGEOFF)$|^_", "", text)


def arm_call(lines: list[str], callee: str, result_symbol: str) -> Call:
    regs: dict[str, object] = {"sp": Addr("SP", 0)}
    call = Call(result_symbol)

    def address(text: str):
        """`[base]`, `[base, #imm]` or `[base, :lo12:sym]`: the address, and whether it is a GOT entry's."""
        inner = [t.strip() for t in text.strip("[]!").split(",")]
        base = regs.get(arm_reg(inner[0]))
        if len(inner) == 1:
            return base, False
        if inner[1].startswith("#"):
            return (base.plus(int(inner[1][1:], 0)) if isinstance(base, Addr) else None), False
        return Addr(arm_symbol(inner[1]), 0), "got" in inner[1].lower()

    def lane(text: str) -> tuple[str, int, int]:
        """`v0.s[1]`: the register, the lane's first byte and its size."""
        found = re.match(r"^(v\d+)\.([bhsd])\[(\d+)\]$", text)
        size = ARM_LANE[found.group(2)]
        return found.group(1), int(found.group(3)) * size, size

    for line in lines:
        parts = line.split(None, 1)
        op = parts[0]
        if op.endswith(":") or op.startswith("."):
            continue
        operands = arm_operands(re.split(r"\s(?://|;)", parts[1])[0]) if len(parts) > 1 else []
        if op in ("bl", "b"):
            if arm_symbol(operands[0]) != callee:
                raise SystemExit(f"c_calls: {callee}: a call of {operands[0]}")
            call.args += [(f"i{k}", regs[f"x{k}"]) for k in range(8) if f"x{k}" in regs]
            call.args += [(f"f{k}", regs[f"v{k}"]) for k in range(8) if f"v{k}" in regs]
            if isinstance(regs.get("x8"), Addr):
                call.args.append(("x", regs["x8"]))
            call.sp = regs["sp"].offset
            regs = results_of([(f"x{k}", f"i{k}") for k in range(4)], 8) | results_of([(f"v{k}", f"f{k}") for k in range(4)], 16)
            regs["sp"] = Addr("SP", call.sp)
            call.after = True
        elif op == "ret":
            break
        elif op == "nop":
            continue
        elif op == "adrp":
            regs[arm_reg(operands[0])] = Addr(arm_symbol(operands[1]), 0)
        elif op in ("add", "sub") and len(operands) == 3:
            base = regs.get(arm_reg(operands[1]))
            if operands[2].startswith("#"):
                delta = int(operands[2][1:], 0) * (1 if op == "add" else -1)
                regs[arm_reg(operands[0])] = base.plus(delta) if isinstance(base, Addr) else None
            else:
                regs[arm_reg(operands[0])] = Addr(arm_symbol(operands[2]), 0)
        elif op in ("mov", "ins") and "[" in operands[0]:
            reg, start, size = lane(operands[0])
            src, src_start, _ = lane(operands[1])
            kept = as_bytes(regs.get(reg))
            kept = kept.slice(0, start).union(kept.slice(start + size, 16).shifted(start + size))
            regs[reg] = kept.union(as_bytes(regs.get(src)).slice(src_start, size).shifted(start))
        elif op in ("mov", "fmov") and len(operands) == 2:
            if operands[1].startswith("#"):
                regs[arm_reg(operands[0])] = None
            else:
                value = regs.get(arm_reg(operands[1]))
                width = ARM_WIDTH.get(operands[0][0], 16)
                regs[arm_reg(operands[0])] = value.slice(0, width) if isinstance(value, Bytes) else value
        elif op == "zip1":
            size = ARM_LANE[operands[0].split(".")[1][-1]]
            first, second = as_bytes(regs.get(arm_reg(operands[1]))), as_bytes(regs.get(arm_reg(operands[2])))
            merged = Bytes()
            for index in range(16 // size // 2):
                merged = merged.union(first.slice(index * size, size).shifted(2 * index * size))
                merged = merged.union(second.slice(index * size, size).shifted((2 * index + 1) * size))
            regs[arm_reg(operands[0])] = merged
        elif op == "orr" and not operands[2].startswith("#"):
            shift = int(operands[3].split("#")[1]) // 8 if len(operands) > 3 else 0
            first, second = as_bytes(regs.get(arm_reg(operands[1]))), as_bytes(regs.get(arm_reg(operands[2])))
            regs[arm_reg(operands[0])] = first.union(second.shifted(shift))
        elif op == "bfi":
            lsb, width = int(operands[2][1:]) // 8, int(operands[3][1:]) // 8
            dst = as_bytes(regs.get(arm_reg(operands[0])))
            regs[arm_reg(operands[0])] = dst.union(as_bytes(regs.get(arm_reg(operands[1]))).slice(0, width).shifted(lsb))
        elif op in ("lsl", "lsr") and operands[2].startswith("#"):
            bits = int(operands[2][1:], 0)
            regs[arm_reg(operands[0])] = as_bytes(regs.get(arm_reg(operands[1]))).shifted((bits if op == "lsl" else -bits) // 8)
        elif op in ("sxtb", "sxth", "sxtw", "uxtb", "uxth") or (op == "and" and operands[2].startswith("#")):
            # An extension or a mask keeps the bytes it came from.
            regs[arm_reg(operands[0])] = regs.get(arm_reg(operands[1]))
        elif op.startswith("ld"):
            count = 2 if op.startswith("ldp") else 1
            where, got = address(operands[count])
            for index in range(count):
                reg = operands[index]
                width = ARM_LOAD_WIDTH.get(op, ARM_WIDTH[reg[0]])
                if got:
                    regs[arm_reg(reg)] = where
                else:
                    regs[arm_reg(reg)] = call.read(where.plus(index * width) if isinstance(where, Addr) else None, width)
        elif op.startswith("st"):
            count = 2 if op.startswith("stp") else 1
            where, _ = address(operands[count])
            for index in range(count):
                reg = operands[index]
                if arm_reg(reg) in ("x29", "x30"):
                    continue
                width = ARM_STORE_WIDTH.get(op, ARM_WIDTH[reg[0]])
                call.store(regs.get(arm_reg(reg)), where.plus(index * width) if isinstance(where, Addr) else None, width)
        else:
            raise SystemExit(f"c_calls: {callee}: an instruction this script does not follow: {line}")
    return call


WASM_WIDTH = {"i32": 4, "i64": 8, "f32": 4, "f64": 8}


def wasm_call(lines: list[str], callee: str, result_symbol: str, functypes: dict) -> Call:
    stack: list[object] = []
    locals_: dict[int, object] = {}
    call = Call(result_symbol)

    def add(a, b):
        if isinstance(a, int) and isinstance(b, int):
            return a + b
        if isinstance(a, Addr) and isinstance(b, int):
            return a.plus(b)
        if isinstance(b, Addr) and isinstance(a, int):
            return b.plus(a)
        return None

    def memarg(text: str):
        """`OFFSET[:p2align=N]`, OFFSET a number, a symbol or `symbol+number`."""
        found = re.match(r"^([A-Za-z_][\w.]*)?\+?(-?\d+)?$", text.split(":")[0])
        if found.group(1):
            return Addr(found.group(1), int(found.group(2) or 0))
        return int(found.group(2) or 0)

    def width(op: str) -> int:
        sized = re.search(r"(?:load|store)(8|16|32)", op)
        return int(sized.group(1)) // 8 if sized else WASM_WIDTH[op.split(".")[0]]

    for line in lines:
        parts = line.split(None, 1)
        op, arg = parts[0], (parts[1].split("#")[0].strip() if len(parts) > 1 else "")
        if op.startswith(".") or op.endswith(":"):
            continue
        if op == "global.get":
            stack.append(Addr("SP", 0))
        elif op in ("global.set", "drop"):
            stack.pop()
        elif op == "local.get":
            stack.append(locals_.get(int(arg)))
        elif op == "local.set":
            locals_[int(arg)] = stack.pop()
        elif op == "local.tee":
            locals_[int(arg)] = stack[-1]
        elif op in ("i32.const", "i64.const"):
            stack.append(memarg(arg))
        elif op in ("f32.const", "f64.const"):
            stack.append(None)
        elif op in ("i32.add", "i32.sub"):
            b, a = stack.pop(), stack.pop()
            stack.append(add(a, b if op == "i32.add" else -b) if isinstance(b, int) or op == "i32.add" else None)
        elif re.match(r"^[if](32|64)\.load", op):
            stack.append(call.read(add(stack.pop(), memarg(arg)), width(op)))
        elif re.match(r"^[if](32|64)\.store", op):
            value = stack.pop()
            call.store(value, add(stack.pop(), memarg(arg)), width(op))
        elif op in ("call", "return_call"):
            if arg != callee:
                raise SystemExit(f"c_calls: {callee}: a call of {arg}")
            params, results = functypes[callee]
            values = stack[len(stack) - len(params) :]
            del stack[len(stack) - len(params) :]
            call.args += [(("f" if kind[0] == "f" else "i") + str(k), v) for k, (kind, v) in enumerate(zip(params, values))]
            stack += [Bytes([(f"RET:{'f' if kind[0] == 'f' else 'i'}{k}", 0, 8, 0)]) for k, kind in enumerate(results)]
            call.after = True
        elif op in ("end_function", "return"):
            continue
        else:
            raise SystemExit(f"c_calls: {callee}: an instruction this script does not follow: {line}")
    return call


def functions(asm: str) -> dict[str, list[str]]:
    """The instruction lines of every caller of an assembly listing, by name (without Mach-O's `_`)."""
    bodies, name = {}, None
    for line in asm.splitlines():
        text = line.strip()
        found = re.match(r"^_?(call_\w+):", line)
        if found:
            name = found.group(1)
            bodies[name] = []
        elif name and (text.startswith((".Lfunc_end", "Lfunc_end")) or text == "end_function"):
            name = None
        elif name and text and not text.startswith(("//", ";", "#")):
            bodies[name].append(text)
    return bodies


def wasm_functypes(asm: str) -> dict:
    types = {}
    for found in re.finditer(r"\.functype\s+(\w+) \((.*?)\) -> \((.*?)\)", asm):
        split = lambda text: [t.strip() for t in text.split(",") if t.strip()]
        types[found.group(1)] = (split(found.group(2)), split(found.group(3)))
    return types


# ---- from followed bytes to parts ----


def extensions(ir: str, name: str) -> tuple[dict[int, str], str]:
    """The `signext`/`zeroext` of each argument (by parameter index) and of the result of the call of `name`."""
    body = re.search(rf"define[^\n]*@call_{name}\(\)[^\n]*\{{\n(.*?)\n\}}", ir, re.S)
    if not body:
        raise SystemExit(f"c_calls: no IR for call_{name}")
    loads = dict(re.findall(rf"(%\w+) = load \w+, ptr @{name}_a(\d+)", body.group(1)))
    # A `bool` is loaded as a byte and narrowed: follow the value through its conversions.
    for found in re.finditer(r"(%\w+) = (?:trunc|zext|sext|icmp ne|and)(?: nuw| nsw)* \w+ (%\w+)", body.group(1)):
        if found.group(2) in loads:
            loads[found.group(1)] = loads[found.group(2)]
    found = re.search(rf"call ([^@]*)@{name}\((.*)\)", body.group(1))
    if not found:
        return {}, ""
    ext = lambda attrs: "s" if "signext" in attrs else "z" if "zeroext" in attrs else ""
    args = {}
    for arg in split_top(found.group(2)):
        value = arg.split()[-1]
        if value in loads and ext(arg):
            args[int(loads[value])] = ext(arg)
    return args, ext(found.group(1))


class Facts:
    """Sizes, alignments and shapes of the C types on one target."""

    def __init__(self, defs: Defs, ir: str, pointer: int, target: str):
        self.defs, self.pointer, self.target = defs, pointer, target
        self.sizes = {}
        for found in re.finditer(r"^@Z_(\w+) = .*\[i64 (\d+), i64 (\d+)\]", ir, re.M):
            self.sizes[found.group(1)] = (int(found.group(2)), int(found.group(3)))

    def size_align(self, ty: str) -> tuple[int, int]:
        ty = re.sub(r"^(union|enum) ", "", ty)
        if ty.startswith("c::"):
            return self.sizes[ty[3:]]
        if ty.startswith(("*", "?", 'extern "c"')):
            return (self.pointer, self.pointer)
        if ty in ("usize", "isize") and self.target == "wasm32-wasi":
            return (4, 4)
        if ty in ("i128", "u128"):
            return (16, 16)
        size = {"bool": 1, "i8": 1, "u8": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4, "f32": 4}.get(ty, 8)
        return (size, size)

    def slot(self, ty: str, variadic: bool, pointer: bool) -> tuple[int, int]:
        """The size and alignment of the stack slot of a part, by the platform documents' rule."""
        ty = re.sub(r"^(union|enum) ", "", ty)
        size, align = (self.pointer, self.pointer) if pointer else self.size_align(ty)
        round8 = (size + 7) // 8 * 8
        hfa = None if pointer else self.defs.float_members(ty)
        if self.target == "x86_64-linux":
            return (round8, max(8, align))
        if self.target == "aarch64-linux" or (self.target == "aarch64-macos" and variadic):
            return (round8, 16 if align == 16 else 8)
        if self.target == "aarch64-macos" and ty.startswith("c::") and not pointer:
            return (size, FLOATS[hfa[0]]) if hfa else (round8, 16 if align == 16 else 8)
        return (size, align)


def owner(symbol: str, name: str) -> int | None:
    found = re.match(rf"^{name}_a(\d+)$", symbol)
    return int(found.group(1)) if found else None


class Placed:
    """Where the parts of one call went, by parameter."""

    def __init__(self, count: int):
        self.registers = [dict() for _ in range(count)]  # loc -> [(offset, size)]
        self.copies = [[] for _ in range(count)]  # locs of pointers to copies
        self.stack = [dict() for _ in range(count)]  # slot base -> [(offset, size)]
        self.result_pointer = None
        self.buffer_pointer = None


def place(call: Call, facts: Facts, name: str, params: list[str], fixed: int | None) -> Placed:
    placed = Placed(len(params))
    args = list(call.args)
    buffer = 0
    if fixed is not None and facts.target == "wasm32-wasi":
        placed.buffer_pointer, pointer = args.pop()
        buffer = pointer.offset
    else:
        buffer = call.sp
    # The frame regions whose address is passed: copies of arguments, or the result's temporary.
    copied: dict[int, int | None] = {}
    pointers = [(loc, v) for loc, v in args if isinstance(v, Addr) and v.base == "SP"]
    pointers += [(("stack", at), v) for at, v in call.frame_addresses.items() if v.base == "SP"]
    for loc, target in pointers:
        held = call.read(target, 1)
        index = owner(held.pieces[0][0], name) if isinstance(held, Bytes) and held.pieces else None
        if index is None:
            placed.result_pointer = loc
        else:
            placed.copies[index].append(loc if isinstance(loc, str) else ("stack", loc[1] - buffer))
            copied[target.offset] = index
    in_copy = lambda at: any(start <= at < start + facts.size_align(params[i])[0] for start, i in copied.items())
    for loc, value in args:
        for symbol, offset, size, _ in as_bytes(value).pieces:
            index = owner(symbol, name)
            if index is not None:
                placed.registers[index].setdefault(loc, []).append((offset, size))
    bases: list[dict[int, list]] = [dict() for _ in params]
    for at, (symbol, offset, size) in call.frame.items():
        index = owner(symbol, name)
        if index is not None and not in_copy(at) and at >= buffer:
            bases[index].setdefault(at - offset - buffer, []).append((offset, size))
    for index, by_base in enumerate(bases):
        if by_base:
            # A value copied through a temporary is in the frame twice: the outgoing slot is the lowest.
            lowest = min(by_base)
            placed.stack[index][lowest] = by_base[lowest]
    return placed


def span(pieces: list[tuple[int, int]]) -> tuple[int, int]:
    start = min(o for o, _ in pieces)
    return start, max(o + s for o, s in pieces) - start


def covered(pieces: list[tuple[int, int]], by: list[tuple[int, int]]) -> bool:
    return all(any(b <= o and o + s <= b + z for b, z in by) for o, s in pieces)


def param_text(facts: Facts, param: str, placed: Placed, index: int, variadic: bool, ext: str) -> str:
    suffix = ext + size_t(facts, param)
    entries = []
    stack_bytes = [piece for pieces in placed.stack[index].values() for piece in pieces]
    for base, pieces in placed.stack[index].items():
        start, length = span(pieces)
        size, align = facts.slot(param, variadic, False)
        check_aligned(base + start, align, param)
        entries.append((start, f"s{base + start}:{size}@{align}<{start},{length}>{suffix}"))
    for loc in placed.copies[index]:
        if isinstance(loc, tuple):
            size, align = facts.slot(param, variadic, True)
            check_aligned(loc[1], align, param)
            loc = f"s{loc[1]}:{size}@{align}"
        entries.append((-1, "*" + loc))
    for loc, pieces in placed.registers[index].items():
        # Registers that only carried bytes to a slot or into a copy are the caller's temporaries.
        if placed.copies[index] or (stack_bytes and covered(pieces, [span([p]) for p in stack_bytes])):
            continue
        start, length = span(pieces)
        entries.append((start, f"{loc}<{start},{length}>{suffix}"))
    return ",".join(text for _, text in sorted(entries)) or "-"


def result_text(call: Call, facts: Facts, placed: Placed, result: str, ext: str) -> str:
    if placed.result_pointer is not None:
        return "*" + placed.result_pointer
    if result == "void" or not call.results:
        return "-"
    size = facts.size_align(result)[0]
    by_loc: dict[str, list] = {}
    for loc, offset, length in call.results:
        by_loc.setdefault(loc, []).append((offset, length))
    rendered = []
    for loc, pieces in sorted(by_loc.items(), key=lambda item: span(item[1])[0]):
        start, length = span(pieces)
        rendered.append(f"{loc}<{start},{min(length, size - start)}>{ext}{size_t(facts, result)}")
    return ",".join(rendered)


def cell(call: Call, facts: Facts, name: str, params: list[str], result: str, fixed: int | None, ext, result_ext) -> str:
    placed = place(call, facts, name, params, fixed)
    texts = [
        param_text(facts, param, placed, index, fixed is not None and index >= fixed, ext.get(index, ""))
        for index, param in enumerate(params)
    ]
    text = " ".join(texts + ["->", result_text(call, facts, placed, result, result_ext)])
    if facts.target == "x86_64-linux" and fixed is not None:
        text += f" al={call.al}"
    if placed.buffer_pointer is not None:
        text += f" va=*{placed.buffer_pointer}"
    return text


def size_t(facts: Facts, ty: str) -> str:
    return "n" if facts.target == "wasm32-wasi" and ty in ("usize", "isize") else ""


def check_aligned(offset: int, align: int, param: str) -> None:
    if offset % align:
        raise SystemExit(f"c_calls: a {param} at stack offset {offset} breaks the slot rule's alignment {align}")


# ---- the table ----


def read_rows() -> tuple[list[str], list[list[str]]]:
    comments, rows = [], []
    with open(TABLE, encoding="utf-8") as table:
        for line in table.read().splitlines():
            if line.startswith("#") or not line.strip():
                comments.append(line)
            else:
                rows.append(line.split("\t"))
    return comments, rows


def measure(defs: Defs, rows: list[list[str]], target: str, triple: str) -> dict[str, str]:
    source = program(defs, rows)
    asm = clang(triple, source, ir=False)
    ir = clang(triple, source, ir=True)
    facts = Facts(defs, ir, 4 if target == "wasm32-wasi" else 8, target)
    bodies = functions(asm)
    types = wasm_functypes(asm)
    cells = {}
    for row, signature, fixed, *_ in rows:
        name = c_name(row)
        params, result = parse_signature(signature)
        count = None if fixed == "-" else int(fixed)
        lines = bodies[f"call_{name}"]
        if target == "x86_64-linux":
            call = x86_call(lines, name, f"{name}_r")
        elif target == "wasm32-wasi":
            call = wasm_call(lines, name, f"{name}_r", types)
        else:
            call = arm_call(lines, name, f"{name}_r")
        ext, result_ext = extensions(ir, name)
        cells[row] = cell(call, facts, name, params, result, count, ext, result_ext)
    return cells


def main() -> int:
    if not shutil.which("clang"):
        print("c_calls: no clang on PATH; nothing checked")
        return 0
    defs = Defs(TYPES)
    comments, rows = read_rows()
    if sys.argv[1:2] == ["--show"]:
        # `--show ROW TARGET`: the caller's assembly of one row, for reading a failure.
        row = [r for r in rows if r[0] == sys.argv[2]]
        asm = clang(TARGETS[sys.argv[3]], program(defs, row), ir=False)
        print("\n".join(functions(asm)[f"call_{c_name(sys.argv[2])}"]))
        return 0
    cells = {target: measure(defs, rows, target, triple) for target, triple in TARGETS.items()}
    fresh = []
    for name, signature, fixed, *_ in rows:
        params, result = parse_signature(signature)
        decl = declaration(defs, c_name(name), params, result, None if fixed == "-" else int(fixed))
        fresh.append([name, signature, fixed, decl] + [cells[t][name] for t in TARGETS])
    if "--write" in sys.argv[1:]:
        with open(TABLE, "w", encoding="utf-8") as table:
            table.write("\n".join(comments + ["\t".join(row) for row in fresh]) + "\n")
        print(f"c_calls: wrote {len(fresh)} rows")
        return 0
    wrong = [f"{old[0]}: the file says {old[3:]}, clang says {new[3:]}" for old, new in zip(rows, fresh) if old != new]
    for line in wrong:
        print("c_calls: " + line)
    print(f"c_calls: {len(fresh) - len(wrong)} of {len(fresh)} rows agree with clang")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
