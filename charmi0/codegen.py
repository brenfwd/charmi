"""Codegen: CIR -> LLVM IR text (llvmlite) -> native object (spec 8.3).

Two entry points (docs/internals.md "Codegen"):

* ``generate(prog, opts) -> str`` builds an LLVM module from a
  ``cir.Program`` with llvmlite's IR builder and returns its text;
* ``emit_object(ir_text, opts) -> bytes`` parses and verifies that text,
  optionally writes it to ``opts.emit_llvm_path``, runs the optimization
  pipeline for ``opts.opt_level`` and emits an object file for the target.

Lowering rules (checkpoint 1):

* every CIR local is an ``alloca`` in a dedicated entry block (which jumps to
  ``bb0``); SROA promotes them to SSA values at every optimization level
  except ``-O0 -g`` (decisions D-099);
* places are GEP chains: ``ProjField(i)`` is a struct GEP through the D-010
  field reordering, ``ProjDeref`` loads the pointer stored in the place;
  ``Copy``/``Move`` are loads, ``Assign`` is a store;
* integers are ``iN``, ``bool`` is ``i1``, ``void``/``never`` are ``{}`` in
  memory and have no value in signatures, references and raw pointers are
  opaque ``ptr``, structs are identified types ``struct.<Name>.<N>``;
* integer ``add`` / ``sub`` / ``mul`` (and negation) get ``nsw`` (signed)
  or ``nuw`` (unsigned) exactly when the range analysis proved them free of
  overflow (``cir.Assign.proven``, decisions D-117), else they are plain;
  divisions never get ``exact``; a shift amount is converted to the shifted
  type's width and masked to the bit width unless it was proven in range
  (D-029, D-115); no ``llvm.assume`` is emitted; float arithmetic is plain
  IEEE (no fast-math flags, D-056); pointer arithmetic is a GEP without
  ``inbounds`` (D-060);
* tuples are literal structs in declaration order, arrays ``[N x T]``,
  slices ``{ptr, i64}``; ``ProjIndex`` is a GEP ``[0, i]`` (constant);
  ``RepeatArray`` is a store loop (no code for a zero-sized element),
  ``BitCast`` a store of the source value into the destination's memory at
  the destination's alignment (D-061);
* aggregates larger than ``INDIRECT_BYTES`` never exist as first-class LLVM
  values (D-065): copies are ``llvm.memmove``, literals are stored field by
  field, Charmi functions take them as a pointer to the caller's operand
  (the callee copies it into its own slot) and return them through a
  leading ``sret`` pointer argument;
* enums (decisions D-067) are the literal struct ``{ iTAG, [n x iUNIT] }`` (``<k x i64>`` units past i128)
  of ``types.enum_layout`` (payloads are stored into the payload area at
  its alignment), except niche enums (``?&T``, and ``?*T``): one pointer,
  null = ``None``.  ``MakeEnum`` stores the tag and payload into the
  destination, ``Discriminant`` loads the tag (a null test for a niche),
  ``ProjVariant`` addresses the payload area; ``IndexRef`` is a GEP and
  ``OverflowOp`` the ``llvm.*.with.overflow`` intrinsics; ``TakeElem`` (a
  by-value ``for`` loop) loads or copies the element at a GEP by the
  runtime index, and ``IterEnd`` emits nothing (decisions D-080);
* function values (decisions D-090) are opaque pointers: a constant is
  ``ptr @f``, an indirect call loads the callee as a typed function pointer
  of ``ModuleGen.charmi_fn_type`` (the same LLVM type as the function's
  declaration, so arguments pass exactly like a direct call);
* all functions are ``nounwind``; never-returning ones are ``noreturn``;
  ``mustprogress`` is never emitted; every defined function carries
  ``"warn-stack-size"="0"``, so LLVM reports each frame it lays out and
  ``emit_object`` collects the sizes for the stack bound (P007, spec 5.5;
  decisions D-130);
* an ``@recursive(max_depth = N)`` function (D-129): ``EnterRecursion``
  increments the function's thread-local activation count
  (``@"charmi:depth:<symbol>"``) and is true when the count before was
  below N and the stack pointer (``llvm.stacksave``) is at or above the
  thread-local limit ``@"charmi:stack_limit"``; every ``ret`` of the
  function restores the count; the start-up sets the limit (below);
* the program's start-up (``StartupGen``, D-132): the Charmi ``main`` is
  ``@"charmi:main"`` (internal, ``noinline``), run on a thread whose stack
  the C ``main`` sizes from ``Options.main_stack``; the thread's entry
  ``@"charmi:start"`` checks the stack it got and sets the limit to its
  stack pointer minus ``Options.main_stack``;
* only ``Function.reachable_blocks`` are emitted;
* with ``Options.debug`` (``-g``, decisions D-098) the module carries DWARF
  built by ``debuginfo.DebugInfo``: a ``DISubprogram`` per function, a
  ``!dbg`` location on every instruction (``FunctionGen.set_location``
  from the CIR spans) and ``llvm.dbg.declare`` for parameters and named
  locals.

``CodegenError`` reports LLVM-level failures (invalid module, unknown target,
emission failure); the driver turns it into ``D002``.  Any other exception is
a compiler bug (``I001``).
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from typing import Callable

import llvmlite.binding as llvm
from llvmlite import ir
from llvmlite.ir.values import ArgumentAttributes, FunctionAttributes

from . import cabi
from . import cir
from . import comptime as CT
from . import targets
from . import types as T
from .debuginfo import DebugInfo, Subprogram
from .diagnostics import CodegenError, Span


# ``CodegenError`` (an LLVM-level failure: invalid IR, unknown target,
# emission error) lives in diagnostics.py so that the driver can catch it
# without importing this module (phase 5i, D-285).


# The size of ``heap.process_state``'s global (phase 5b): std.llvm's and
# std.sys's lock words below 1024, std.sys.park's buckets from byte 1024
# (D-458), the process allocator's counters and the process Gpa's state
# from byte 10240 (phase 7h, D-520, D-521; std/heap.charmi checks it fits).
PROCESS_STATE_SIZE = 16384
# The size of ``heap.c_state``'s global (phase 7g, D-509): std.heap.cmalloc's
# Gpa state (phase 7h: 16 striped heaps, one lock each, D-521).
C_STATE_SIZE = 4096

# The words of ``sys.c_layout`` (decisions D-458), in order: std/sys.charmi
# reads them by index.
C_LAYOUT_FIELDS = ("mode_at", "size_at", "mtime_at", "mtime_nsec_at", "mutex_size", "cond_size")


# Phase 6i (std.fiber, decisions D-391): the context switch.  A fiber
# context (std.fiber's `Context`, `@repr(c)`) is five words: the saved stack
# pointer (for a fresh context: the top of its stack), `fresh` (non-zero
# until its first entry), the `fn(*mut u8) never` the stack runs, its
# argument, and the `@recursive` stack limit of the stack.  The offsets:
FIBER_CTX_SP = 0
FIBER_CTX_FRESH = 8
FIBER_CTX_RUN = 16
FIBER_CTX_ARG = 24
FIBER_CTX_LIMIT = 32

# The registers each switch saves on the stack it leaves and restores from
# the one it enters: the callee-saved registers of the C ABI (everything
# else the call clobbers anyway).  x86-64 SysV: rbx, rbp, r12-r15, and the
# control bits of MXCSR and the x87 control word (callee-saved too).
# AAPCS64: x19-x28, x29 (frame pointer), x30 (the return address the `ret`
# uses), and the low 64 bits of v8-v15 (d8-d15); never x18, the platform
# register of macOS.
FIBER_SAVED_X86_64 = ("rbp", "rbx", "r12", "r13", "r14", "r15", "mxcsr", "x87 cw")
FIBER_SAVED_AARCH64 = ("x19", "x20", "x21", "x22", "x23", "x24", "x25", "x26", "x27", "x28", "x29", "x30",
                       "d8", "d9", "d10", "d11", "d12", "d13", "d14", "d15")

# `charmi:fiber_switch(from, to, entry)` (rdi, rsi, rdx): saves the
# registers and the stack pointer into `from`, then either resumes `to`
# (restores its registers, returns into its switch) or, for a fresh `to`,
# starts its stack: `rsp` = its top (16-aligned), a zero return address
# pushed (so `rsp` = 8 mod 16, as after a call, and unwinders stop), `rbp` =
# 0, and a jump to `entry` (`charmi:fiber_entry`) with `to` in rdi.
FIBER_SWITCH_X86_64 = (
    "pushq %rbp", "pushq %rbx", "pushq %r12", "pushq %r13", "pushq %r14", "pushq %r15",
    "subq $$16, %rsp", "stmxcsr 8(%rsp)", "fnstcw (%rsp)",
    "movq %rsp, (%rdi)",
    "cmpq $$0, 8(%rsi)", "jne 1f",
    "movq (%rsi), %rsp",
    "ldmxcsr 8(%rsp)", "fldcw (%rsp)", "addq $$16, %rsp",
    "popq %r15", "popq %r14", "popq %r13", "popq %r12", "popq %rbx", "popq %rbp",
    "retq",
    "1:",
    "movq (%rsi), %rsp", "movq %rsi, %rdi", "xorl %ebp, %ebp", "pushq $$0", "jmpq *%rdx",
)
# The same for AArch64 (x0, x1, x2): a fresh stack starts with `sp` = its
# top (16-aligned) and x29 = x30 = 0, which ends the frame chain.
FIBER_SWITCH_AARCH64 = (
    "sub sp, sp, #160",
    "stp x19, x20, [sp, #0]", "stp x21, x22, [sp, #16]", "stp x23, x24, [sp, #32]",
    "stp x25, x26, [sp, #48]", "stp x27, x28, [sp, #64]", "stp x29, x30, [sp, #80]",
    "stp d8, d9, [sp, #96]", "stp d10, d11, [sp, #112]", "stp d12, d13, [sp, #128]", "stp d14, d15, [sp, #144]",
    "mov x9, sp", "str x9, [x0]",
    "ldr x10, [x1, #8]", "cbnz x10, 1f",
    "ldr x9, [x1]", "mov sp, x9",
    "ldp x19, x20, [sp, #0]", "ldp x21, x22, [sp, #16]", "ldp x23, x24, [sp, #32]",
    "ldp x25, x26, [sp, #48]", "ldp x27, x28, [sp, #64]", "ldp x29, x30, [sp, #80]",
    "ldp d8, d9, [sp, #96]", "ldp d10, d11, [sp, #112]", "ldp d12, d13, [sp, #128]", "ldp d14, d15, [sp, #144]",
    "add sp, sp, #160",
    "ret",
    "1:",
    "ldr x9, [x1]", "mov sp, x9", "mov x0, x1", "mov x29, xzr", "mov x30, xzr", "br x2",
)


# The machine code of the two switches above (``$$`` is a literal ``$`` of
# LLVM's inline-assembly syntax), as `clang -c` assembles them
# (tests/unit/test_fiber.py checks it with the clang of the host): llvmlite
# initializes only the host's assembly parser, so inline or module-level
# assembly cannot build for another target (D-391).  Both are position
# independent (relative branches; `charmi:fiber_entry` comes as the third
# argument), so they are emitted as constant bytes in the text section.
FIBER_SWITCH_X86_64_CODE = bytes.fromhex(
    "555341544155415641574883ec100fae5c2408d93c2448892748837e0800751a488b260fae542408d92c244883c410415f"
    "415e415d415c5b5dc3488b264889f731ed6a00ffe2")
FIBER_SWITCH_AARCH64_CODE = bytes.fromhex(
    "ff8302d1f35300a9f55b01a9f76302a9f96b03a9fb7304a9fd7b05a9e827066dea2f076dec37086dee3f096de903009109"
    "0000f92a0440f9ea0100b5290040f93f010091f35340a9f55b41a9f76342a9f96b43a9fb7344a9fd7b45a9e827466dea2f"
    "476dec37486dee3f496dff830291c0035fd6290040f93f010091e00301aafd031faafe031faa40001fd6")


def fiber_switch_asm(triple: str) -> tuple[str, ...]:
    """The switch's instructions for ``triple`` (phase 6i, D-391)."""
    if targets.parse_triple(triple).arch == "aarch64":
        return FIBER_SWITCH_AARCH64
    return FIBER_SWITCH_X86_64


def fiber_switch_code(triple: str) -> bytes:
    """The switch's machine code for ``triple`` (D-391)."""
    if targets.parse_triple(triple).arch == "aarch64":
        return FIBER_SWITCH_AARCH64_CODE
    return FIBER_SWITCH_X86_64_CODE


class CodegenInternalError(Exception):
    """The CIR handed to codegen breaks a codegen precondition (a compiler bug)."""


def coerce_bytes(size: int, a: "cabi.ArgABI") -> int:
    """The scratch slot an aggregate passes through when it is coerced to
    the registers' types of ``a``: its own size or its parts' (an AArch64
    HFA of four doubles is 32 bytes, phase 6h), at least 16, rounded up
    to 16."""
    n = max(16, size)
    total = 0
    k = 0
    while a.parts is not None and k < len(a.parts):
        total += max(8, a.parts[k].size())
        k += 1
    n = max(n, total)
    return (n + 15) // 16 * 16


def same_extern_signature(a: cir.ExternFn, b: cir.ExternFn) -> bool:
    """The same parameter and result types (raw pointers of any pointee
    agree: one LLVM `ptr`, no attribute; D-375) and variadic-ness."""
    if len(a.params) != len(b.params) or a.variadic != b.variadic or not T.same_c_abi_type(a.ret, b.ret):
        return False
    i = 0
    while i < len(a.params):
        if not T.same_c_abi_type(a.params[i], b.params[i]):
            return False
        i += 1
    return True


# The main thread's stack (spec 5.5: 8 MiB unless `--main-stack` says
# otherwise; ``callgraph.DEFAULT_MAIN_STACK``).
DEFAULT_MAIN_STACK = 8 * 1024 * 1024
# What the stack-pointer test of an `@recursive` prologue keeps free below
# the limit for the function's callees (decisions D-129).
STACK_RESERVE = 64 * 1024
# The stack a C caller must leave for a Charmi function it calls -- an
# `@export` or an item-level `extern "c" fn` (phase 6a, decisions D-336):
# P007 checks every C entry's bound against it, and on a thread Charmi did
# not start its entry sets the `@recursive` limit this far below its stack
# pointer when the thread's stack cannot be measured.
FOREIGN_STACK = 64 * 1024

# The program's start-up (decisions D-132): the C `main` runs the Charmi
# `main` (LLVM name ``MAIN_SYMBOL``) on a thread whose stack it sizes, entered
# at ``START_SYMBOL``.  Both names start with `charmi:`, which no Charmi link
# name does.
MAIN_SYMBOL = "charmi:main"
START_SYMBOL = "charmi:start"
# Requested on top of the main thread's stack and `STACK_RESERVE`: the C
# library keeps the thread's descriptor and static thread-local storage in
# the same mapping (glibc, LLVM-libc).  The start-up measures what is left and
# asks again for more when it is not enough.
THREAD_SLACK = 64 * 1024
STACK_ROUND = 64 * 1024  # thread stack sizes are multiples of this (any page size)
START_TRIES = 3
START_FAILED = 71  # the exit status when no such thread can be made (EX_OSERR)
# The start-up maps the main thread's stack itself (D-458): `mmap` flags and
# protections (MAP_PRIVATE and PROT_* are the same on Linux and macOS;
# MAP_ANONYMOUS is 0x20 on Linux, MAP_ANON 0x1000 on macOS).
MAP_PRIVATE = 2
MAP_ANONYMOUS_LINUX = 0x20
MAP_ANON_DARWIN = 0x1000
PROT_NONE = 0
PROT_READ = 1
PROT_READ_WRITE = 3
# `getauxval(AT_PAGESZ)` and the `PT_*` types the static start-up reads
# (RELRO, phase 7f, D-505).
AT_PAGESZ = 6
PT_LOAD = 1
PT_GNU_RELRO = 0x6474E552
TEST_USAGE = 2  # a test executable run without a valid test index (phase 5a, decisions D-215)
ATTR_WORDS = 16  # `pthread_attr_t` storage: 128 bytes (56 or 64 in glibc, 32 in LLVM-libc, 64 on macOS; probed, D-388, D-449)


def thread_stack_size(main_stack: int) -> int:
    """The stack the start-up first requests for a main thread of
    ``main_stack`` bytes (D-132)."""
    n = main_stack + STACK_RESERVE + THREAD_SLACK
    return (n + STACK_ROUND - 1) // STACK_ROUND * STACK_ROUND


def llvm_symbol(fn: cir.Function) -> str:
    """The LLVM name of ``fn``: its link name, except that the Charmi `main`
    is ``MAIN_SYMBOL`` (the C `main` is the start-up, D-132)."""
    if fn.symbol == "main":
        return MAIN_SYMBOL
    return fn.symbol


def charmi_frames(frames: dict[str, int]) -> dict[str, int]:
    """The frame sizes LLVM reported (by LLVM name) by the CIR symbol of
    the function they belong to: ``MAIN_SYMBOL`` (and the clones LLVM made of
    it) is `main`; the start-up's own functions, which run before the stack
    is measured, are left out (D-132)."""
    out: dict[str, int] = {}
    for name in frames:
        if name == "main" or name == START_SYMBOL or name.startswith(START_SYMBOL + "."):
            continue
        key = name
        if name == MAIN_SYMBOL:
            key = "main"
        elif name.startswith(MAIN_SYMBOL + "."):
            key = "main" + name[len(MAIN_SYMBOL):]
        out[key] = frames[name]
    return out


class Options:
    """``opt_level``: 0, 2 or "s" (1 and 3 are accepted too).
    ``target_triple``: None for the host.  ``emit_llvm_path``: where
    ``emit_object`` writes the verified, unoptimized module (None: nowhere).
    ``debug``: emit DWARF debug information (``-g``, decisions D-098;
    ``debuginfo.py``).  ``main_stack``: the main thread's stack in bytes:
    the start-up gives the thread running ``main`` that stack (plus the
    reserve) and sets the limit of the ``@recursive`` stack-pointer test
    from it (D-129, D-132)."""

    def __init__(self, opt_level: object = 0, target_triple: str | None = None,
                 emit_llvm_path: str | None = None, debug: bool = False,
                 main_stack: int = DEFAULT_MAIN_STACK, target: object = None):
        self.opt_level = opt_level
        self.target_triple = target_triple
        self.emit_llvm_path = emit_llvm_path
        self.debug = debug
        self.main_stack = main_stack
        # The build's `targets.TargetInfo` (phase 5.3, D-324): the target
        # machine's CPU and features; None: the generic CPU.
        self.target = target
        # The facts of the target's C headers (decisions D-457, D-458;
        # ``cheaders``), asked for when the program uses the intrinsic that
        # needs one: "errno" (the errno-address function's name),
        # "spawn_chdir" (the `addchdir` file action's name), "layout"
        # (``cheaders.LAYOUT_FIELDS``), "malloc" (``cheaders.malloc_of``,
        # phase 7h).  The driver's resolver reports D013
        # itself; this default asks `cheaders` with the link's C compiler
        # and no cache.
        self.c_fact: Callable[[str], object] = self.default_c_fact

    def default_c_fact(self, kind: str) -> object:
        from . import cheaders, driver
        triple = target_triple(self)
        cc = driver.linker_command()
        if kind == "errno":
            value, why = cheaders.errno_function(triple, cc)
        elif kind == "spawn_chdir":
            value, why = cheaders.spawn_chdir_function(triple, cc)
        elif kind == "malloc":
            value, why = cheaders.malloc_facts(triple, cc)
        else:
            value, why = cheaders.c_layout(triple, cc)
        if not value:
            raise CodegenInternalError("cannot read the target's C headers (" + kind + "): " + why)
        return value


# ---------------------------------------------------------------------------
# LLVM initialization and target machines


_llvm_state = {"native": False, "all": False}


def init_llvm(all_targets: bool) -> None:
    if not _llvm_state["native"]:
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        # The x86 `cpuid` / `xgetbv` of `std.arch.cpu_has` are inline
        # assembly (phase 5.3, D-327): only the host's parser exists in
        # llvmlite, so they build for x86-64 on an x86-64 host only.
        llvm.initialize_native_asmparser()
        # The x86 call-frame optimization sets up stack arguments with
        # `push`es, which are not part of the frame LLVM reports: without it
        # every call's outgoing arguments live in the caller's reserved
        # frame, so the reported frames are the whole stack each function
        # uses (P007, decisions D-130).  A process-wide LLVM option, set once.
        llvm.set_option("charmi0", "-no-x86-call-frame-opt")
        _llvm_state["native"] = True
    if all_targets and not _llvm_state["all"]:
        llvm.initialize_all_targets()
        llvm.initialize_all_asmprinters()
        _llvm_state["all"] = True


def is_static(opts: "Options") -> bool:
    """A static build against LLVM-libc (phase 7d, decisions D-447)."""
    t = opts.target
    return t is not None and getattr(t, "static", False) is True


def is_darwin(triple: str) -> bool:
    return targets.os_of_triple(triple) == "macos"


def host_triple() -> str:
    init_llvm(False)
    return targets.llvm_triple(llvm.get_default_triple())


def target_triple(opts: Options) -> str:
    """The triple LLVM gets (``targets.llvm_triple``: a macOS one carries
    the minimum version 11.0, phase 6h, decisions D-383)."""
    if opts.target_triple:
        return targets.llvm_triple(opts.target_triple)
    return host_triple()


def speed_level(opt_level: object) -> int:
    if opt_level == "s" or opt_level == "S":
        return 2
    if opt_level == 0 or opt_level == "0":
        return 0
    if opt_level == 1 or opt_level == "1":
        return 1
    if opt_level == 2 or opt_level == "2":
        return 2
    if opt_level == 3 or opt_level == "3":
        return 3
    raise CodegenError(f"invalid optimization level {opt_level!r}")


def is_size_opt(opt_level: object) -> bool:
    return opt_level == "s" or opt_level == "S"


def create_target_machine(opts: Options) -> "llvm.TargetMachine":
    triple = target_triple(opts)
    init_llvm(triple != host_triple())
    try:
        target = llvm.Target.from_triple(triple)
    except RuntimeError as exc:
        raise CodegenError(f"unknown target triple `{triple}`: {exc}")
    # Generic CPU by default (no host-specific features): binaries run on any
    # machine of the target architecture and output does not depend on the
    # build host; `--cpu` / `--target-features` change it (phase 5.3, D-324).
    cpu = ""
    features = ""
    ti = opts.target
    if isinstance(ti, targets.TargetInfo):
        cpu = ti.llvm_cpu
        features = ti.llvm_features
    # Every object is position-independent (phase 7f, D-502, amending
    # D-454): a static build links a static-PIE by default and the same
    # object as a non-PIE `ET_EXEC` with `--no-pie`.  Its thread-locals are
    # local-exec (``thread_local_i64``), so it never calls the dynamic
    # loader's `__tls_get_addr`, which LLVM-libc has not.
    reloc = "pic"
    tm = target.create_target_machine(
        cpu=cpu, features=features, opt=speed_level(opts.opt_level), reloc=reloc, codemodel="default"
    )
    # `usize`/`isize` are 64 bits (types.POINTER_BITS); a target with other
    # pointers would silently get a wrong `usize` and C ABI (decisions D-052).
    layout = str(tm.target_data)
    bits = pointer_bits(layout)
    if bits != T.POINTER_BITS:
        raise CodegenError(f"target `{triple}` has {bits}-bit pointers; charmi0 supports only "
                           f"targets with {T.POINTER_BITS}-bit pointers (`usize` is {T.POINTER_BITS} bits)")
    # Static data computed at compile time is laid out little endian
    # (comptime.static_image, `@bit_cast`): a big-endian target would read
    # it byte-reversed (decisions D-052, D-144).
    if big_endian(layout):
        raise CodegenError(f"target `{triple}` is big endian; charmi0 supports only little-endian targets "
                           "(constants computed at compile time are laid out little endian)")
    return tm


def big_endian(data_layout: str) -> bool:
    """An LLVM data layout string that says ``E`` (big endian; ``e`` or
    nothing is little endian)."""
    for part in data_layout.split("-"):
        if part == "E":
            return True
    return False


def pointer_bits(data_layout: str) -> int:
    """Pointer size of address space 0 in an LLVM data layout string
    (``p:32:32`` / ``p0:64:64``; LLVM's default is 64)."""
    for part in data_layout.split("-"):
        spec = ""
        if part.startswith("p:"):
            spec = part[2:]
        elif part.startswith("p0:"):
            spec = part[3:]
        if spec != "":
            size = spec.split(":")[0]
            if size.isdigit():
                return int(size)
    return 64


# ---------------------------------------------------------------------------
# Types, alignment and struct layout (decisions D-010)


def is_novalue(ty: T.Type) -> bool:
    """Types that have no value in LLVM signatures (spec: void, never)."""
    return isinstance(ty, (T.VoidType, T.NeverType))


# Aggregates larger than this many bytes are handled in memory only (D-065):
# SelectionDAG expands first-class aggregate loads, stores, arguments and
# returns element by element, so their compile time grows super-linearly
# and LLVM aborts for a few KiB.
INDIRECT_BYTES = 64


def vector_suffix(vt: T.Type) -> str:
    """The overload suffix of an LLVM vector intrinsic: ``v4i32``,
    ``v8f32``, ``v16i1``."""
    assert isinstance(vt, T.VectorType)
    e = vt.elem
    if isinstance(e, T.FloatType):
        return f"v{vt.lanes}f{e.bits}"
    return f"v{vt.lanes}i{T.lane_bits(vt)}"


def int_resize(b: ir.IRBuilder, v: ir.Value, src_bits: int, dst_bits: int) -> ir.Value:
    """An unsigned integer of ``src_bits`` widened or narrowed to
    ``dst_bits``."""
    if dst_bits > src_bits:
        return b.zext(v, ir.IntType(dst_bits))
    if dst_bits < src_bits:
        return b.trunc(v, ir.IntType(dst_bits))
    return v


# The float vector methods that are one LLVM intrinsic (spec 3.6, D-270).
VEC_FLOAT_INTRINSICS: dict[str, str] = {
    "sqrt": "sqrt", "floor": "floor", "ceil": "ceil", "trunc": "trunc", "round": "round",
    "round_even": "roundeven", "abs": "fabs", "copysign": "copysign", "minimum": "minimum", "maximum": "maximum",
    "fma": "fma",
}


def is_indirect(ty: T.Type) -> bool:
    """True for an array, struct, tuple or enum larger than ``INDIRECT_BYTES``."""
    if not isinstance(ty, (T.ArrayType, T.StructType, T.TupleType, T.EnumType)):
        return False
    return T.size_of(ty) > INDIRECT_BYTES


def holds_wide_vector(ty: T.Type, seen: set[int]) -> bool:
    """True if a value of ``ty`` holds, directly or in a struct, tuple or
    array field, an LLVM vector wider than 16 bytes (a mask of more than 16
    lanes, which LLVM widens to a byte per lane).  Enum payloads are integer
    units and pointers hold no value, so neither counts.  ``seen`` holds the
    struct uids already walked."""
    if isinstance(ty, T.VectorType):
        if isinstance(ty.elem, T.BoolType):
            return ty.lanes > 16
        return T.size_of(ty) > 16
    if isinstance(ty, T.ArrayType):
        if ty.length == 0:
            return False
        return holds_wide_vector(ty.elem, seen)
    if isinstance(ty, T.TupleType):
        for e in ty.elems:
            if holds_wide_vector(e, seen):
                return True
        return False
    if isinstance(ty, T.StructType):
        if ty.uid in seen:
            return False
        seen.add(ty.uid)
        for f in ty.fields:
            if holds_wide_vector(f.ty, seen):
                return True
        return False
    return False


def by_pointer(ty: T.Type) -> bool:
    """True if a Charmi function takes a parameter (or returns a result) of
    ``ty`` through a pointer: a large aggregate (D-065), or a value holding a
    vector wider than 16 bytes, whose register convention depends on the
    CPU features (`<8 x i32>` is one ymm register with AVX, two xmm halves
    without), so a caller and a `@target_features` callee would disagree
    (decisions D-329)."""
    if is_indirect(ty):
        return True
    return holds_wide_vector(ty, set())


def int_bits(ty: T.Type) -> int:
    if isinstance(ty, T.RangeType):
        return ty.base.bits
    if isinstance(ty, T.IntType):
        return ty.bits
    if isinstance(ty, T.BoolType):
        return 1
    raise CodegenInternalError(f"not an integer type: {ty}")


def is_signed(ty: T.Type) -> bool:
    b = T.int_base(ty)
    return b is not None and b.signed


def type_align(ty: T.Type) -> int:
    """ABI alignment in bytes on the 64-bit targets charmi0 supports
    (``types.align_of``, shared with sema)."""
    a = T.align_of(ty)
    if a < 0:
        raise CodegenInternalError(f"type has no runtime layout: {ty}")
    return a


def field_order(st: T.StructType) -> list[int]:
    """Declaration indices in memory order: descending alignment, stable for
    equal alignment; declaration order for ``repr_c`` structs (D-010)."""
    for f in st.fields:
        type_align(f.ty)  # reports types without a layout
    return T.struct_field_order(st)


class StructLayout:
    """``llvm_type``: the identified struct type.  ``llvm_index[i]``: the LLVM
    element index of declaration field ``i``."""

    def __init__(self, llvm_type: ir.IdentifiedStructType, llvm_index: list[int]):
        self.llvm_type = llvm_type
        self.llvm_index = llvm_index


def struct_type_name(st: T.StructType, index: int) -> str:
    """``index`` numbers the program's structs in ``Program.structs`` order
    (source order), so the module text depends only on the program, not on
    what else the process compiled before (``uid`` is process-wide).  A
    control character of the name (a string argument of an instance,
    ``Formatted("a\\0b", ..)``) is written ``\\xNN``: LLVM's IR reader
    cannot take a NUL in a type name (phase 5e, decisions D-252)."""
    out: list[str] = []
    for ch in st.name:
        o = ord(ch)
        if o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    return "struct." + "".join(out) + "." + str(index)


def normalize_int(value: int, bits: int) -> int:
    """Two's-complement wrap of ``value`` into the signed range of ``bits``
    (LLVM's integer literal syntax); i1 stays 0/1."""
    mod = 1 << bits
    v = value % mod
    if bits > 1 and v >= (mod >> 1):
        v = v - mod
    return v


# ---------------------------------------------------------------------------
# Module generation


I32 = ir.IntType(32)
I64 = ir.IntType(64)


class ModuleGen:
    def __init__(self, prog: cir.Program, opts: Options, triple: str, data_layout: str):
        self.prog = prog
        self.opts = opts
        self.context = ir.Context()
        self.module = ir.Module(name="charmi", context=self.context)
        self.range_mds: dict[tuple[int, int, int], ir.Value] = {}
        self.module.triple = triple
        self.module.data_layout = data_layout
        self.layouts: dict[int, StructLayout] = {}  # StructType.uid -> layout
        # StructType.uid -> 1-based position in prog.structs (type names)
        self.struct_index: dict[int, int] = {}
        for st in prog.structs:
            if st.uid not in self.struct_index:
                self.struct_index[st.uid] = len(self.struct_index) + 1
        self.functions: dict[cir.Function, ir.Function] = {}
        self.externs: dict[cir.ExternFn, ir.Function] = {}
        self.externs_by_name: dict[str, ir.Function] = {}
        # C name -> the first declaration with that name (D-030, D-089).
        self.extern_decls_by_name: dict[str, cir.ExternFn] = {}
        self.c_free_cache: dict[str, ir.Function] = {}  # ``c_free_fn`` (phase 7h)
        # `@export("sym")` functions by symbol: an extern of the same name
        # calls the export (only std.heap.cexport's may share one, phase 7g,
        # D-510).
        self.exports_by_symbol: dict[str, cir.Function] = {}
        for f in prog.functions:
            if f.is_export and f.c_symbol != "":
                self.exports_by_symbol[f.c_symbol] = f
        self.strings: dict[bytes, ir.GlobalVariable] = {}
        # Static data computed at compile time (phase 4a, D-140): one global
        # per frozen `comptime.MemObject` (looked up by identity, named in
        # order of first use: `.static.N`).
        self.statics: dict[CT.MemObject, ir.GlobalVariable] = {}
        self.ptr_type = ir.PointerType()
        # A typed pointer to a pointer slot (see FunctionGen.typed_ptr).
        self.ptr_slot_type = ir.PointerType(ir.PointerType(ir.IntType(8)))
        self.empty_type = ir.LiteralStructType([])
        self.memcpy_fn: ir.Function | None = None
        self.memmove_fn: ir.Function | None = None
        self.intrinsics: dict[str, ir.Function] = {}
        # DWARF (``-g``, decisions D-098): None without debug information.
        self.dbg: DebugInfo | None = None
        if opts.debug:
            self.dbg = DebugInfo(self.module, prog, speed_level(opts.opt_level) > 0)
        # `@recursive` functions (D-129): their thread-local activation
        # counts, the thread's stack limit, `llvm.stacksave`.
        self.has_recursive = False
        for fn in prog.functions:
            if fn.max_depth > 0:
                self.has_recursive = True
        self.depth_globals: dict[cir.Function, ir.GlobalVariable] = {}
        self.limit_global: ir.GlobalVariable | None = None
        self.stacksave_fn: ir.Function | None = None
        # Phase 6i (D-391): the context switch, the entry of a fresh fiber
        # stack and the thread-local slot std.fiber keeps its scheduler in.
        self.fiber_switch_fn: ir.GlobalVariable | None = None
        self.errno_location_fn: ir.Value | None = None
        self.fiber_entry_fn: ir.Function | None = None
        self.fiber_slot_global: ir.GlobalVariable | None = None
        # The function tables of the views (phase 4h, decisions D-202).
        self.vtable_globals: dict[cir.VTable, ir.GlobalVariable] = {}
        # Phase 6a (decisions D-334, D-335): C signatures by their
        # `extern "c" fn` type, and the C entries of the functions C calls.
        self.c_sigs: dict[T.FnType, CSig] = {}
        self.c_entries: dict[cir.Function, ir.Function] = {}
        self.c_entry_order: list[cir.Function] = []
        self.hfa_types: dict[str, ir.Type] = {}
        self.foreign_limit_fn: ir.Function | None = None

    # --- types ------------------------------------------------------------

    def mem_type(self, ty: T.Type) -> ir.Type:
        """LLVM type of a value of ``ty`` in memory (allocas, fields, SSA values)."""
        if isinstance(ty, T.IntType):
            return ir.IntType(ty.bits)
        if isinstance(ty, T.RangeType):
            return ir.IntType(ty.base.bits)  # like its integer type (D-120)
        if isinstance(ty, T.BoolType):
            return ir.IntType(1)
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return self.empty_type
        if isinstance(ty, (T.RefType, T.RawPtrType, T.FnType)):
            return self.ptr_type
        if isinstance(ty, T.StructType):
            return self.struct_layout(ty).llvm_type
        if isinstance(ty, T.FloatType):
            if ty.bits == 32:
                return ir.FloatType()
            return ir.DoubleType()
        if isinstance(ty, T.TupleType):
            elems: list[ir.Type] = []
            for e in ty.elems:
                elems.append(self.mem_type(e))
            return ir.LiteralStructType(elems)
        if isinstance(ty, T.ArrayType):
            return ir.ArrayType(self.mem_type(ty.elem), ty.length)
        if isinstance(ty, T.SliceType):
            return ir.LiteralStructType([self.ptr_type, ir.IntType(T.POINTER_BITS)])
        if isinstance(ty, T.EnumType):
            return self.enum_type(ty)
        if isinstance(ty, T.VectorType):
            # `<N x T>`, a mask `<N x i1>` (spec 3.6, 8.3).
            return ir.VectorType(self.mem_type(ty.elem), ty.lanes)
        if isinstance(ty, T.DynType):
            # A view: the erased reference and its table (phase 4h, D-202).
            return ir.LiteralStructType([self.ptr_type, self.ptr_type])
        if isinstance(ty, T.LinearDynType):
            # The erased box's data pointer and allocator, then the table
            # (phase 5c, decisions D-237).
            if ty.alloc is None:
                raise CodegenInternalError(f"`{ty}` without its allocator type")
            return ir.LiteralStructType([self.ptr_type, self.mem_type(ty.alloc), self.ptr_type])
        raise CodegenInternalError(f"type has no runtime representation: {ty}")

    def vtable_type(self, it: T.InterfaceType) -> ir.LiteralStructType:
        """The literal struct every function table of ``it`` is (decisions
        D-202): one ``ptr`` per method slot, the constant slots, one ``ptr``
        per embedded interface (``types.ViewLayout``)."""
        lay = it.view_layout
        if lay is None:
            raise CodegenInternalError(f"the interface `{it}` has no table layout")
        parts: list[ir.Type] = []
        for _n in lay.methods:
            parts.append(self.ptr_type)
        for _cn, cty in lay.consts:
            parts.append(self.mem_type(cty))
        k = 0
        while k < lay.embeds:
            parts.append(self.ptr_type)
            k += 1
        return ir.LiteralStructType(parts)

    def ldyn_table_type(self, it: T.InterfaceType) -> ir.LiteralStructType:
        """A table of ``it`` with its consuming slots (phase 5c, D-237):
        ``vtable_type(it)`` followed by one ``ptr`` per consumer."""
        lay = it.view_layout
        if lay is None:
            raise CodegenInternalError(f"the interface `{it}` has no table layout")
        parts: list[ir.Type] = []
        for el in self.vtable_type(it).elements:
            parts.append(el)
        for _c in lay.consumers:
            parts.append(self.ptr_type)
        return ir.LiteralStructType(parts)

    def declare_vtables(self) -> None:
        """Every function table of the program, in ``Program.vtables`` order
        (sema's creation order, so the module is the same for every compile
        of the program): a ``private unnamed_addr constant`` global named
        after the table, ``.k`` added when two spell alike (D-202)."""
        used: set[str] = set()
        for vt in self.prog.vtables:
            name = vt.name
            k = 1
            while name in used:
                name = vt.name + "." + str(k)
                k += 1
            used.add(name)
            assert isinstance(vt.iface, T.InterfaceType)
            gty = self.vtable_type(vt.iface)
            if len(vt.consumers) > 0:
                gty = self.ldyn_table_type(vt.iface)
            gv = ir.GlobalVariable(self.module, gty, name=name)
            gv.linkage = "private"
            gv.unnamed_addr = True
            gv.global_constant = True
            gv.align = 8
            self.vtable_globals[vt] = gv
        for vt in self.prog.vtables:
            gv = self.vtable_globals[vt]
            vals: list[ir.Value] = []
            for f in vt.methods:
                if f.foreign_target:
                    # Never emitted; sema allows the table only in code that
                    # is not lowered either (an `if cpu_has(..)` of the other
                    # architecture, D-329), so the slot is never called.
                    vals.append(ir.Constant(self.ptr_type, None))
                    continue
                vals.append(ir.values.FormattedConstant(self.ptr_type, self.callee(f).get_reference()))
            for c in vt.consts:
                vals.append(self.const_value(c))
            for sub in vt.embeds:
                vals.append(ir.values.FormattedConstant(self.ptr_type, self.vtable_globals[sub].get_reference()))
            for cf in vt.consumers:
                vals.append(ir.values.FormattedConstant(self.ptr_type, self.callee(cf).get_reference()))
            gv.initializer = ir.Constant(gv.value_type, vals)

    def vtable_ref(self, vt: cir.VTable) -> ir.Value:
        gv = self.vtable_globals.get(vt)
        if gv is None:
            raise CodegenInternalError(f"the function table {vt.name} is not part of the program")
        return ir.values.FormattedConstant(self.ptr_type, gv.get_reference())

    def enum_type(self, et: T.EnumType) -> ir.Type:
        """``{ iTAG }`` or ``{ iTAG, [n x iUNIT] }``; a niche enum is a ``ptr``."""
        if et.niche:
            return self.ptr_type
        lay = T.enum_layout(et)
        if lay is None:
            raise CodegenInternalError(f"enum without a layout: {et}")
        tag = ir.IntType(lay.tag.bits)
        if lay.units == 0:
            return ir.LiteralStructType([tag])
        unit: ir.Type = ir.IntType(lay.unit_bits)
        if lay.unit_bits > 128:
            # A payload aligned past 16 bytes (a wide vector, phase 5.3): LLVM
            # aligns an integer wider than i128 to 16 only, but a vector of
            # i64 to its size, as `types.layout_of` does (decisions D-329).
            unit = ir.VectorType(ir.IntType(64), lay.unit_bits // 64)
        return ir.LiteralStructType([tag, ir.ArrayType(unit, lay.units)])

    def overflow_intrinsic(self, op: str, ty: T.IntType) -> ir.Function:
        """``llvm.{s,u}{add,sub,mul}.with.overflow.iN``: ``{ iN, i1 }``."""
        sign = "u"
        if ty.signed:
            sign = "s"
        name = f"llvm.{sign}{op}.with.overflow.i{ty.bits}"
        fn = self.intrinsics.get(name)
        if fn is not None:
            return fn
        it = ir.IntType(ty.bits)
        fnty = ir.FunctionType(ir.LiteralStructType([it, ir.IntType(1)]), [it, it])
        fn = ir.Function(self.module, fnty, name=name)
        self.intrinsics[name] = fn
        return fn

    def struct_layout(self, st: T.StructType) -> StructLayout:
        layout = self.layouts.get(st.uid)
        if layout is not None:
            return layout
        index = self.struct_index.get(st.uid)
        if index is None:  # not listed in prog.structs (hand-built CIR)
            index = len(self.struct_index) + 1
            self.struct_index[st.uid] = index
        llty = self.context.get_identified_type(struct_type_name(st, index), st.packed)
        order = field_order(st)
        llvm_index: list[int] = []
        for _ in st.fields:
            llvm_index.append(0)
        if not st.is_union:
            for pos in range(len(order)):
                llvm_index[order[pos]] = pos
        layout = StructLayout(llty, llvm_index)
        # Register before building the body so self-referential types (through
        # pointers) terminate.
        self.layouts[st.uid] = layout
        body: list[ir.Type] = []
        if st.is_union:
            # Phase 6a (D-332): the union's bytes as units of its alignment;
            # every member is addressed at the union's own address.
            size = T.size_of(st)
            unit = T.align_of(st)
            if size > 0:
                body.append(ir.ArrayType(ir.IntType(unit * 8), size // unit))
            llty.set_body(*body)
            return layout
        for decl_index in order:
            body.append(self.mem_type(st.fields[decl_index].ty))
        llty.set_body(*body)
        return layout

    def field_index(self, ty: T.Type, index: int) -> int:
        if isinstance(ty, T.StructType):
            return self.struct_layout(ty).llvm_index[index]
        if isinstance(ty, T.TupleType) or isinstance(ty, T.SliceType):
            return index
        raise CodegenInternalError(f"field projection on {ty}")

    def vector_constant(self, vt: T.VectorType, lanes: tuple) -> ir.Constant:
        """A constant ``<N x T>`` (a NaN lane keeps its bits, as a scalar
        float constant does)."""
        elem = vt.elem
        vals: list = []
        for x in lanes:
            if isinstance(elem, T.FloatType):
                fx = float(x)
                if fx != fx:
                    vals.append(ir.FormattedConstant(self.mem_type(elem), "0x%016X" % CT.f64_bits(fx)))
                else:
                    vals.append(ir.Constant(self.mem_type(elem), fx))
            elif isinstance(elem, T.IntType):
                vals.append(ir.Constant(self.mem_type(elem), normalize_int(int(x), elem.bits)))
            else:
                vals.append(ir.Constant(ir.IntType(1), 1 if x else 0))
        return ir.Constant(ir.VectorType(self.mem_type(elem), vt.lanes), vals)

    def llvm_intrinsic(self, name: str, ret: ir.Type, params: list) -> ir.Function:
        """The declaration of an LLVM intrinsic ``name`` (once per module)."""
        fn = self.intrinsics.get(name)
        if fn is None:
            fn = ir.Function(self.module, ir.FunctionType(ret, params), name=name)
            self.intrinsics[name] = fn
        return fn

    def mem_intrinsic(self, name: str) -> ir.Function:
        """``llvm.memcpy`` / ``llvm.memmove`` on opaque pointers, i64 size."""
        if name == "memcpy" and self.memcpy_fn is not None:
            return self.memcpy_fn
        if name == "memmove" and self.memmove_fn is not None:
            return self.memmove_fn
        fnty = ir.FunctionType(ir.VoidType(), [self.ptr_type, self.ptr_type, ir.IntType(64), ir.IntType(1)])
        llfn = ir.Function(self.module, fnty, name="llvm." + name + ".p0.p0.i64")
        if name == "memcpy":
            self.memcpy_fn = llfn
        else:
            self.memmove_fn = llfn
        return llfn

    def memset_intrinsic(self) -> ir.Function:
        """``llvm.memset.p0.i64`` (phase 5b's "mem.set")."""
        fn = self.intrinsics.get("llvm.memset.p0.i64")
        if fn is not None:
            return fn
        fnty = ir.FunctionType(ir.VoidType(), [self.ptr_type, ir.IntType(8), ir.IntType(64), ir.IntType(1)])
        fn = ir.Function(self.module, fnty, name="llvm.memset.p0.i64")
        self.intrinsics["llvm.memset.p0.i64"] = fn
        return fn

    def cpu_features_global(self) -> ir.Value:
        """The private global behind ``std.arch.cpu_has`` (phase 5.3, D-327):
        bit k is feature k of ``targets.FEATURES[arch]``; the start-up
        (``cpu_detect``) fills it before any thread runs."""
        gv = self.module.globals.get(".charmi.cpu_features")
        if gv is None:
            gv = ir.GlobalVariable(self.module, I64, name=".charmi.cpu_features")
            gv.linkage = "internal"
            gv.initializer = ir.Constant(I64, 0)
        return gv

    def process_state_global(self) -> ir.Value:
        """The zero-initialized private global behind ``heap.process_state``
        (phase 5b): ``PROCESS_STATE_SIZE`` bytes aligned to 16, one per
        program, holding std's process-lifetime allocator state."""
        gv = self.module.globals.get(".charmi.process_state")
        if gv is None:
            arr = ir.ArrayType(ir.IntType(8), PROCESS_STATE_SIZE)
            gv = ir.GlobalVariable(self.module, arr, name=".charmi.process_state")
            gv.linkage = "internal"
            gv.align = 16
            gv.initializer = ir.Constant(arr, None)
        return gv

    def c_state_global(self) -> ir.Value:
        """The zero-initialized private global behind ``heap.c_state``
        (phase 7g, D-509): ``C_STATE_SIZE`` bytes aligned to 16, the state of
        std.heap.cmalloc, the allocator `--c-malloc=charmi` gives C code.
        Emitted only when a function uses it, so other programs are
        unchanged."""
        gv = self.module.globals.get(".charmi.c_state")
        if gv is None:
            arr = ir.ArrayType(ir.IntType(8), C_STATE_SIZE)
            gv = ir.GlobalVariable(self.module, arr, name=".charmi.c_state")
            gv.linkage = "internal"
            gv.align = 16
            gv.initializer = ir.Constant(arr, None)
        return gv

    def ret_type(self, ret: T.Type, is_main: bool) -> ir.Type:
        if is_novalue(ret):
            if is_main:
                return I32  # `pub fn main() void` exits with status 0 (D-016)
            return ir.VoidType()
        return self.mem_type(ret)

    # --- declarations -----------------------------------------------------

    def declare_extern(self, ext: cir.ExternFn) -> ir.Function:
        existing = self.externs.get(ext)
        if existing is not None:
            return existing
        sig = self.c_sig(ext.params, ext.ret, ext.variadic)
        fnty = sig.fnty
        own = self.exports_by_symbol.get(ext.name)
        if own is not None:
            # The program defines the symbol (`--c-malloc=charmi`'s malloc
            # family, D-510; sema checked the C signatures agree): the
            # extern is a call of that definition.
            w = self.c_entry(own)
            if w.function_type != fnty:
                raise CodegenInternalError(f"the extern `{ext.name}` does not match its `@export`")
            self.externs[ext] = w
            return w
        same = self.externs_by_name.get(ext.name)
        if same is not None:
            # Sema accepts several declarations of one C function only with
            # identical signatures (T026, D-089), so they share one LLVM
            # declaration, ABI attributes included.
            first = self.extern_decls_by_name[ext.name]
            if not same_extern_signature(first, ext):
                raise CodegenInternalError(f"conflicting declarations of extern function `{ext.name}`")
            self.externs[ext] = same
            return same
        llfn = ir.Function(self.module, fnty, name=ext.name)
        llfn.attributes.add("nounwind")
        if isinstance(ext.ret, T.NeverType):
            llfn.attributes.add("noreturn")
        self.apply_c_attrs(llfn, sig)
        self.externs[ext] = llfn
        self.externs_by_name[ext.name] = llfn
        self.extern_decls_by_name[ext.name] = ext
        return llfn

    # --- the C ABI (phase 6a, decisions D-334) -----------------------------

    def c_type(self, ct: "cabi.CType") -> ir.Type:
        if ct.kind == "int":
            return ir.IntType(ct.bits)
        if ct.kind == "ptr":
            return self.ptr_type
        if ct.kind == "float":
            return ir.FloatType()
        if ct.kind == "double":
            return ir.DoubleType()
        if ct.kind == "v2float":
            return ir.VectorType(ir.FloatType(), 2)
        if ct.kind == "array":
            assert ct.elem is not None
            return ir.ArrayType(self.c_type(ct.elem), ct.count)
        if ct.kind == "hfa":
            # An AArch64 HFA result: a named struct of its floats, as clang
            # returns a struct (LLVM returns it in s0.. / d0..).
            assert ct.elem is not None
            name = "charmi:hfa." + ct.elem.kind + "." + str(ct.count)
            got = self.hfa_types.get(name)
            if got is None:
                elem = self.c_type(ct.elem)
                ity = self.context.get_identified_type(name)
                elems: list[ir.Type] = []
                for _ in range(ct.count):
                    elems.append(elem)
                ity.set_body(*elems)
                got = ity
                self.hfa_types[name] = got
            return got
        raise CodegenInternalError(f"no LLVM type for the C part {ct.kind}")

    def c_part_type(self, a: "cabi.ArgABI", k: int, ty: T.Type) -> ir.Type:
        part = a.parts[k]
        if part.kind == "mem":
            return self.mem_type(ty)
        return self.c_type(part)

    def c_sig(self, params: list[T.Type], ret: T.Type, variadic: bool) -> CSig:
        """The C signature of a function with these fixed parameters and
        result on the target (``cabi.classify``), memoized by its `extern
        "c" fn` type."""
        key = T.FnType(tuple(params), ret, variadic, True)
        got = self.c_sigs.get(key)
        if got is not None:
            return got
        abi = cabi.classify(list(params), ret, str(self.module.triple))
        llparams: list[ir.Type] = []
        attrs: list[list[str]] = []
        if abi.ret.kind == "sret":
            llparams.append(self.ptr_type)
            attrs.append(["sret(" + str(self.mem_type(ret)) + ")", "align " + str(abi.ret.align)])
        k = 0
        while k < len(params):
            a = abi.params[k]
            p = params[k]
            k += 1
            if a.kind == "ignore":
                continue
            if a.kind == "direct":
                llparams.append(self.c_part_type(a, 0, p))
                raw: list[str] = []
                if a.ext != "":
                    raw.append(a.ext)
                if a.alignstack > 0:
                    raw.append("alignstack(" + str(a.alignstack) + ")")
                attrs.append(raw)
            elif a.kind == "pair":
                llparams.append(self.c_part_type(a, 0, p))
                attrs.append([])
                llparams.append(self.c_part_type(a, 1, p))
                attrs.append([])
            elif a.kind == "byval":
                llparams.append(self.ptr_type)
                attrs.append(["byval(" + str(self.mem_type(p)) + ")", "align " + str(a.align)])
            else:  # "ref": a pointer to the caller's copy
                llparams.append(self.ptr_type)
                attrs.append([])
        r = abi.ret
        ret_attr = ""
        if r.kind == "ignore" or r.kind == "sret":
            rty: ir.Type = ir.VoidType()
        elif r.kind == "direct":
            if r.parts[0].kind == "mem":
                rty = self.ret_type(ret, False)
                ret_attr = r.ext
            else:
                rty = self.c_type(r.parts[0])
        else:
            rty = ir.LiteralStructType([self.c_type(r.parts[0]), self.c_type(r.parts[1])])
        sig = CSig(abi, ir.FunctionType(rty, llparams, var_arg=variadic), attrs, ret_attr)
        self.c_sigs[key] = sig
        return sig

    def apply_c_attrs(self, llfn: ir.Function, sig: CSig) -> None:
        k = 0
        while k < len(sig.arg_attrs):
            if len(sig.arg_attrs[k]) > 0:
                llfn.args[k].attributes = CArgAttributes(sig.arg_attrs[k])
            k += 1
        if sig.ret_attr != "":
            llfn.return_value.add_attribute(sig.ret_attr)

    def c_entry(self, fn: cir.Function) -> ir.Function:
        """The C-ABI entry of ``fn`` (an `@export` or an item-level `extern
        "c" fn`, D-333, D-335): `@sym` with external linkage, or the
        internal `@"charmi:c:<symbol>"` whose address is the `extern "c" fn`
        value.  Declared here; ``CEntryGen`` writes its body."""
        got = self.c_entries.get(fn)
        if got is not None:
            return got
        params: list[T.Type] = []
        for lid in fn.params:
            params.append(fn.locals[lid].ty)
        sig = self.c_sig(params, fn.ret, False)
        name = fn.c_symbol
        if name == "":
            name = "charmi:c:" + fn.symbol
        w = ir.Function(self.module, sig.fnty, name=name)
        if fn.c_symbol == "":
            w.linkage = "internal"
        w.attributes.add("nounwind")
        if isinstance(fn.ret, T.NeverType):
            w.attributes.add("noreturn")
        self.apply_c_attrs(w, sig)
        self.c_entries[fn] = w
        self.c_entry_order.append(fn)
        return w

    def foreign_limit(self) -> ir.Function:
        """``@"charmi:foreign_limit"()`` (phase 6a, D-336): on a thread
        Charmi did not start (the `@recursive` limit is still 0), sets the
        limit ``FOREIGN_STACK`` below the stack pointer -- what P007 checked
        the C entry against (no C library is asked for the thread's stack:
        POSIX has no call for it, D-458)."""
        if self.foreign_limit_fn is not None:
            return self.foreign_limit_fn
        fn = ir.Function(self.module, ir.FunctionType(ir.VoidType(), []), name="charmi:foreign_limit")
        fn.linkage = "internal"
        fn.attributes.add("nounwind")
        fn.attributes.add("noinline")
        self.foreign_limit_fn = fn
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        sp = b.ptrtoint(b.call(self.stacksave(), []), I64, name="sp")
        limit = b.select(b.icmp_unsigned(">", sp, ir.Constant(I64, FOREIGN_STACK)),
                         b.sub(sp, ir.Constant(I64, FOREIGN_STACK)), ir.Constant(I64, 1))
        b.store(limit, self.stack_limit())
        b.ret_void()
        return fn

    def add_c_abi_attrs(self, llfn: ir.Function, params: list[T.Type], ret: T.Type) -> None:
        """C ABI extension attributes for integers narrower than 32 bits and
        bool, as clang emits them (decisions D-030)."""
        k = 0
        for p in params:
            if is_novalue(p):
                continue
            attr = ext_attr(p)
            if attr:
                llfn.args[k].add_attribute(attr)
            k += 1
        attr = ext_attr(ret)
        if attr:
            llfn.return_value.add_attribute(attr)

    def charmi_fn_type(self, param_types: list[T.Type], ret: T.Type, is_main: bool) -> ir.FunctionType:
        """The LLVM type of a Charmi function with these parameter and
        result types (D-065: a leading `sret` pointer for a large result,
        large parameters by pointer; void/never parameters dropped).  An
        indirect call through a `fn` value uses the same type (D-090)."""
        params: list[ir.Type] = []
        sret = by_pointer(ret)
        if sret:
            params.append(self.ptr_type)  # where the result goes (D-065)
        for ty in param_types:
            if by_pointer(ty):
                params.append(self.ptr_type)
            elif not is_novalue(ty):
                params.append(self.mem_type(ty))
        ret_llty = self.ret_type(ret, is_main)
        if sret:
            ret_llty = ir.VoidType()
        return ir.FunctionType(ret_llty, params)

    def declare_function(self, fn: cir.Function) -> ir.Function:
        is_main = fn.symbol == "main"
        param_types: list[T.Type] = []
        sret = by_pointer(fn.ret)
        for lid in fn.params:
            param_types.append(fn.locals[lid].ty)
        fnty = self.charmi_fn_type(param_types, fn.ret, is_main)
        llfn = ir.Function(self.module, fnty, name=llvm_symbol(fn))
        # LLVM reports the frame it lays out for the function (D-130).
        llfn.attributes = FrameSizeAttributes()
        if len(fn.target_features) > 0:
            # Compiled with extra CPU features (phase 5.3, spec 8.3, D-325).
            ti = self.opts.target
            if not isinstance(ti, targets.TargetInfo):
                ti = targets.default_target()
            llfn.attributes = FeatureAttributes(targets.fn_features_attr(ti, fn.target_features))
        if is_main or fn is self.prog.test_main:
            # Called once by the start-up (D-132), never inlined into it: its
            # frame is the first of the stack bound (also the test runner's,
            # phase 5a, D-215).
            llfn.linkage = "internal"
            llfn.attributes.add("noinline")
        elif not fn.is_export or fn.c_abi:
            # A function C calls keeps the Charmi convention; its C entry
            # (``c_entry``) is the exported symbol (phase 6a, D-335).
            llfn.linkage = "internal"
        else:
            self.add_c_abi_attrs(llfn, param_types, fn.ret)
        llfn.attributes.add("nounwind")
        if isinstance(fn.ret, T.NeverType):
            llfn.attributes.add("noreturn")
        if is_size_opt(self.opts.opt_level):
            llfn.attributes.add("optsize")
        k = 0
        if sret:
            llfn.args[0].name = "sret"
            k = 1
        for lid in fn.params:
            loc = fn.locals[lid]
            if is_novalue(loc.ty):
                continue
            llfn.args[k].name = "arg." + local_name(loc)
            k += 1
        self.functions[fn] = llfn
        return llfn

    def thread_local_i64(self, name: str) -> ir.GlobalVariable:
        gv = ir.GlobalVariable(self.module, I64, name=name)
        gv.linkage = "internal"
        # llvmlite has no thread-local flag; the storage class is printed
        # where LLVM expects `thread_local` (after the linkage).  A static
        # build's thread-locals are in the executable itself: local-exec
        # (no `__tls_get_addr` in PIC code, phase 7f, D-502); a dynamic build
        # keeps general-dynamic, which its linker relaxes.
        gv.storage_class = "thread_local(localexec)" if is_static(self.opts) else "thread_local"
        gv.initializer = ir.Constant(I64, 0)
        gv.align = 8
        return gv

    def depth_global(self, fn: cir.Function) -> ir.GlobalVariable:
        """The thread-local activation count of the `@recursive` ``fn``."""
        gv = self.depth_globals.get(fn)
        if gv is None:
            # `charmi:` cannot start the link name of a Charmi function
            # (those are `charmi.` + a qualified name, resolve.link_name).
            gv = self.thread_local_i64("charmi:depth:" + fn.symbol)
            self.depth_globals[fn] = gv
        return gv

    def stack_limit(self) -> ir.GlobalVariable:
        """The thread-local lowest stack pointer an `@recursive` prologue
        accepts (0 until the thread's entry sets it)."""
        if self.limit_global is None:
            self.limit_global = self.thread_local_i64("charmi:stack_limit")
        return self.limit_global

    def recursive_functions(self) -> list[cir.Function]:
        """The emitted `@recursive` functions, by symbol (D-129's counts)."""
        out: list[cir.Function] = []
        for fn in self.prog.functions:
            if fn.max_depth > 0:
                out.append(fn)
        out.sort(key=lambda f: f.symbol)
        return out

    def heap_stripe_slot(self) -> ir.GlobalVariable:
        """``heap.tls_stripe``'s thread-local word (phase 7h, D-521)."""
        gv = self.module.globals.get("charmi:heap_stripe")
        if gv is None:
            gv = self.thread_local_i64("charmi:heap_stripe")
        return gv

    def fiber_slot(self) -> ir.GlobalVariable:
        """``fiber.tls_slot``'s thread-local word (phase 6i, D-391)."""
        if self.fiber_slot_global is None:
            self.fiber_slot_global = self.thread_local_i64("charmi:fiber_slot")
        return self.fiber_slot_global

    def fiber_switch(self) -> ir.Value:
        """``charmi:fiber_switch(from, to, entry)``: the switch of the target
        (``fiber_switch_asm``) as its machine code (``fiber_switch_code``),
        a constant in the text section, called through its address; the
        call clobbers what any call does and may read and write any memory."""
        if self.fiber_switch_fn is None:
            code = fiber_switch_code(str(self.module.triple))
            arr = ir.ArrayType(ir.IntType(8), len(code))
            gv = ir.GlobalVariable(self.module, arr, name="charmi:fiber_switch")
            gv.linkage = "internal"
            gv.global_constant = True
            gv.align = 16
            if is_darwin(target_triple(self.opts)):
                gv.section = "__TEXT,__text,regular,pure_instructions"
            else:
                gv.section = ".text"
            gv.initializer = ir.Constant(arr, bytearray(code))
            self.fiber_switch_fn = gv
        return self.fiber_switch_fn

    def spawn_chdir(self, b: ir.IRBuilder) -> ir.Value:
        """``int NAME(posix_spawn_file_actions_t *, const char *)``, NAME the
        ``addchdir`` file action the target's <spawn.h> declares (the
        POSIX.1-2024 name, else the ``_np`` one; ``sys.spawn_addchdir``,
        decisions D-458)."""
        name = str(self.opts.c_fact("spawn_chdir"))
        fnty = ir.FunctionType(I32, [self.ptr_type, self.ptr_type])
        existing = self.module.globals.get(name)
        if existing is None:
            f = ir.Function(self.module, fnty, name=name)
            f.attributes.add("nounwind")
            return f
        if isinstance(existing, ir.Function) and existing.function_type == fnty:
            return existing
        return b.bitcast(existing, ir.PointerType(fnty))

    def c_free_fn(self) -> tuple[ir.Function, bool]:
        """The C library's `free_sized` when the target's <stdlib.h> declares
        it (and True), else its `free` (``heap.c_free``, phase 7h, D-519):
        through ``declare_extern``, so std's own `free` externs and
        `--c-malloc=charmi`'s `@export("free")` share the one function."""
        d = self.opts.c_fact("malloc")
        sized = isinstance(d, dict) and d.get("free") == "free_sized"
        p8 = T.RawPtrType(T.U8, True)
        if sized:
            ext = cir.ExternFn(name="free_sized", params=[p8, T.USIZE], ret=T.VOID, stack_hint=4096)
        else:
            ext = cir.ExternFn(name="free", params=[p8], ret=T.VOID, stack_hint=4096)
        key = ext.name
        got = self.c_free_cache.get(key)
        if got is None:
            same = self.extern_decls_by_name.get(key)
            got = self.declare_extern(same if same is not None else ext)
            self.c_free_cache[key] = got
        return got, sized

    def c_layout_global(self) -> ir.Value:
        """The private constant behind ``sys.c_layout`` (decisions D-458):
        ``[C_LAYOUT_WORDS x i64]`` of the target's C headers -- the offsets
        of ``struct stat``'s ``st_mode``, ``st_size``, ``st_mtim.tv_sec`` and
        ``.tv_nsec``, then the sizes of ``pthread_mutex_t`` and
        ``pthread_cond_t`` (``cheaders.c_layout``)."""
        gv = self.module.globals.get(".charmi.c_layout")
        if gv is None:
            d = self.opts.c_fact("layout")
            vals = [0] * len(C_LAYOUT_FIELDS)
            if isinstance(d, dict) and len(d) > 0:
                vals = [int(d[k]) for k in C_LAYOUT_FIELDS]
            arr = ir.ArrayType(I64, len(vals))
            gv = ir.GlobalVariable(self.module, arr, name=".charmi.c_layout")
            gv.linkage = "private"
            gv.global_constant = True
            gv.unnamed_addr = True
            gv.align = 8
            gv.initializer = ir.Constant(arr, vals)
        return gv

    def errno_location(self, b: ir.IRBuilder) -> ir.Value:
        """The C library's errno-address function (``sys.errno_location``,
        decisions D-457): ``int *NAME(void)``, NAME what the target's
        ``<errno.h>`` expands ``errno`` to (``cheaders``, through
        ``Options.c_fact``), called through a cast when the program
        declared the name with another type."""
        if self.errno_location_fn is None:
            name = str(self.opts.c_fact("errno"))
            fnty = ir.FunctionType(self.ptr_type, [])
            existing = self.module.globals.get(name)
            if existing is None:
                f = ir.Function(self.module, fnty, name=name)
                f.attributes.add("nounwind")
                existing = f
            self.errno_location_fn = existing
        f = self.errno_location_fn
        fnty = ir.FunctionType(self.ptr_type, [])
        if isinstance(f, ir.Function) and f.function_type == fnty:
            return f
        return b.bitcast(f, ir.PointerType(fnty))

    def fiber_entry(self) -> ir.Function:
        """``charmi:fiber_entry(ctx)``, where a fresh fiber stack starts
        (``fiber_switch`` jumps to it): it marks the context started, gives
        the stack its `@recursive` limit and zero activation counts (each
        stack has its own, D-129), and calls the context's
        ``fn(*mut u8) never`` with its argument."""
        if self.fiber_entry_fn is None:
            fnty = ir.FunctionType(ir.VoidType(), [self.ptr_type])
            fn = ir.Function(self.module, fnty, name="charmi:fiber_entry")
            fn.attributes = FrameSizeAttributes()
            fn.linkage = "internal"
            fn.attributes.add("nounwind")
            fn.attributes.add("noinline")
            fn.attributes.add("noreturn")
            b = ir.IRBuilder(fn.append_basic_block("entry"))
            ctx = fn.args[0]

            def field(off: int) -> ir.Value:
                return b.gep(ctx, [ir.Constant(I64, off)], source_etype=ir.IntType(8))

            b.store(ir.Constant(I64, 0), field(FIBER_CTX_FRESH))
            if self.has_recursive:
                b.store(b.load(field(FIBER_CTX_LIMIT), typ=I64), self.stack_limit())
                for rf in self.recursive_functions():
                    b.store(ir.Constant(I64, 0), self.depth_global(rf))
            run = b.load(field(FIBER_CTX_RUN), typ=ir.PointerType(fnty))
            arg = b.load(field(FIBER_CTX_ARG), typ=self.ptr_type)
            call = b.call(run, [arg])
            call.attributes.add("noreturn")
            b.unreachable()
            self.fiber_entry_fn = fn
        return self.fiber_entry_fn

    def stacksave(self) -> ir.Function:
        if self.stacksave_fn is None:
            self.stacksave_fn = ir.Function(self.module, ir.FunctionType(self.ptr_type, []),
                                            name="llvm.stacksave.p0")
            self.stacksave_fn.attributes.add("nounwind")
        return self.stacksave_fn

    def range_metadata(self, ty: T.RangeType) -> ir.Value:
        """``!{iN lo, iN hi}`` for loads of ``Range(T, lo, hi)`` (LLVM's
        half-open, possibly wrapping ``!range``; D-123), one node per type."""
        key = (ty.base.bits, ty.lo, ty.hi)
        md = self.range_mds.get(key)
        if md is None:
            llty = ir.IntType(ty.base.bits)
            md = self.module.add_metadata([ir.Constant(llty, normalize_int(ty.lo, ty.base.bits)),
                                           ir.Constant(llty, normalize_int(ty.hi, ty.base.bits))])
            self.range_mds[key] = md
        return md

    def string_global(self, data: bytes) -> ir.GlobalVariable:
        gv = self.strings.get(data)
        if gv is not None:
            return gv
        raw = bytearray(data)
        raw.append(0)
        arr = ir.ArrayType(ir.IntType(8), len(raw))
        name = ".str" if not self.strings else f".str.{len(self.strings)}"
        gv = ir.GlobalVariable(self.module, arr, name=name)
        gv.linkage = "private"
        gv.unnamed_addr = True
        gv.global_constant = True
        gv.align = 1
        gv.initializer = ir.Constant(arr, raw)
        self.strings[data] = gv
        return gv

    def static_global(self, obj: CT.MemObject) -> ir.GlobalVariable:
        """The private constant global holding the static object ``obj``
        (decisions D-140), emitted like a string literal (but with an
        address of its own, D-144): its bytes as the
        layout of ``obj.ty`` (``comptime.static_image``), a packed struct of
        byte runs and ``ptr`` relocations when it points to other static
        data; aligned like ``obj.ty``."""
        if obj.data is not None:
            return self.string_global(obj.data)
        gv = self.statics.get(obj)
        if gv is not None:
            return gv
        data, relocs = CT.static_image(obj)
        i8 = ir.IntType(8)
        if len(relocs) == 0:
            llty: ir.Type = ir.ArrayType(i8, len(data))
        else:
            parts: list[ir.Type] = []
            pos = 0
            for off, _target in relocs:
                if off > pos:
                    parts.append(ir.ArrayType(i8, off - pos))
                parts.append(self.ptr_type)
                pos = off + 8
            if pos < len(data):
                parts.append(ir.ArrayType(i8, len(data) - pos))
            llty = ir.LiteralStructType(parts, packed=True)
        gv = ir.GlobalVariable(self.module, llty, name=f".static.{len(self.statics)}")
        gv.linkage = "private"
        # Not `unnamed_addr`: each static object has its own address at
        # every optimization level (LLVM may merge `unnamed_addr` constants
        # with equal bytes only when optimizing, and only those go to
        # mergeable sections the linker folds), so `&A[0] as *u32 == &B[0]
        # as *u32` prints what -O0 prints (decisions D-098, D-144).
        gv.unnamed_addr = False
        gv.global_constant = True
        align = T.align_of(obj.ty)
        if align < 1:
            align = 1
        gv.align = align
        self.statics[obj] = gv
        if len(relocs) == 0:
            if len(data) == 0:
                gv.initializer = ir.Constant(llty, None)
            else:
                gv.initializer = ir.Constant(llty, bytearray(data))
            return gv
        vals: list[ir.Value] = []
        pos = 0
        for off, target in relocs:
            if off > pos:
                vals.append(ir.Constant(ir.ArrayType(i8, off - pos), bytearray(data[pos:off])))
            if isinstance(target, bytes):
                tgv = self.string_global(target)
            else:
                assert isinstance(target, CT.MemObject)
                tgv = self.static_global(target)
            vals.append(ir.values.FormattedConstant(self.ptr_type, tgv.get_reference()))
            pos = off + 8
        if pos < len(data):
            vals.append(ir.Constant(ir.ArrayType(i8, len(data) - pos), bytearray(data[pos:])))
        gv.initializer = ir.Constant(llty, vals)
        return gv

    def const_value(self, c: cir.Const) -> ir.Value:
        """A constant as an LLVM constant expression, for a global's
        initializer (a table slot, phase 4h) as well as an operand: static
        data (D-140) -- a `&T` is its address, a `[]T` the slice over its
        whole array --, a string literal's address, a scalar, a function's
        address."""
        ty = c.ty
        v = c.value
        if isinstance(v, bytes):
            return ir.values.FormattedConstant(self.ptr_type, self.string_global(v).get_reference())
        if isinstance(v, CT.MemObject):
            gv = self.static_global(v)
            ref = ir.values.FormattedConstant(self.ptr_type, gv.get_reference())
            if isinstance(ty, T.SliceType):
                n = 0
                if isinstance(v.ty, T.ArrayType):
                    n = v.ty.length
                return ir.Constant(self.mem_type(ty), [ref, ir.Constant(ir.IntType(T.POINTER_BITS), n)])
            return ref
        if isinstance(ty, T.BoolType):
            if v:
                return ir.Constant(ir.IntType(1), 1)
            return ir.Constant(ir.IntType(1), 0)
        if isinstance(ty, T.RangeType):
            ty = ty.base
        if isinstance(ty, T.IntType) and isinstance(v, int):
            return ir.Constant(ir.IntType(ty.bits), normalize_int(v, ty.bits))
        if isinstance(ty, T.FloatType) and isinstance(v, (int, float)) and not isinstance(v, bool):
            fv = float(v)
            if fv != fv:
                return ir.FormattedConstant(self.mem_type(ty), "0x%016X" % CT.f64_bits(fv))
            return ir.Constant(self.mem_type(ty), fv)
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return ir.Constant(self.empty_type, None)
        if isinstance(ty, T.RawPtrType) and (v is None or v == 0):
            return ir.Constant(self.ptr_type, None)
        if isinstance(ty, T.FnType) and isinstance(v, cir.Function):
            if ty.c_abi:
                return ir.values.FormattedConstant(self.ptr_type, self.c_entry(v).get_reference())
            return ir.values.FormattedConstant(self.ptr_type, self.callee(v).get_reference())
        if isinstance(ty, T.FnType) and isinstance(v, cir.ExternFn):
            return ir.values.FormattedConstant(self.ptr_type, self.declare_extern(v).get_reference())
        if T.is_niche(ty) and v is None:
            return ir.Constant(self.ptr_type, None)
        raise CodegenInternalError(f"unsupported constant {v!r}: {ty}")

    def callee(self, func: "cir.Function | cir.ExternFn") -> ir.Function:
        if isinstance(func, cir.ExternFn):
            return self.declare_extern(func)
        llfn = self.functions.get(func)
        if llfn is None:
            raise CodegenInternalError(
                f"call to function `{func.name}` that is not part of the program"
            )
        return llfn

    # --- driver -----------------------------------------------------------

    def run(self) -> str:
        for st in self.prog.structs:
            self.struct_layout(st)
        for ext in self.prog.externs:
            self.declare_extern(ext)
        for fn in self.prog.functions:
            self.declare_function(fn)
        for fn in self.prog.functions:
            if fn.c_abi and fn.c_symbol != "":
                self.c_entry(fn)  # an `@export` (phase 6a, D-335)
        self.declare_vtables()
        for fn in self.prog.functions:
            FunctionGen(self, fn, self.functions[fn]).run()
        k = 0
        while k < len(self.c_entry_order):
            fn = self.c_entry_order[k]
            CEntryGen(self, fn, self.c_entries[fn]).run()
            k += 1
        tm = self.prog.test_main
        if tm is not None and tm in self.functions:
            # A test executable (phase 5a, D-215): the start-up runs the
            # runner with the index the C `main` parsed; a user `main` is an
            # ordinary function nothing calls.
            StartupGen(self, self.functions[tm], tm, self.prog.test_count).run()
            return str(self.module)
        started = False
        for fn in self.prog.functions:
            if fn.symbol == "main":
                StartupGen(self, self.functions[fn], fn).run()
                started = True
        if not started and self.module.globals.get(".charmi.cpu_features") is not None:
            # A library build: a constructor fills the CPU features (D-327).
            self.add_constructor(self.cpu_detect())
        return str(self.module)

    def add_constructor(self, fn: ir.Function) -> None:
        """``fn`` in ``llvm.global_ctors`` (runs before `main`)."""
        entry = ir.LiteralStructType([I32, self.ptr_type, self.ptr_type])
        arr = ir.ArrayType(entry, 1)
        gv = ir.GlobalVariable(self.module, arr, name="llvm.global_ctors")
        gv.linkage = "appending"
        ref = ir.values.FormattedConstant(self.ptr_type, fn.get_reference())
        gv.initializer = ir.Constant(arr, [ir.Constant.literal_struct([ir.Constant(I32, 65535), ref,
                                                                         ir.Constant(self.ptr_type, None)])])

    def cpu_detect(self) -> ir.Function:
        """``charmi:cpu_detect`` (phase 5.3, D-327): fills
        ``.charmi.cpu_features`` once, before any thread exists -- on
        x86-64 from ``cpuid`` (and ``xgetbv`` for the AVX state the OS
        saves), on Linux AArch64 from ``getauxval(AT_HWCAP)``, on macOS
        AArch64 from ``sysctlbyname`` (phase 6h), elsewhere the
        architecture's baseline."""
        existing = self.module.globals.get("charmi:cpu_detect")
        if isinstance(existing, ir.Function):
            return existing
        fn = ir.Function(self.module, ir.FunctionType(ir.VoidType(), []), name="charmi:cpu_detect")
        fn.attributes = FrameSizeAttributes()  # its frame is reported like any other (P007)
        fn.linkage = "internal"
        fn.attributes.add("nounwind")
        fn.attributes.add("noinline")
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        ti = self.opts.target
        if not isinstance(ti, targets.TargetInfo):
            ti = targets.default_target()
        bits: ir.Value = ir.Constant(I64, 0)
        if ti.arch == "x86_64":
            bits = self.x86_features(fn, b)
        elif ti.os == "macos":
            bits = self.macos_arm_features(fn, b)
        elif ti.os == "linux":
            hw = b.call(self.c_function("getauxval", I64, [I64]), [ir.Constant(I64, 16)])  # AT_HWCAP
            for fname, hbit in AARCH64_HWCAP:
                k = targets.feature_index("aarch64", fname)
                on = b.and_(b.lshr(hw, ir.Constant(I64, hbit)), ir.Constant(I64, 1))
                bits = b.or_(bits, b.shl(on, ir.Constant(I64, k)))
        else:
            base = 0
            for fname in targets.CPUS[ti.arch]["generic"]:
                base |= 1 << targets.feature_index(ti.arch, fname)
            bits = ir.Constant(I64, base)
        b.store(bits, self.cpu_features_global())
        b.ret_void()
        return fn

    def macos_arm_features(self, fn: ir.Function, b: ir.IRBuilder) -> ir.Value:
        """macOS AArch64 (phase 6h, D-388): each feature's
        ``sysctlbyname("hw.optional...")`` integer (``MACOS_ARM_SYSCTL``);
        a key the running macOS does not have leaves the feature off.  The
        architecture's baseline (NEON, FP) is always on."""
        base = 0
        for fname in targets.CPUS["aarch64"]["generic"]:
            base |= 1 << targets.feature_index("aarch64", fname)
        bits: ir.Value = ir.Constant(I64, base)
        val = b.alloca(I32, name="sysctl.val")
        size = b.alloca(I64, name="sysctl.len")
        sysctl = self.c_function("sysctlbyname", I32, [self.ptr_type, self.ptr_type, self.ptr_type,
                                                       self.ptr_type, I64])
        null = ir.Constant(self.ptr_type, None)
        for fname, key in MACOS_ARM_SYSCTL:
            k = targets.feature_index("aarch64", fname)
            b.store(ir.Constant(I32, 0), val)
            b.store(ir.Constant(I64, 4), size)
            name = b.bitcast(self.string_global(key.encode("ascii")), self.ptr_type)
            rc = b.call(sysctl, [name, b.bitcast(val, self.ptr_type), b.bitcast(size, self.ptr_type), null,
                                 ir.Constant(I64, 0)])
            on = b.and_(b.icmp_signed("==", rc, ir.Constant(I32, 0)),
                        b.icmp_signed("!=", b.load(val), ir.Constant(I32, 0)))
            bits = b.or_(bits, b.shl(b.zext(on, I64), ir.Constant(I64, k)))
        return bits

    def c_function(self, name: str, ret: ir.Type, params: list[ir.Type]) -> ir.Function:
        existing = self.module.globals.get(name)
        if isinstance(existing, ir.Function):
            return existing
        f = ir.Function(self.module, ir.FunctionType(ret, params), name=name)
        f.attributes.add("nounwind")
        return f

    def x86_features(self, fn: ir.Function, b: ir.IRBuilder) -> ir.Value:
        """The feature bits of this x86-64 CPU: `cpuid` leaves 1, 7 and
        0x80000001 (each only when the CPU has it), the AVX and AVX-512
        features only when `xgetbv` says the OS saves their registers."""
        regs = ir.LiteralStructType([I32, I32, I32, I32])
        cpuid = ir.InlineAsm(ir.FunctionType(regs, [I32, I32]), "cpuid", "={ax},={bx},={cx},={dx},{ax},{cx}",
                             side_effect=True)
        xgetbv = ir.InlineAsm(ir.FunctionType(ir.LiteralStructType([I32, I32]), [I32]), "xgetbv",
                              "={ax},={dx},{cx}", side_effect=True)
        zero = ir.Constant(I32, 0)
        r0 = b.call(cpuid, [zero, zero])
        max_leaf = b.extract_value(r0, 0)
        r1 = b.call(cpuid, [ir.Constant(I32, 1), zero])
        ecx1 = b.zext(b.extract_value(r1, 2), I64)
        edx1 = b.zext(b.extract_value(r1, 3), I64)
        # Leaf 7 only when the CPU has it (an absent leaf returns the
        # highest one's data).
        slot7 = b.alloca(I64, name="ebx7")
        b.store(ir.Constant(I64, 0), slot7)
        has7 = fn.append_basic_block("leaf7")
        after7 = fn.append_basic_block("after7")
        b.cbranch(b.icmp_unsigned(">=", max_leaf, ir.Constant(I32, 7)), has7, after7)
        b.position_at_end(has7)
        r7 = b.call(cpuid, [ir.Constant(I32, 7), zero])
        b.store(b.zext(b.extract_value(r7, 1), I64), slot7)
        b.branch(after7)
        b.position_at_end(after7)
        ebx7 = b.load(slot7, typ=I64)
        rx0 = b.call(cpuid, [ir.Constant(I32, 0x80000000), zero])
        slotx = b.alloca(I64, name="ecx81")
        b.store(ir.Constant(I64, 0), slotx)
        hasx = fn.append_basic_block("leaf81")
        afterx = fn.append_basic_block("after81")
        b.cbranch(b.icmp_unsigned(">=", b.extract_value(rx0, 0), ir.Constant(I32, 0x80000001)), hasx, afterx)
        b.position_at_end(hasx)
        rx = b.call(cpuid, [ir.Constant(I32, 0x80000001), zero])
        b.store(b.zext(b.extract_value(rx, 2), I64), slotx)
        b.branch(afterx)
        b.position_at_end(afterx)
        ecx81 = b.load(slotx, typ=I64)
        # The OS saves the AVX (XMM|YMM) and AVX-512 (opmask, ZMM) state.
        slotos = b.alloca(I64, name="xcr0")
        b.store(ir.Constant(I64, 0), slotos)
        hasos = fn.append_basic_block("osxsave")
        afteros = fn.append_basic_block("after_osxsave")
        osx = b.and_(b.lshr(ecx1, ir.Constant(I64, 27)), ir.Constant(I64, 1))
        b.cbranch(b.icmp_unsigned("!=", osx, ir.Constant(I64, 0)), hasos, afteros)
        b.position_at_end(hasos)
        xr = b.call(xgetbv, [zero])
        b.store(b.zext(b.extract_value(xr, 0), I64), slotos)
        b.branch(afteros)
        b.position_at_end(afteros)
        xcr0 = b.load(slotos, typ=I64)
        avx_os = b.zext(b.icmp_unsigned("==", b.and_(xcr0, ir.Constant(I64, 6)), ir.Constant(I64, 6)), I64)
        avx512_os = b.zext(b.icmp_unsigned("==", b.and_(xcr0, ir.Constant(I64, 0xE6)), ir.Constant(I64, 0xE6)), I64)
        regs_by_name = {"ecx1": ecx1, "edx1": edx1, "ebx7": ebx7, "ecx81": ecx81}
        bits: ir.Value = ir.Constant(I64, 0)
        for fname, reg, rbit, gate in X86_CPUID_BITS:
            on = b.and_(b.lshr(regs_by_name[reg], ir.Constant(I64, rbit)), ir.Constant(I64, 1))
            if gate == "avx":
                on = b.and_(on, avx_os)
            elif gate == "avx512":
                on = b.and_(on, avx512_os)
            k = targets.feature_index("x86_64", fname)
            bits = b.or_(bits, b.shl(on, ir.Constant(I64, k)))
        return bits


class FrameSizeAttributes(FunctionAttributes):
    """A defined function's attributes plus ``"warn-stack-size"="0"``: LLVM
    then reports the size of every non-empty frame it lays out ("stack frame
    size (N) exceeds limit (0) in function 'f'"), which ``emit_object``
    collects for the stack bound (P007, decisions D-130).  llvmlite's
    attribute sets hold only keyword attributes; the LLVM-C API the
    self-hosted compiler uses adds string attributes directly."""

    def _to_list(self, ret_type: ir.Type) -> list[str]:
        attrs = super()._to_list(ret_type)
        attrs.append('"warn-stack-size"="0"')
        return attrs


class CArgAttributes(ArgumentAttributes):
    """llvmlite's argument attributes plus raw ones (phase 6a, D-334):
    ``byval(T)`` / ``sret(T)`` name their type explicitly (an opaque pointer
    has no pointee for llvmlite to print) and ``alignstack(N)``."""

    def __init__(self, raw: list[str]) -> None:
        super().__init__()
        self.raw: list[str] = []
        for r in raw:
            self.raw.append(r)

    def _to_list(self, typ: ir.Type) -> list[str]:
        out = super()._to_list(typ)
        for r in self.raw:
            out.append(r)
        return out


class CSig:
    """The LLVM form of a C signature (``ModuleGen.c_sig``): its
    classification, function type and the raw attributes of each LLVM
    parameter (``arg_attrs``) and of the result."""

    def __init__(self, abi: "cabi.FnABI", fnty: ir.FunctionType, arg_attrs: list[list[str]], ret_attr: str):
        self.abi = abi
        self.fnty = fnty
        self.arg_attrs = arg_attrs
        self.ret_attr = ret_attr


class AlignBuilder(ir.IRBuilder):
    """An IR builder that knows which pointers address a field of a
    ``@repr(c, packed)`` struct (phase 6a, D-331): such a field may sit at
    any address, so loads and stores through it -- and through the pointers
    GEPs and casts derive from it -- get ``align 1`` unless the caller gives
    one."""

    def __init__(self) -> None:
        super().__init__()
        self.low: dict[int, ir.Value] = {}

    def mark_low(self, v: ir.Value) -> None:
        self.low[id(v)] = v

    def is_low(self, v: ir.Value) -> bool:
        got = self.low.get(id(v))
        return got is not None and got is v

    def load(self, ptr, name="", align=None, typ=None):  # type: ignore[override]
        if align is None and self.is_low(ptr):
            align = 1
        return super().load(ptr, name=name, align=align, typ=typ)

    def store(self, value, ptr, align=None):  # type: ignore[override]
        if align is None and self.is_low(ptr):
            align = 1
        return super().store(value, ptr, align=align)

    def gep(self, ptr, indices, inbounds=False, name="", source_etype=None):  # type: ignore[override]
        r = super().gep(ptr, indices, inbounds=inbounds, name=name, source_etype=source_etype)
        if self.is_low(ptr):
            self.mark_low(r)
        return r

    def bitcast(self, value, typ, name=""):  # type: ignore[override]
        r = super().bitcast(value, typ, name=name)
        if self.is_low(value):
            self.mark_low(r)
        return r


class FeatureAttributes(FrameSizeAttributes):
    """``FrameSizeAttributes`` plus ``"target-features"="+a,+b,..."``: a
    function compiled with more CPU features than the build (a
    `@target_features` function and the generic instances it makes; phase
    5.3, spec 8.3, decisions D-325).  Only defined Charmi functions get one;
    the start-up's functions keep the shared class."""

    def __init__(self, features: str) -> None:
        super().__init__()
        self.features = features

    def _to_list(self, ret_type: ir.Type) -> list[str]:
        attrs = super()._to_list(ret_type)
        attrs.append('"target-features"="' + self.features + '"')
        return attrs


# Where `cpu_detect` reads each x86-64 feature (phase 5.3, D-327): (feature,
# register, bit, OS state it needs: "" / "avx" / "avx512").
X86_CPUID_BITS: tuple[tuple[str, str, int, str], ...] = (
    ("sse", "edx1", 25, ""), ("sse2", "edx1", 26, ""), ("sse3", "ecx1", 0, ""), ("pclmul", "ecx1", 1, ""),
    ("ssse3", "ecx1", 9, ""), ("fma", "ecx1", 12, "avx"), ("cx16", "ecx1", 13, ""), ("sse4.1", "ecx1", 19, ""),
    ("sse4.2", "ecx1", 20, ""), ("crc32", "ecx1", 20, ""), ("movbe", "ecx1", 22, ""), ("popcnt", "ecx1", 23, ""),
    ("aes", "ecx1", 25, ""), ("xsave", "ecx1", 26, ""), ("avx", "ecx1", 28, "avx"), ("f16c", "ecx1", 29, "avx"),
    ("bmi", "ebx7", 3, ""), ("avx2", "ebx7", 5, "avx"), ("bmi2", "ebx7", 8, ""), ("avx512f", "ebx7", 16, "avx512"),
    ("avx512dq", "ebx7", 17, "avx512"), ("avx512cd", "ebx7", 28, "avx512"), ("sha", "ebx7", 29, ""),
    ("avx512bw", "ebx7", 30, "avx512"), ("avx512vl", "ebx7", 31, "avx512"), ("sahf", "ecx81", 0, ""),
    ("lzcnt", "ecx81", 5, ""),
)
# Linux AArch64 `AT_HWCAP` bits (phase 5.3, D-327).
# Where `cpu_detect` reads each AArch64 feature on macOS (phase 6h, D-388):
# the `sysctlbyname` key of each feature beyond the NEON / FP baseline
# (keys of macOS 11 where one exists, else the `FEAT_*` names of macOS 12).
MACOS_ARM_SYSCTL: tuple[tuple[str, str], ...] = (
    ("crc", "hw.optional.armv8_crc32"), ("aes", "hw.optional.arm.FEAT_AES"),
    ("sha2", "hw.optional.arm.FEAT_SHA256"), ("sha3", "hw.optional.armv8_2_sha3"),
    ("lse", "hw.optional.armv8_1_atomics"), ("dotprod", "hw.optional.arm.FEAT_DotProd"),
    ("fullfp16", "hw.optional.neon_fp16"), ("rdm", "hw.optional.arm.FEAT_RDM"),
)

AARCH64_HWCAP: tuple[tuple[str, int], ...] = (
    ("fp-armv8", 0), ("neon", 1), ("aes", 3), ("sha2", 6), ("crc", 7), ("lse", 8), ("fullfp16", 10), ("rdm", 12),
    ("sha3", 17), ("dotprod", 20),
)


# SIGPIPE on Linux (x86-64 and aarch64), ignored by an `Env` program's start-up (D-255).
SIGPIPE = 13


class StartupGen:
    """The program's C entry point (decisions D-132, D-458).  The C `main`
    maps a stack for the thread that runs the program -- ``mmap`` of a
    ``STACK_ROUND`` guard (``PROT_NONE``) below the stack's bytes, those
    made readable and writable with ``mprotect`` -- holding the main
    thread's stack (``Options.main_stack``, the bound P007 checked),
    ``STACK_RESERVE`` below it and ``THREAD_SLACK`` for the C library, gives
    it to a thread with ``pthread_attr_setstack``, runs the Charmi `main`
    (``MAIN_SYMBOL``) on it, joins it and returns its status.  The thread
    starts at ``START_SYMBOL``: the stack's lowest usable address is known
    (context slot 7), so it measures the room below its stack pointer
    exactly, on every target and C library; with less than the main
    thread's stack plus ``STACK_RESERVE`` (the C library keeps more than
    ``THREAD_SLACK`` at the top) it reports the deficit and returns at once,
    and `main` unmaps the stack and maps one that much larger (at most
    ``START_TRIES`` times).  Otherwise it sets the thread's ``@recursive``
    stack limit (D-129) -- its stack pointer minus the main thread's stack
    -- and calls the Charmi `main`; a stack that overflows runs into the
    guard (SIGSEGV).  When no thread can be made the program prints a line
    to standard error and exits with ``START_FAILED``, before any Charmi
    code ran.

    The context the two share is ``[8 x i64]``: the deficit, the status (0
    ran, 1 too small), the Charmi `main`'s result, the test index of a test
    executable, the C `main`'s argc, argv and envp, and the stack's lowest
    usable address.
    The C functions are POSIX's (``mmap``, ``mprotect``, ``munmap`` and the
    pthread calls); a program that declares one of them with another type
    gets it called through a cast of its declaration.

    A test executable (phase 5a, decisions D-215; ``tests`` >= 0, the
    number of tests) runs the runner ``charmi:test_main(index)`` instead:
    its C `main` takes exactly one argument, a decimal index below
    ``tests``, passed through the context; anything else prints a usage
    line to standard error and exits with ``TEST_USAGE`` before any Charmi
    code ran."""

    def __init__(self, m: ModuleGen, charmi_main: ir.Function, entry: cir.Function, tests: int = -1):
        self.m = m
        self.charmi_main = charmi_main
        self.entry = entry
        self.tests = tests
        self.ptr = m.ptr_type
        # Slots 4-6 (phase 5f, D-255): argc, argv and envp of the C `main`,
        # passed on to a start-up that takes them (an `Env` program's
        # generated `main`, or a test runner).
        self.ctx_ty = ir.ArrayType(I64, 8)
        n = len(charmi_main.args)
        if tests >= 0:
            n -= 1
        self.takes_os = n == 3
        self.attr_ty = ir.ArrayType(I64, ATTR_WORDS)

    def run(self) -> None:
        start = self.gen_start()
        self.gen_main(start)

    def c_fn(self, b: ir.IRBuilder, name: str, ret: ir.Type, params: list[ir.Type]) -> ir.Value:
        """The C function ``name`` with this type, declared once."""
        fnty = ir.FunctionType(ret, params)
        existing = self.m.module.globals.get(name)
        if existing is None:
            f = ir.Function(self.m.module, fnty, name=name)
            f.attributes.add("nounwind")
            return f
        if isinstance(existing, ir.Function) and existing.function_type == fnty:
            return existing
        return b.bitcast(existing, ir.PointerType(fnty))

    def builder(self, fn: ir.Function) -> ir.IRBuilder:
        """A builder at the new entry block of ``fn``; with -g, ``fn`` gets an
        artificial subprogram and every instruction its location (D-098)."""
        b = ir.IRBuilder(fn.append_basic_block("entry"))
        dbg = self.m.dbg
        if dbg is not None:
            sub = dbg.startup_subprogram(fn, self.entry, fn.linkage == "internal")
            b.debug_metadata = sub.entry_loc
        return b

    def slot(self, b: ir.IRBuilder, ctx: ir.Value, k: int) -> ir.Value:
        zero = ir.Constant(I32, 0)
        if ctx.type.is_opaque:
            return b.gep(ctx, [zero, ir.Constant(I32, k)], inbounds=True, source_etype=self.ctx_ty)
        return b.gep(ctx, [zero, ir.Constant(I32, k)], inbounds=True)

    def gen_start(self) -> ir.Function:
        m = self.m
        fn = ir.Function(m.module, ir.FunctionType(self.ptr, [self.ptr]), name=START_SYMBOL)
        fn.attributes = FrameSizeAttributes()  # reported like any frame; `charmi_frames` drops it
        fn.linkage = "internal"
        fn.attributes.add("nounwind")
        b = self.builder(fn)
        ctx = fn.args[0]
        sp = b.ptrtoint(b.call(m.stacksave(), []), I64, name="sp")
        null = ir.Constant(self.ptr, None)
        # The C `main` mapped this thread's stack: its lowest usable
        # address is in the context (D-458).
        lo = b.load(self.slot(b, ctx, 7), typ=I64, name="lo")
        need = m.opts.main_stack + STACK_RESERVE
        room = b.select(b.icmp_unsigned(">", sp, lo), b.sub(sp, lo), ir.Constant(I64, 0), name="room")
        enough = b.icmp_unsigned(">=", room, ir.Constant(I64, need))
        run = fn.append_basic_block("run")
        small = fn.append_basic_block("too_small")
        b.cbranch(enough, run, small)

        b.position_at_end(small)
        b.store(b.sub(ir.Constant(I64, need), room), self.slot(b, ctx, 0))
        b.store(ir.Constant(I64, 1), self.slot(b, ctx, 1))
        b.ret(null)

        b.position_at_end(run)
        if m.has_recursive:
            # sp >= need > main_stack: no wrap-around.
            b.store(b.sub(sp, ir.Constant(I64, m.opts.main_stack)), m.stack_limit())
        args: list[ir.Value] = []
        if self.tests >= 0:
            args.append(b.trunc(b.load(self.slot(b, ctx, 3), typ=I64), I32, name="index"))
        if self.takes_os:
            args.append(b.trunc(b.load(self.slot(b, ctx, 4), typ=I64), I32, name="argc"))
            args.append(b.load(self.slot(b, ctx, 5), typ=I64))
            args.append(b.load(self.slot(b, ctx, 6), typ=I64))
        r = b.call(self.charmi_main, args)
        b.store(b.sext(r, I64), self.slot(b, ctx, 2))
        b.store(ir.Constant(I64, 0), self.slot(b, ctx, 1))
        b.ret(null)
        return fn

    def message(self, name: str, text: str) -> ir.GlobalVariable:
        data = text.encode("utf-8")
        msg = ir.GlobalVariable(self.m.module, ir.ArrayType(ir.IntType(8), len(data)), name=name)
        msg.linkage = "private"
        msg.unnamed_addr = True
        msg.global_constant = True
        msg.align = 1
        msg.initializer = ir.Constant(msg.type.pointee, bytearray(data))
        return msg

    def write_stderr(self, b: ir.IRBuilder, msg: ir.GlobalVariable) -> None:
        """``write(2, msg, len)``, unless the program defines a `write` of
        its own (an `export fn write` is not C's: no message)."""
        existing = self.m.module.globals.get("write")
        if isinstance(existing, ir.Function) and len(existing.blocks) > 0:
            return
        write = self.c_fn(b, "write", I64, [I32, self.ptr, I64])
        n = msg.type.pointee.count
        b.call(write, [ir.Constant(I32, 2), b.bitcast(msg, self.ptr), ir.Constant(I64, n)])

    def parse_test_index(self, fn: ir.Function, b: ir.IRBuilder, ctx: ir.Value) -> None:
        """A test executable's argument (D-215): ``argc == 2`` and
        ``argv[1]`` a decimal number below ``self.tests`` (digits only, at
        least one; the value is compared after each digit, so it never
        overflows), stored in the context's index slot; otherwise a usage
        line on standard error and the status ``TEST_USAGE``."""
        argc = fn.args[0]
        argv = fn.args[1]
        i8 = ir.IntType(8)
        usage = fn.append_basic_block("usage")
        have = fn.append_basic_block("have_arg")
        b.cbranch(b.icmp_signed("==", argc, ir.Constant(I32, 2)), have, usage)

        b.position_at_end(have)
        slot1 = b.gep(argv, [ir.Constant(I64, 1)], inbounds=True, source_etype=self.ptr)
        arg = b.load(slot1, typ=self.ptr)
        pos = b.alloca(I64, name="pos")
        val = b.alloca(I64, name="value")
        b.store(ir.Constant(I64, 0), pos)
        b.store(ir.Constant(I64, 0), val)
        loop = fn.append_basic_block("digit")
        b.branch(loop)

        b.position_at_end(loop)
        p = b.load(pos)
        cp = b.gep(arg, [p], inbounds=True, source_etype=i8)
        ch = b.load(cp, typ=i8)
        end = fn.append_basic_block("arg_end")
        more = fn.append_basic_block("not_end")
        b.cbranch(b.icmp_unsigned("==", ch, ir.Constant(i8, 0)), end, more)

        b.position_at_end(more)
        d = b.sub(b.zext(ch, I64), ir.Constant(I64, 48))
        is_digit = fn.append_basic_block("is_digit")
        b.cbranch(b.icmp_unsigned("<", d, ir.Constant(I64, 10)), is_digit, usage)

        b.position_at_end(is_digit)
        v = b.add(b.mul(b.load(val), ir.Constant(I64, 10)), d)
        b.store(v, val)
        b.store(b.add(p, ir.Constant(I64, 1)), pos)
        b.cbranch(b.icmp_unsigned("<", v, ir.Constant(I64, max(self.tests, 0))), loop, usage)

        b.position_at_end(end)
        good = fn.append_basic_block("index_ok")
        b.cbranch(b.icmp_unsigned(">", b.load(pos), ir.Constant(I64, 0)), good, usage)

        b.position_at_end(usage)
        text = (f"usage: a test executable takes one argument, the index of the test to run "
                f"(0 to {self.tests - 1}); run it with `charmi0 test`\n")
        if self.tests <= 0:
            text = "usage: this test executable has no tests; run it with `charmi0 test`\n"
        self.write_stderr(b, self.message("charmi:test_usage", text))
        b.ret(ir.Constant(I32, TEST_USAGE))

        b.position_at_end(good)
        b.store(b.load(val), self.slot(b, ctx, 3))

    def protect_relro(self) -> ir.Function:
        """``charmi:protect_relro() -> i32`` of a static executable (phase
        7f, D-505): finds ``PT_GNU_RELRO`` in the program headers at
        ``__ehdr_start + e_phoff`` (the ELF header is loaded; GNU ld's
        static-PIE has no ``PT_PHDR``), the load bias ``&__ehdr_start -
        p_vaddr`` of the ``PT_LOAD`` at file offset 0 (0 for an ``ET_EXEC``)
        and ``mprotect``s the whole pages of the segment ``PROT_READ``, as
        glibc's ``_dl_protect_relro`` does; 0 without a segment or a whole
        page, else what ``mprotect`` returned."""
        m = self.m
        fn = ir.Function(m.module, ir.FunctionType(I32, []), name="charmi:protect_relro")
        fn.linkage = "internal"
        fn.attributes.add("nounwind")
        b = self.builder(fn)
        ehdr_gv = m.module.globals.get("__ehdr_start")
        if ehdr_gv is None:
            ehdr_gv = ir.GlobalVariable(m.module, ir.ArrayType(ir.IntType(8), 0), name="__ehdr_start")
            ehdr_gv.storage_class = "hidden"  # printed after `external`: reached PC-relatively
        getauxval = self.c_fn(b, "getauxval", I64, [I64])
        mprotect = self.c_fn(b, "mprotect", I32, [self.ptr, I64, I32])
        i16 = ir.IntType(16)

        def word(addr: ir.Value, off: int, ty: ir.Type) -> ir.Value:
            p = b.inttoptr(b.add(addr, ir.Constant(I64, off)), ir.PointerType(ty))
            return b.load(p, typ=ty)

        ehdr = b.ptrtoint(ehdr_gv, I64, name="ehdr")
        phdrs = b.add(ehdr, word(ehdr, 32, I64), name="phdrs")
        phnum = b.zext(word(ehdr, 56, i16), I64, name="phnum")
        i = b.alloca(I64, name="i")
        load_v = b.alloca(I64, name="load_vaddr")
        rv = b.alloca(I64, name="relro_vaddr")
        rs = b.alloca(I64, name="relro_size")
        for slot, v in ((i, 0), (load_v, -1), (rv, 0), (rs, 0)):
            b.store(ir.Constant(I64, v), slot)
        loop = fn.append_basic_block("phdr")
        body = fn.append_basic_block("phdr_body")
        after = fn.append_basic_block("phdr_done")
        b.branch(loop)
        b.position_at_end(loop)
        k = b.load(i)
        b.cbranch(b.icmp_unsigned("<", k, phnum), body, after)
        b.position_at_end(body)
        ph = b.add(phdrs, b.mul(k, ir.Constant(I64, 56)))
        p_type = word(ph, 0, I32)
        p_offset = word(ph, 8, I64)
        p_vaddr = word(ph, 16, I64)
        p_memsz = word(ph, 40, I64)
        first = b.and_(b.icmp_unsigned("==", p_type, ir.Constant(I32, PT_LOAD)),
                       b.icmp_unsigned("==", p_offset, ir.Constant(I64, 0)))
        first = b.and_(first, b.icmp_signed("==", b.load(load_v), ir.Constant(I64, -1)))
        b.store(b.select(first, p_vaddr, b.load(load_v)), load_v)
        relro = b.icmp_unsigned("==", p_type, ir.Constant(I32, PT_GNU_RELRO))
        b.store(b.select(relro, p_vaddr, b.load(rv)), rv)
        b.store(b.select(relro, p_memsz, b.load(rs)), rs)
        b.store(b.add(k, ir.Constant(I64, 1)), i)
        b.branch(loop)

        b.position_at_end(after)
        lv = b.load(load_v)
        size = b.load(rs)
        none = fn.append_basic_block("none")
        found = fn.append_basic_block("found")
        missing = b.or_(b.icmp_signed("==", lv, ir.Constant(I64, -1)), b.icmp_unsigned("==", size, ir.Constant(I64, 0)))
        b.cbranch(missing, none, found)
        b.position_at_end(none)
        b.ret(ir.Constant(I32, 0))
        b.position_at_end(found)
        start = b.add(b.sub(ehdr, lv), b.load(rv), name="relro_start")
        end = b.add(start, size, name="relro_end")
        page = b.call(getauxval, [ir.Constant(I64, AT_PAGESZ)], name="page")
        page = b.select(b.icmp_unsigned("==", page, ir.Constant(I64, 0)), ir.Constant(I64, 4096), page)
        mask = b.sub(ir.Constant(I64, 0), page)
        lo = b.and_(start, mask)
        hi = b.and_(end, mask)
        whole = fn.append_basic_block("whole_pages")
        b.cbranch(b.icmp_unsigned(">", hi, lo), whole, none)
        b.position_at_end(whole)
        b.ret(b.call(mprotect, [b.inttoptr(lo, self.ptr), b.sub(hi, lo), ir.Constant(I32, PROT_READ)]))
        return fn

    def gen_main(self, start: ir.Function) -> None:
        m = self.m
        # `main(argc, argv, envp)` (phase 5f, D-255): argv / envp reach a
        # start-up that builds an `Env`.
        fn = ir.Function(m.module, ir.FunctionType(I32, [I32, self.ptr, self.ptr]), name="main")
        fn.attributes = FrameSizeAttributes()
        fn.attributes.add("nounwind")
        b = self.builder(fn)
        if is_static(m.opts):
            # No loader makes the RELRO segment read-only in a static
            # executable: the start-up does, first (D-505).
            rc = b.call(self.protect_relro(), [])
            relro_ok = fn.append_basic_block("relro_ok")
            relro_bad = fn.append_basic_block("relro_failed")
            b.cbranch(b.icmp_signed("==", rc, ir.Constant(I32, 0)), relro_ok, relro_bad)
            b.position_at_end(relro_bad)
            self.write_stderr(b, self.message("charmi:relro_failed",
                                              "charmi: cannot start: cannot make the RELRO segment read-only\n"))
            b.ret(ir.Constant(I32, START_FAILED))
            b.position_at_end(relro_ok)
        if m.module.globals.get(".charmi.cpu_features") is not None:
            # `std.arch.cpu_has`: the CPU's features, read before any
            # thread exists (phase 5.3, D-327).
            b.call(m.cpu_detect(), [])
        attr = b.bitcast(b.alloca(self.attr_ty, name="attr"), self.ptr)
        tid = b.alloca(I64, name="thread")
        ctx = b.alloca(self.ctx_ty, name="ctx")
        size = b.alloca(I64, name="size")
        tries = b.alloca(I32, name="tries")
        b.store(ir.Constant(I64, 0), self.slot(b, ctx, 3))
        b.store(b.sext(fn.args[0], I64), self.slot(b, ctx, 4))
        b.store(b.ptrtoint(fn.args[1], I64), self.slot(b, ctx, 5))
        b.store(b.ptrtoint(fn.args[2], I64), self.slot(b, ctx, 6))
        if self.takes_os or self.tests >= 0:
            # A write to a closed pipe is `IoError.BrokenPipe`, never a
            # signal death (D-255): SIGPIPE is ignored before any thread
            # exists (a D-016 program keeps the default).
            sig = self.c_fn(b, "signal", self.ptr, [I32, self.ptr])
            b.call(sig, [ir.Constant(I32, SIGPIPE), ir.Constant(I64, 1).inttoptr(self.ptr)])
        if self.tests >= 0:
            self.parse_test_index(fn, b, ctx)
        b.store(ir.Constant(I64, thread_stack_size(m.opts.main_stack)), size)
        b.store(ir.Constant(I32, 0), tries)
        # (declared before the branch: a cast of a program's own declaration
        # is an instruction of this block)
        anon = MAP_ANON_DARWIN if is_darwin(target_triple(m.opts)) else MAP_ANONYMOUS_LINUX
        mmap = self.c_fn(b, "mmap", self.ptr, [self.ptr, I64, I32, I32, I32, I64])
        munmap = self.c_fn(b, "munmap", I32, [self.ptr, I64])
        mprotect = self.c_fn(b, "mprotect", I32, [self.ptr, I64, I32])
        destroy = self.c_fn(b, "pthread_attr_destroy", I32, [self.ptr])
        attr_init = self.c_fn(b, "pthread_attr_init", I32, [self.ptr])
        setstack = self.c_fn(b, "pthread_attr_setstack", I32, [self.ptr, self.ptr, I64])
        create_fn = self.c_fn(b, "pthread_create", I32, [self.ptr, self.ptr, self.ptr, self.ptr])
        join_fn = self.c_fn(b, "pthread_join", I32, [I64, self.ptr])
        loop = fn.append_basic_block("try")
        b.branch(loop)

        fail = fn.append_basic_block("fail")
        unmap_fail = fn.append_basic_block("unmap_fail")

        b.position_at_end(loop)
        b.store(ir.Constant(I64, 0), self.slot(b, ctx, 0))
        b.store(ir.Constant(I64, 2), self.slot(b, ctx, 1))
        total = b.load(size, name="total")
        mapped_len = b.add(total, ir.Constant(I64, STACK_ROUND), name="mapped_len")
        base = b.call(mmap, [ir.Constant(self.ptr, None), mapped_len, ir.Constant(I32, PROT_NONE),
                             ir.Constant(I32, MAP_PRIVATE | anon), ir.Constant(I32, -1), ir.Constant(I64, 0)])
        base_bits = b.ptrtoint(base, I64, name="base")
        mapped = fn.append_basic_block("mapped")
        b.cbranch(b.icmp_signed("==", base_bits, ir.Constant(I64, -1)), fail, mapped)

        b.position_at_end(mapped)
        lo_bits = b.add(base_bits, ir.Constant(I64, STACK_ROUND), name="lo")
        lo = b.inttoptr(lo_bits, self.ptr)
        rc = b.call(mprotect, [lo, total, ir.Constant(I32, PROT_READ_WRITE)])
        protected = fn.append_basic_block("protected")
        b.cbranch(b.icmp_signed("==", rc, ir.Constant(I32, 0)), protected, unmap_fail)

        b.position_at_end(protected)
        b.store(lo_bits, self.slot(b, ctx, 7))
        b.call(attr_init, [attr])
        rc = b.call(setstack, [attr, lo, total])
        create = fn.append_basic_block("create")
        bad_attr = fn.append_basic_block("bad_attr")
        b.cbranch(b.icmp_signed("==", rc, ir.Constant(I32, 0)), create, bad_attr)

        b.position_at_end(bad_attr)
        b.call(destroy, [attr])
        b.branch(unmap_fail)

        b.position_at_end(create)
        rc = b.call(create_fn, [b.bitcast(tid, self.ptr), attr, start, b.bitcast(ctx, self.ptr)])
        b.call(destroy, [attr])
        join = fn.append_basic_block("join")
        b.cbranch(b.icmp_signed("==", rc, ir.Constant(I32, 0)), join, unmap_fail)

        b.position_at_end(join)
        rc = b.call(join_fn, [b.load(tid), ir.Constant(self.ptr, None)])
        joined = fn.append_basic_block("joined")
        b.cbranch(b.icmp_signed("==", rc, ir.Constant(I32, 0)), joined, fail)

        b.position_at_end(joined)
        status = b.load(self.slot(b, ctx, 1))
        done = fn.append_basic_block("done")
        retry = fn.append_basic_block("retry")
        not_done = fn.append_basic_block("not_done")
        b.cbranch(b.icmp_unsigned("==", status, ir.Constant(I64, 0)), done, not_done)
        b.position_at_end(not_done)
        b.cbranch(b.icmp_unsigned("==", status, ir.Constant(I64, 1)), retry, unmap_fail)

        b.position_at_end(done)
        b.ret(b.trunc(b.load(self.slot(b, ctx, 2)), I32))

        b.position_at_end(retry)
        # The thread has ended: its stack is unmapped before a larger one.
        b.call(munmap, [base, mapped_len])
        t = b.add(b.load(tries), ir.Constant(I32, 1))
        b.store(t, tries)
        grow = fn.append_basic_block("grow")
        b.cbranch(b.icmp_signed("<", t, ir.Constant(I32, START_TRIES)), grow, fail)
        b.position_at_end(grow)
        deficit = b.load(self.slot(b, ctx, 0))
        extra = b.and_(b.add(deficit, ir.Constant(I64, STACK_ROUND - 1 + THREAD_SLACK)),
                       ir.Constant(I64, -STACK_ROUND))
        b.store(b.add(b.load(size), extra), size)
        b.branch(loop)

        b.position_at_end(unmap_fail)
        b.call(munmap, [base, mapped_len])
        b.branch(fail)

        b.position_at_end(fail)
        text = (f"charmi: cannot start the main thread: no thread with a stack of "
                f"{thread_stack_size(m.opts.main_stack)} bytes\n")
        self.write_stderr(b, self.message("charmi:start_failed", text))
        b.ret(ir.Constant(I32, START_FAILED))


def ext_attr(ty: T.Type) -> str:
    if isinstance(ty, T.RangeType):
        ty = ty.base
    if isinstance(ty, T.BoolType):
        return "zeroext"
    if isinstance(ty, T.IntType) and ty.bits < 32:
        if ty.signed:
            return "signext"
        return "zeroext"
    return ""


def local_name(loc: cir.Local) -> str:
    if loc.name and loc.kind != "temp":
        return f"{loc.name}.{loc.id}"
    return f"_{loc.id}"


# ---------------------------------------------------------------------------
# Function bodies


class FunctionGen:
    def __init__(self, mgen: ModuleGen, fn: cir.Function, llfn: ir.Function):
        self.m = mgen
        self.fn = fn
        self.llfn = llfn
        self.is_main = fn.symbol == "main"
        self.allocas: list[ir.Value] = []
        self.blocks: dict[int, ir.Block] = {}
        self.builder: ir.IRBuilder = AlignBuilder()
        self.sret = by_pointer(fn.ret)
        self.entry: ir.Block | None = None
        # The function's DISubprogram with -g (decisions D-098), else None.
        self.sub: Subprogram | None = None

    def set_location(self, span: Span | None) -> None:
        """With -g: the source location of the instructions generated next
        (``span`` None keeps the current one)."""
        if self.sub is None or span is None or self.m.dbg is None:
            return
        self.builder.debug_metadata = self.m.dbg.location(self.sub, span)

    def run(self) -> None:
        fn = self.fn
        entry = self.llfn.append_basic_block("entry")
        self.entry = entry
        reachable = fn.reachable_blocks
        for b in reachable:
            self.blocks[b.id] = self.llfn.append_basic_block(f"bb{b.id}")
        builder = self.builder
        builder.position_at_end(entry)
        dbg = self.m.dbg
        if dbg is not None:
            self.sub = dbg.subprogram(fn, self.llfn, self.llfn.linkage == "internal")
            builder.debug_metadata = self.sub.entry_loc
        for loc in fn.locals:
            self.allocas.append(builder.alloca(self.m.mem_type(loc.ty), name=local_name(loc)))
        if dbg is not None and self.sub is not None:
            dbg.declare_locals(builder, fn, self.sub, self.allocas)
        k = 0
        if self.sret:
            k = 1
        for lid in fn.params:
            loc = fn.locals[lid]
            if is_novalue(loc.ty):
                continue
            if by_pointer(loc.ty):
                # The caller passed a pointer to its operand: copy it (D-065).
                self.copy_memory(self.allocas[lid], self.llfn.args[k], loc.ty, False)
            else:
                builder.store(self.llfn.args[k], self.allocas[lid])
            k += 1
        builder.branch(self.blocks[fn.entry.id])
        for b in reachable:
            builder.position_at_end(self.blocks[b.id])
            for inst in b.insts:
                self.set_location(inst.span)
                self.inst(inst)
            if b.term is not None:
                self.set_location(b.term.span)
            self.term(b)

    # --- `@recursive` (decisions D-129) -----------------------------------

    def stack_pointer(self) -> ir.Value:
        sp = self.builder.call(self.m.stacksave(), [])
        return self.builder.ptrtoint(sp, I64)

    def enter_recursion(self, rv: cir.EnterRecursion) -> ir.Value:
        """Count this activation; true iff the count before it was below
        ``max_depth`` and the stack pointer is at or above the limit."""
        b = self.builder
        depth = self.m.depth_global(self.fn)
        d = b.load(depth, typ=I64)
        b.store(b.add(d, ir.Constant(I64, 1)), depth)
        deep_ok = b.icmp_unsigned("<", d, ir.Constant(I64, rv.max_depth))
        limit = b.load(self.m.stack_limit(), typ=I64)
        sp_ok = b.icmp_unsigned(">=", self.stack_pointer(), limit)
        return b.and_(deep_ok, sp_ok)

    def leave_recursion(self) -> None:
        """Every exit of an `@recursive` function restores its count."""
        b = self.builder
        depth = self.m.depth_global(self.fn)
        d = b.load(depth, typ=I64)
        b.store(b.sub(d, ir.Constant(I64, 1)), depth)

    # --- places and operands ---------------------------------------------

    def place_address(self, place: cir.Place) -> ir.Value:
        """Pointer to ``place``, following projections."""
        ptr = self.allocas[place.local]
        ty = self.fn.locals[place.local].ty
        for p in place.proj:
            if isinstance(p, cir.ProjDeref):
                if not isinstance(ty, (T.RefType, T.RawPtrType)):
                    raise CodegenInternalError(f"deref of non-pointer type {ty}")
                ptr = self.builder.load(ptr, typ=self.m.ptr_type)
                ty = ty.pointee
            elif isinstance(p, cir.ProjField) and isinstance(ty, T.StructType) and ty.is_union:
                # Every member of a union is at its address (phase 6a, D-332).
                ty = cir.projected_type(ty, p)
                ptr = self.typed_ptr(ptr, self.m.mem_type(ty))
            elif isinstance(p, cir.ProjField):
                llty = self.m.mem_type(ty)
                idx = self.m.field_index(ty, p.index)
                indices = [ir.Constant(I32, 0), ir.Constant(I32, idx)]
                ptr = self.elem_gep(ptr, llty, indices)
                if isinstance(ty, T.StructType) and ty.packed:
                    b = self.builder
                    if isinstance(b, AlignBuilder):
                        b.mark_low(ptr)  # a packed field: `align 1` accesses (D-331)
                ty = cir.projected_type(ty, p)
            elif isinstance(p, cir.ProjIndex):
                if not isinstance(ty, T.ArrayType):
                    raise CodegenInternalError(f"index projection on {ty}")
                llty = self.m.mem_type(ty)
                indices = [ir.Constant(ir.IntType(64), 0), ir.Constant(ir.IntType(64), p.index)]
                # A constant element sema proved below the length (D-123).
                ptr = self.elem_gep(ptr, llty, indices, p.index < ty.length)
                ty = ty.elem
            elif isinstance(p, cir.ProjVariant):
                ptr = self.payload_address(ptr, ty)
                ty = cir.projected_type(ty, p)
            else:
                raise CodegenInternalError(f"unknown projection {p!r}")
        return ptr

    def payload_address(self, ptr: ir.Value, ty: T.Type) -> ir.Value:
        """Address of the payload area of the enum at ``ptr`` (a niche enum's
        payload is the pointer itself; a zero-sized area is at ``ptr``)."""
        if T.is_niche(ty):
            return ptr
        if not isinstance(ty, T.EnumType):
            raise CodegenInternalError(f"variant projection on {ty}")
        lay = T.enum_layout(ty)
        if lay is None or lay.units == 0:
            return ptr
        indices = [ir.Constant(I32, 0), ir.Constant(I32, 1)]
        return self.elem_gep(ptr, self.m.mem_type(ty), indices)

    def tag_address(self, ptr: ir.Value, ty: T.EnumType) -> ir.Value:
        indices = [ir.Constant(I32, 0), ir.Constant(I32, 0)]
        return self.elem_gep(ptr, self.m.mem_type(ty), indices)

    def discriminant(self, rv: cir.Discriminant) -> ir.Value:
        ty = self.fn.place_type(rv.place)
        tag = T.tag_type_of(ty)
        tag_ll = ir.IntType(tag.bits)
        addr = self.place_address(rv.place)
        if T.is_niche(ty):
            # null is `None` (variant 1), anything else `Some` (variant 0).
            p = self.builder.load(addr, typ=self.m.ptr_type)
            is_null = self.builder.icmp_unsigned("==", p, ir.Constant(self.m.ptr_type, None))
            return self.builder.zext(is_null, tag_ll)
        if not isinstance(ty, T.EnumType):
            raise CodegenInternalError(f"discriminant of {ty}")
        return self.builder.load(self.typed_ptr(self.tag_address(addr, ty), tag_ll), typ=tag_ll)

    def make_enum(self, rv: cir.MakeEnum, dest: cir.Place) -> None:
        """Store variant ``rv.variant`` with its payload into ``dest``: the
        tag, then the payload into the payload area (for a niche enum the
        payload pointer, or null)."""
        ty = rv.ty
        if T.is_niche(ty):
            addr = self.place_address(dest)
            if rv.payload is None:
                self.builder.store(ir.Constant(self.m.ptr_type, None), self.typed_ptr(addr, self.m.ptr_type))
            else:
                self.store_operand(addr, rv.payload)
            return
        if not isinstance(ty, T.EnumType):
            raise CodegenInternalError(f"make_enum of {ty}")
        direct = True
        for p in dest.proj:
            if isinstance(p, cir.ProjDeref):
                direct = False
        if rv.payload is not None and not isinstance(rv.payload, cir.Const):
            if rv.payload.place.local == dest.local:
                direct = False
            for p in rv.payload.place.proj:
                if isinstance(p, cir.ProjDeref):
                    direct = False
        if direct:
            base = self.place_address(dest)
        else:
            base = self.entry_alloca(ty, "enum")
        tag = T.tag_type_of(ty)
        tag_ll = ir.IntType(tag.bits)
        self.builder.store(ir.Constant(tag_ll, rv.variant), self.typed_ptr(self.tag_address(base, ty), tag_ll))
        if rv.payload is not None and T.size_of(self.fn.operand_type(rv.payload)) > 0:
            self.store_operand(self.payload_address(base, ty), rv.payload)
        if not direct:
            self.copy_memory(self.place_address(dest), base, ty, False)

    def index_ref(self, rv: cir.IndexRef, proven: bool = False) -> ir.Value:
        """``&(*ptr)[index]``: never a bounds check (lowering tested the
        index, or the range analysis proved it, D-119); ``inbounds`` when
        the analysis proved it (D-123)."""
        pty = self.fn.operand_type(rv.ptr)
        idx = self.operand(rv.index)
        if isinstance(pty, T.RefType) and isinstance(pty.pointee, T.ArrayType):
            base = self.operand(rv.ptr)
            zero = ir.Constant(ir.IntType(64), 0)
            return self.elem_gep(base, self.m.mem_type(pty.pointee), [zero, idx], proven)
        if isinstance(pty, T.SliceType):
            sv = self.operand(rv.ptr)
            data = self.builder.extract_value(sv, 0)
            return self.elem_gep(data, self.m.mem_type(pty.elem), [idx], proven)
        raise CodegenInternalError(f"index_ref on {pty}")

    def take_elem(self, rv: cir.TakeElem, dest: cir.Place, proven: bool = False) -> None:
        """Element ``index`` of the array at ``rv.place`` into ``dest`` (no
        bounds check: the ``for`` loop tested it, decisions D-080); a large
        element is copied in memory (D-065)."""
        aty = self.fn.place_type(rv.place)
        if not isinstance(aty, T.ArrayType):
            raise CodegenInternalError(f"take_elem on {aty}")
        idx = self.operand(rv.index)
        zero = ir.Constant(ir.IntType(64), 0)
        src = self.elem_gep(self.place_address(rv.place), self.m.mem_type(aty), [zero, idx], proven)
        ety = aty.elem
        if is_indirect(ety):
            self.copy_memory(self.place_address(dest), src, ety, True)
            return
        llty = self.m.mem_type(ety)
        value = self.builder.load(self.typed_ptr(src, llty), typ=llty)
        self.builder.store(value, self.typed_ptr(self.place_address(dest), llty))

    def overflow_op(self, rv: cir.OverflowOp) -> ir.Value:
        ty = rv.ty
        if not isinstance(ty, T.IntType) or rv.op not in ("add", "sub", "mul"):
            raise CodegenInternalError(f"overflow op {rv.op} on {ty}")
        fn = self.m.overflow_intrinsic(rv.op, ty)
        return self.builder.call(fn, [self.operand(rv.lhs), self.operand(rv.rhs)])

    def typed_ptr(self, ptr: ir.Value, llty: ir.Type) -> ir.Value:
        """``ptr`` usable as a pointer to ``llty``.  llvmlite types allocas and
        globals as typed pointers (printed `T*`, which LLVM reads as `ptr`)
        and checks loads/stores/GEPs against the pointee; pointers loaded
        from memory are opaque and need no cast."""
        if ptr.type.is_opaque:
            return ptr
        if ptr.type.pointee == llty:
            return ptr
        if isinstance(llty, ir.PointerType):
            # llvmlite cannot spell a typed pointer to the opaque `ptr`
            # (`PointerType(ptr)` is `ptr` itself, and a bitcast to it is
            # dropped as a no-op), so a slot holding a pointer -- e.g. the
            # payload area of `E!&T` -- is addressed as `i8**`: LLVM reads
            # it as `ptr`, and llvmlite's store check accepts a `ptr` value.
            return self.builder.bitcast(ptr, self.m.ptr_slot_type)
        return self.builder.bitcast(ptr, ir.PointerType(llty))

    def elem_gep(self, ptr: ir.Value, llty: ir.Type, indices: list, inbounds: bool = False) -> ir.Value:
        """``getelementptr llty, ptr, indices``; ``inbounds`` only for an
        address proven inside its object (spec 8.3; decisions D-123): a
        constant element of an array, an index or slice start the range
        analysis proved."""
        if ptr.type.is_opaque:
            return self.builder.gep(ptr, indices, inbounds=inbounds, source_etype=llty)
        return self.builder.gep(self.typed_ptr(ptr, llty), indices, inbounds=inbounds)

    def load_place(self, place: cir.Place) -> ir.Value:
        ty = self.fn.place_type(place)
        if isinstance(ty, T.VectorType):
            # Its slot or field is aligned to the vector (spec 3.6).
            return self.builder.load(self.place_address(place), typ=self.m.mem_type(ty), align=T.align_of(ty))
        v = self.builder.load(self.place_address(place), typ=self.m.mem_type(ty))
        if isinstance(ty, T.RangeType) and not ty.is_full():
            # A `Range` value lies in its bounds: every one was made by a
            # proven coercion (D-120, D-123).
            v.set_metadata("range", self.m.range_metadata(ty))
        return v

    def operand(self, op: cir.Operand) -> ir.Value:
        if not isinstance(op, cir.Const) and is_indirect(self.fn.place_type(op.place)):
            raise CodegenInternalError(f"first-class value of the large aggregate type "
                                       f"{self.fn.place_type(op.place)} (D-065)")
        if isinstance(op, cir.Copy):
            return self.load_place(op.place)
        if isinstance(op, cir.Move):
            return self.load_place(op.place)
        if isinstance(op, cir.Const):
            return self.const(op)
        raise CodegenInternalError(f"unknown operand {op!r}")

    def opaque(self, ptr: ir.Value) -> ir.Value:
        if ptr.type.is_opaque:
            return ptr
        return self.builder.bitcast(ptr, self.m.ptr_type)

    def copy_memory(self, dest: ir.Value, src: ir.Value, ty: T.Type, may_overlap: bool) -> None:
        """Copy a value of ``ty`` from ``src`` to ``dest`` (D-065): memmove
        when the two may be the same memory (``x = x``), else memcpy."""
        size = T.size_of(ty)
        if size <= 0:
            return
        fn = self.m.mem_intrinsic("memmove" if may_overlap else "memcpy")
        self.builder.call(fn, [self.opaque(dest), self.opaque(src), ir.Constant(ir.IntType(64), size),
                               ir.Constant(ir.IntType(1), 0)])

    def arg_address(self, op: cir.Operand) -> ir.Value:
        """Address of an argument passed by pointer (``by_pointer``): a large
        aggregate's place, or a scratch copy of a first-class value holding a
        wide vector (D-329); the callee copies it into its own slot."""
        ty = self.fn.operand_type(op)
        if is_indirect(ty):
            return self.operand_address(op)
        slot = self.entry_alloca(ty, "arg")
        self.builder.store(self.operand(op), self.typed_ptr(slot, self.m.mem_type(ty)))
        return slot

    def operand_address(self, op: cir.Operand) -> ir.Value:
        """Address of a place operand of a large aggregate type (D-065)."""
        if isinstance(op, cir.Const):
            raise CodegenInternalError(f"constant of the large aggregate type {op.ty}")
        return self.place_address(op.place)

    def store_operand(self, addr: ir.Value, op: cir.Operand) -> None:
        """Store the value of ``op`` at ``addr``."""
        ty = self.fn.operand_type(op)
        if is_indirect(ty):
            self.copy_memory(addr, self.operand_address(op), ty, True)
            return
        self.builder.store(self.operand(op), self.typed_ptr(addr, self.m.mem_type(ty)))

    def entry_alloca(self, ty: T.Type, name: str) -> ir.Value:
        """A scratch slot in the entry block."""
        if self.entry is None:
            raise CodegenInternalError("no entry block")
        eb = ir.IRBuilder(self.entry)
        eb.position_at_start(self.entry)
        if self.sub is not None:
            eb.debug_metadata = self.sub.entry_loc
        return eb.alloca(self.m.mem_type(ty), name=name)

    def aggregate_in_place(self, dest: cir.Place, rv: "cir.MakeAggregate | cir.MakeStruct", ty: T.Type) -> None:
        """A large tuple, array or struct literal stored element by element
        (D-065).  Built in a scratch slot first when an element could read
        the destination's memory (lowering never does that: elements are
        temporaries)."""
        direct = True
        for p in dest.proj:
            if isinstance(p, cir.ProjDeref):
                direct = False
        for f in rv.fields:
            if not isinstance(f, cir.Const):
                if f.place.local == dest.local:
                    direct = False
                for p in f.place.proj:
                    if isinstance(p, cir.ProjDeref):
                        direct = False
        if direct:
            base = self.place_address(dest)
        else:
            base = self.entry_alloca(ty, "agg")
        if isinstance(rv, cir.MakeStruct) and rv.union_member >= 0:
            self.union_into(base, rv)  # a large union (phase 6a, D-332)
            if not direct:
                self.copy_memory(self.place_address(dest), base, ty, False)
            return
        llty = self.m.mem_type(ty)
        i = 0
        while i < len(rv.fields):
            if isinstance(ty, T.ArrayType):
                idx = [ir.Constant(ir.IntType(64), 0), ir.Constant(ir.IntType(64), i)]
            else:
                idx = [ir.Constant(I32, 0), ir.Constant(I32, self.m.field_index(ty, i))]
            self.store_operand(self.elem_gep(base, llty, idx), rv.fields[i])
            i += 1
        if not direct:
            self.copy_memory(self.place_address(dest), base, ty, False)

    def const(self, c: cir.Const) -> ir.Value:
        ty = c.ty
        v = c.value
        if isinstance(v, bytes):
            return self.m.string_global(v)
        if isinstance(v, CT.MemObject):
            return self.m.const_value(c)
        if isinstance(ty, T.VectorType) and isinstance(v, tuple):
            return self.m.vector_constant(ty, v)  # phase 5.3
        if isinstance(ty, T.BoolType):
            if v:
                return ir.Constant(ir.IntType(1), 1)
            return ir.Constant(ir.IntType(1), 0)
        if isinstance(ty, T.RangeType):
            ty = ty.base
        if isinstance(ty, T.IntType):
            if not isinstance(v, int):
                raise CodegenInternalError(f"integer constant with value {v!r}")
            return ir.Constant(ir.IntType(ty.bits), normalize_int(v, ty.bits))
        if isinstance(ty, T.FloatType):
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise CodegenInternalError(f"float constant with value {v!r}")
            fv = float(v)
            if fv != fv:
                # A NaN keeps its bits: written as the double LLVM converts
                # (a signalling f32 NaN is held with its payload at the top of
                # the double's mantissa, comptime.f32_from_bits; llvmlite's
                # own formatting would quiet it).
                return ir.FormattedConstant(self.m.mem_type(ty), "0x%016X" % CT.f64_bits(fv))
            return ir.Constant(self.m.mem_type(ty), fv)
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return ir.Constant(self.m.empty_type, None)
        if isinstance(ty, T.RawPtrType) and (v is None or v == 0):
            return ir.Constant(self.m.ptr_type, None)
        if isinstance(ty, T.FnType) and isinstance(v, cir.Function):
            # A function's address (D-090), as an opaque `ptr` constant: a
            # function value is stored like any pointer (into a payload
            # slot addressed as `i8**`, a struct field, ...), and llvmlite
            # types the function itself as a typed function pointer.
            if ty.c_abi:
                llfn = self.m.c_entry(v)  # a C callback's C entry (phase 6a, D-333)
            else:
                llfn = self.m.callee(v)
            return ir.values.FormattedConstant(self.m.ptr_type, llfn.get_reference())
        if isinstance(ty, T.FnType) and isinstance(v, cir.ExternFn):
            llfn = self.m.declare_extern(v)  # a C function's address (D-333)
            return ir.values.FormattedConstant(self.m.ptr_type, llfn.get_reference())
        raise CodegenInternalError(f"unsupported constant {v!r}: {ty}")

    # --- rvalues ----------------------------------------------------------

    def rvalue(self, rv: cir.Rvalue, proven: bool = False) -> ir.Value:
        """``proven``: the range analysis proved the operation (``Assign.
        proven``, decisions D-117)."""
        if isinstance(rv, cir.Use):
            return self.operand(rv.operand)
        if isinstance(rv, cir.Ref):
            view = self.view_of_deref(rv.place)
            if view is not None:
                # `&*w` / `&mut *w` of a view: the reborrowed view itself
                # (the same reference and table; phase 4h, D-202).
                return self.load_place(view)
            return self.place_address(rv.place)
        if isinstance(rv, cir.MakeView):
            return self.make_view(rv)
        if isinstance(rv, cir.ViewConst):
            return self.view_const(rv)
        if isinstance(rv, cir.Upcast):
            return self.upcast(rv)
        if isinstance(rv, cir.BinOp):
            return self.binop(rv, proven)
        if isinstance(rv, cir.UnOp):
            return self.unop(rv, proven)
        if isinstance(rv, cir.Cast):
            return self.cast(rv)
        if isinstance(rv, cir.MakeStruct):
            return self.make_struct(rv)
        if isinstance(rv, cir.MakeAggregate):
            return self.make_aggregate(rv)
        if isinstance(rv, cir.MakeSlice):
            return self.make_slice(rv, proven)
        if isinstance(rv, cir.RawAddr):
            return self.place_address(rv.place)
        if isinstance(rv, cir.Discriminant):
            return self.discriminant(rv)
        if isinstance(rv, cir.IndexRef):
            return self.index_ref(rv, proven)
        if isinstance(rv, cir.OverflowOp):
            return self.overflow_op(rv)
        if isinstance(rv, cir.EnterRecursion):
            return self.enter_recursion(rv)
        raise CodegenInternalError(f"unknown rvalue {rv!r}")

    # --- run-time std intrinsics (phase 5b) ---------------------------------

    def fiber_switch(self, rv: cir.Intrinsic) -> None:
        """``fiber.switch(from, to)`` (phase 6i, D-391): the thread-local
        state of this stack -- the `@recursive` limit and every activation
        count -- is read into values before ``charmi:fiber_switch`` and
        written back after it returns (when another switch resumes this
        stack): each stack keeps its own in this frame, which P007 counts.
        Without `@recursive` functions there is nothing to keep."""
        b = self.builder
        m = self.m
        frm = self.operand(rv.args[0])
        to = self.operand(rv.args[1])
        globals_: list[ir.GlobalVariable] = []
        if m.has_recursive:
            globals_.append(m.stack_limit())
            for rf in m.recursive_functions():
                globals_.append(m.depth_global(rf))
        saved: list[ir.Value] = []
        for gv in globals_:
            saved.append(b.load(gv, typ=I64))
        fnty = ir.FunctionType(ir.VoidType(), [m.ptr_type, m.ptr_type, m.ptr_type])
        b.call(b.bitcast(m.fiber_switch(), ir.PointerType(fnty)), [frm, to, m.fiber_entry()])
        k = 0
        while k < len(globals_):
            b.store(saved[k], globals_[k])
            k += 1

    def intrinsic(self, rv: cir.Intrinsic, dest: cir.Place) -> None:
        """A std ``@intrinsic`` (``cir.Intrinsic``): "mem.leak" and
        "mem.uninit" emit no code (the destination keeps whatever its slot
        holds: an undefined value made in ``unsafe`` code); "mem.copy" is
        ``llvm.memcpy`` of ``n * T.size`` bytes (never ``memmove``: a
        ``[]mut T`` and a ``[]T`` cannot overlap in safe code); "mem.set" is
        ``llvm.memset``; "crypto.secure_zero" a volatile ``llvm.memset`` of
        its slice to 0; "heap.process_state" stores the address of the
        module's zero-initialized private state global ("heap.c_state" of
        the C allocator's, phase 7g)."""
        name = rv.name
        if name == "mem.leak" or name == "mem.uninit":
            return
        if name == "mem.copy":
            if rv.type_arg is None or len(rv.args) != 3:
                raise CodegenInternalError("mem.copy without its element type")
            dst = self.operand(rv.args[0])
            src = self.operand(rv.args[1])
            n = self.operand(rv.args[2])
            size = T.size_of(rv.type_arg)
            nbytes = self.builder.mul(n, ir.Constant(I64, size))
            self.builder.call(self.m.mem_intrinsic("memcpy"), [dst, src, nbytes, ir.Constant(ir.IntType(1), 0)])
            return
        if name == "mem.set":
            dst = self.operand(rv.args[0])
            v = self.operand(rv.args[1])
            n = self.operand(rv.args[2])
            self.builder.call(self.m.memset_intrinsic(), [dst, v, n, ir.Constant(ir.IntType(1), 0)])
            return
        if name == "heap.process_state":
            self.builder.store(self.m.process_state_global(), self.place_address(dest))
            return
        if name == "heap.c_state":
            self.builder.store(self.m.c_state_global(), self.place_address(dest))
            return
        if name == "fiber.tls_slot":
            self.builder.store(self.m.fiber_slot(), self.place_address(dest))
            return
        if name == "heap.tls_stripe":
            self.builder.store(self.m.heap_stripe_slot(), self.place_address(dest))
            return
        if name == "fiber.switch":
            self.fiber_switch(rv)
            return
        if name == "sys.errno_location":
            r = self.builder.call(self.m.errno_location(self.builder), [])
            self.builder.store(r, self.place_address(dest))
            return
        if name == "sys.spawn_addchdir":
            fa = self.operand(rv.args[0])
            path = self.operand(rv.args[1])
            r = self.builder.call(self.m.spawn_chdir(self.builder), [fa, path])
            self.builder.store(r, self.place_address(dest))
            return
        if name == "sys.c_layout":
            self.builder.store(self.m.c_layout_global(), self.place_address(dest))
            return
        if name == "heap.c_free":
            # Phase 7h (D-519): `free_sized(p, size)` when the target's
            # <stdlib.h> declares it, else `free(p)`.
            p = self.operand(rv.args[0])
            n = self.operand(rv.args[1])
            fn, sized = self.m.c_free_fn()
            self.builder.call(fn, [p, n] if sized else [p])
            return
        if name == "heap.c_max_align":
            d = self.m.opts.c_fact("malloc")
            a = int(d["max_align"]) if isinstance(d, dict) and "max_align" in d else 16
            self.builder.store(ir.Constant(I64, a), self.place_address(dest))
            return
        if name == "thread.set_stack_low":
            # std.thread's trampoline (D-458): the thread's stack is exactly
            # known, so the `@recursive` limit is its lowest usable address
            # plus STACK_RESERVE (D-129).  Nothing without `@recursive`.
            lo = self.operand(rv.args[0])
            if self.m.has_recursive:
                self.builder.store(self.builder.add(lo, ir.Constant(I64, STACK_RESERVE)), self.m.stack_limit())
            return
        if name == "crypto.secure_zero":
            # Phase 6f (D-370): a volatile memset, which no optimization
            # removes, even right before the memory is freed.
            sv = self.operand(rv.args[0])
            dst = self.builder.extract_value(sv, 0)
            n = self.builder.extract_value(sv, 1)
            self.builder.call(self.m.memset_intrinsic(), [dst, ir.Constant(ir.IntType(8), 0), n,
                                                          ir.Constant(ir.IntType(1), 1)])
            return
        if name.startswith("math.") or name.startswith("float."):
            self.math_intrinsic(rv, dest)
            return
        if name.startswith("atomic."):
            self.atomic_intrinsic(rv, dest)
            return
        if (name.startswith("hint.") or name.startswith("x86.") or name.startswith("aarch64.")
                or name == "arch.cpu_has"):
            self.arch_intrinsic(rv, dest)
            return
        raise CodegenInternalError(f"unknown intrinsic {name}")

    def atomic_intrinsic(self, rv: cir.Intrinsic, dest: cir.Place) -> None:
        """std.sync's atomics (phase 6d, decisions D-354): ``load atomic``,
        ``store atomic``, ``atomicrmw`` (xchg, add, sub, and, or, xor,
        max / min -- umax / umin for unsigned and pointer-free unsigned
        types), ``cmpxchg`` (a weak exchange is emitted strong, which never
        fails spuriously) and ``fence``, at the value's own size and
        alignment.  A `bool` is accessed as its byte (LLVM has no atomic
        `i1`).  The ordering is the constant last operand(s)."""
        b = self.builder
        name = rv.name
        orders = ("monotonic", "acquire", "release", "acq_rel", "seq_cst")
        if name == "atomic.fence":
            k = self.const_int(rv.args[0])
            if k == 0:
                return  # a relaxed fence orders nothing (LLVM rejects it)
            b.fence(orders[k])
            return
        ty = rv.type_arg
        assert ty is not None
        is_bool = isinstance(ty, T.BoolType)
        llty: ir.Type = self.m.mem_type(ty)
        if is_bool:
            llty = ir.IntType(8)
        size = T.size_of(ty)
        ptr = self.operand(rv.args[0])

        def widen(v: ir.Value) -> ir.Value:
            if is_bool:
                return b.zext(v, ir.IntType(8))
            return v

        def narrow(v: ir.Value) -> ir.Value:
            if is_bool:
                return b.icmp_unsigned("!=", v, ir.Constant(ir.IntType(8), 0))
            return v

        out: ir.Value | None = None
        if name == "atomic.load":
            k = self.const_int(rv.args[1])
            out = narrow(b.load_atomic(ptr, orders[k], size, typ=llty))
        elif name == "atomic.store":
            v = widen(self.operand(rv.args[1]))
            k = self.const_int(rv.args[2])
            # (llvmlite's `store_atomic` wants a typed pointer; the
            # instruction itself takes an opaque one.)
            st = ir.instructions.StoreAtomicInstr(b.block, v, ptr, orders[k], size)
            b._insert(st)
            return
        elif name == "atomic.cmpxchg" or name == "atomic.cmpxchg_weak":
            want = widen(self.operand(rv.args[1]))
            new = widen(self.operand(rv.args[2]))
            k = self.const_int(rv.args[3])
            f = self.const_int(rv.args[4])
            pair = b.cmpxchg(ptr, want, new, orders[k], orders[f])
            out = narrow(b.extract_value(pair, 0))
        else:
            v = widen(self.operand(rv.args[1]))
            k = self.const_int(rv.args[2])
            op = name[len("atomic."):]
            signed = isinstance(ty, T.IntType) and ty.signed
            if op == "swap":
                op = "xchg"
            elif op == "max" and not signed:
                op = "umax"
            elif op == "min" and not signed:
                op = "umin"
            out = narrow(b.atomic_rmw(op, ptr, v, orders[k]))
        if out is not None:
            b.store(out, self.place_address(dest))

    def const_int(self, op: cir.Operand) -> int:
        """The value of a constant integer operand (an atomic ordering)."""
        if not isinstance(op, cir.Const) or not isinstance(op.value, int):
            raise CodegenInternalError(f"expected a constant operand, found {op!r}")
        return op.value

    def arch_intrinsic(self, rv: cir.Intrinsic, dest: cir.Place) -> None:
        """std.hint, std.arch.cpu_has and the std.arch instructions (phase
        5.3, spec 3.6, decisions D-326): ``llvm.expect`` / ``llvm.assume``
        / ``llvm.prefetch``, a bit of the CPU feature set the start-up
        filled, the target's own intrinsics (``llvm.x86.ssse3.pshuf.b.128``,
        ``llvm.x86.sse42.crc32.*``, ``llvm.aarch64.neon.tbl1``,
        ``llvm.aarch64.crc32*``)."""
        b = self.builder
        name = rv.name
        args = [self.operand(a) for a in rv.args]
        i1 = ir.IntType(1)
        out: ir.Value | None = None
        if name == "hint.likely" or name == "hint.unlikely":
            fn = self.m.llvm_intrinsic("llvm.expect.i1", i1, [i1, i1])
            out = b.call(fn, [args[0], ir.Constant(i1, 1 if name == "hint.likely" else 0)])
        elif name == "hint.assume":
            b.call(self.m.llvm_intrinsic("llvm.assume", ir.VoidType(), [i1]), [args[0]])
            return
        elif name == "hint.prefetch_at":
            p = self.byte_gep(args[0], args[1], ir.IntType(8))
            wr = rv.args[2]
            loc = rv.args[3]
            assert isinstance(wr, cir.Const) and isinstance(loc, cir.Const)
            fn2 = self.m.llvm_intrinsic("llvm.prefetch.p0", ir.VoidType(), [self.m.ptr_type, I32, I32, I32])
            b.call(fn2, [self.opaque(p), ir.Constant(I32, 1 if wr.value else 0), ir.Constant(I32, int(loc.value)),
                         ir.Constant(I32, 1)])
            return
        elif name == "arch.cpu_has":
            bits = b.load(self.m.cpu_features_global(), typ=I64)
            k = rv.args[0]
            assert isinstance(k, cir.Const) and isinstance(k.value, int)
            out = b.trunc(b.lshr(bits, ir.Constant(I64, k.value)), i1)
        elif name == "x86.pshufb" or name == "aarch64.tbl1":
            v16 = ir.VectorType(ir.IntType(8), 16)
            iname = "llvm.x86.ssse3.pshuf.b.128" if name == "x86.pshufb" else "llvm.aarch64.neon.tbl1.v16i8"
            out = b.call(self.m.llvm_intrinsic(iname, v16, [v16, v16]), args)
        elif name.startswith("x86.crc32c_"):
            width = {"x86.crc32c_u8": 8, "x86.crc32c_u16": 16, "x86.crc32c_u32": 32, "x86.crc32c_u64": 64}[name]
            if width == 64:
                fn3 = self.m.llvm_intrinsic("llvm.x86.sse42.crc32.64.64", I64, [I64, I64])
            else:
                fn3 = self.m.llvm_intrinsic(f"llvm.x86.sse42.crc32.32.{width}", I32, [I32, ir.IntType(width)])
            out = b.call(fn3, args)
        elif name.startswith("aarch64.crc32"):
            suffix = name[len("aarch64.crc32"):]
            if suffix == "x":
                fn4 = self.m.llvm_intrinsic("llvm.aarch64.crc32x", I32, [I32, I64])
                out = b.call(fn4, args)
            else:
                fn5 = self.m.llvm_intrinsic("llvm.aarch64.crc32" + suffix, I32, [I32, I32])
                x = args[1]
                if x.type.width < 32:
                    x = b.zext(x, I32)
                out = b.call(fn5, [args[0], x])
        if out is None:
            raise CodegenInternalError(f"unknown intrinsic {name}")
        b.store(out, self.place_address(dest))

    def math_intrinsic(self, rv: cir.Intrinsic, dest: cir.Place) -> None:
        """The math intrinsics of phase 5g (decisions D-270): the LLVM
        intrinsic of the same name at the operand's width, with no fast-math
        flags.  ``ctlz`` / ``cttz`` are defined for 0 (is-zero-poison
        false); the counts are widened or narrowed to the `u32` result."""
        b = self.builder
        name = rv.name
        args = [self.operand(a) for a in rv.args]
        out: ir.Value
        if name.startswith("math."):
            ity = rv.type_arg
            assert isinstance(ity, T.IntType)
            it = ir.IntType(ity.bits)
            x = args[0]
            if name == "math.byte_swap" and ity.bits == 8:
                out = x
            elif name == "math.byte_swap":
                out = b.call(self.m.llvm_intrinsic(f"llvm.bswap.i{ity.bits}", it, [it]), [x])
            elif name == "math.reverse_bits":
                out = b.call(self.m.llvm_intrinsic(f"llvm.bitreverse.i{ity.bits}", it, [it]), [x])
            else:
                short = name[len("math."):]
                llvm = {"count_ones": "ctpop", "leading_zeros": "ctlz", "trailing_zeros": "cttz"}[short]
                params = [it]
                call_args = [x]
                if llvm != "ctpop":
                    params = [it, ir.IntType(1)]
                    call_args = [x, ir.Constant(ir.IntType(1), 0)]
                cnt = b.call(self.m.llvm_intrinsic(f"llvm.{llvm}.i{ity.bits}", it, params), call_args)
                if ity.bits > 32:
                    out = b.trunc(cnt, ir.IntType(32))
                elif ity.bits < 32:
                    out = b.zext(cnt, ir.IntType(32))
                else:
                    out = cnt
        else:
            fty = rv.ty
            assert isinstance(fty, T.FloatType)
            ft = self.m.mem_type(fty)
            suffix = "f32" if fty.bits == 32 else "f64"
            llvm = {"sqrt": "sqrt", "floor": "floor", "ceil": "ceil", "trunc": "trunc", "round": "round",
                    "round_even": "roundeven", "abs": "fabs", "copysign": "copysign", "minimum": "minimum",
                    "maximum": "maximum", "fma": "fma"}[name[len("float."):]]
            out = b.call(self.m.llvm_intrinsic(f"llvm.{llvm}.{suffix}", ft, [ft] * len(args)), args)
        b.store(out, self.place_address(dest))

    # --- vectors (spec 3.6, 8.3; phase 5.3, decisions D-319) -----------------

    def vec_llty(self, ty: T.Type) -> ir.Type:
        return self.m.mem_type(ty)

    def vec_splat(self, x: ir.Value, vt: T.VectorType) -> ir.Value:
        """Every lane ``x``: an ``insertelement`` into zeroes and a
        ``shufflevector`` with an all-zero mask (no lane is ever undefined)."""
        b = self.builder
        vty = self.vec_llty(vt)
        v = b.insert_element(ir.Constant(vty, None), x, ir.Constant(I32, 0))
        return b.shuffle_vector(v, ir.Constant(vty, None), ir.Constant(ir.VectorType(I32, vt.lanes), [0] * vt.lanes))

    def vec_intrinsic(self, name: str, vt: T.Type, args: list[ir.Value], ret: ir.Type | None = None) -> ir.Value:
        """``llvm.<name>.<suffix>`` over the vector type ``vt`` (``v4i32``)."""
        assert isinstance(vt, T.VectorType)
        vty = self.vec_llty(vt)
        params: list[ir.Type] = []
        for a in args:
            params.append(a.type)
        rty = vty if ret is None else ret
        return self.builder.call(self.m.llvm_intrinsic(f"llvm.{name}.{vector_suffix(vt)}", rty, params), args)

    def vec_reduce(self, name: str, vt: T.VectorType, v: ir.Value) -> ir.Value:
        lty = self.m.mem_type(vt.elem)
        return self.builder.call(self.m.llvm_intrinsic(f"llvm.vector.reduce.{name}.{vector_suffix(vt)}", lty,
                                                       [v.type]), [v])

    def vec_all(self, m: ir.Value, lanes: int) -> ir.Value:
        mt = T.VectorType(lanes, T.BOOL)
        return self.vec_reduce("and", mt, m)

    def vec_cmp(self, op: str, vt: T.VectorType, a: ir.Value, b2: ir.Value) -> ir.Value:
        b = self.builder
        sym = {"eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}[op]
        elem = vt.elem
        if isinstance(elem, T.FloatType):
            if op == "ne":
                return b.fcmp_unordered("!=", a, b2)
            return b.fcmp_ordered(sym, a, b2)
        if isinstance(elem, T.IntType) and elem.signed:
            return b.icmp_signed(sym, a, b2)
        return b.icmp_unsigned(sym, a, b2)

    def vec_select_cmp(self, op: str, vt: T.VectorType, a: ir.Value, b2: ir.Value) -> ir.Value:
        """``min`` (op "le") / ``max`` ("ge") lane by lane, as the scalar
        `select`s (D-116)."""
        return self.builder.select(self.vec_cmp(op, vt, a, b2), a, b2)

    def vec_const_int(self, vt: T.VectorType, v: int) -> ir.Value:
        elem = vt.elem
        assert isinstance(elem, T.IntType)
        return ir.Constant(self.vec_llty(vt), [normalize_int(v, elem.bits)] * vt.lanes)

    def vec_elem_ptr(self, slice_v: ir.Value, at: ir.Value, elem: T.Type) -> ir.Value:
        b = self.builder
        base = b.extract_value(slice_v, 0)
        return self.byte_gep(base, at, self.m.mem_type(elem))

    def byte_gep(self, base: ir.Value, idx: ir.Value, ety: ir.Type) -> ir.Value:
        """``base + idx`` elements of ``ety`` (no ``inbounds``)."""
        b = self.builder
        if base.type.is_opaque:
            return b.gep(base, [idx], inbounds=False, source_etype=ety)
        return b.gep(self.typed_ptr(base, ety), [idx], inbounds=False)

    def vector_op(self, rv: cir.VectorOp, dest: cir.Place) -> None:
        """One ``cir.VectorOp``: LLVM vector instructions and the matching
        ``llvm.*`` vector intrinsics, never a fast-math flag (spec 8.3);
        loads and stores of vector memory carry the element alignment
        (``load_unchecked`` / ``store_unchecked``) or the vector's (its own
        slot)."""
        b = self.builder
        op = rv.op
        if op == "to_array":
            self.vec_to_array(rv, dest)
            return
        if op == "store_unchecked":
            self.vec_store(rv)
            return
        if op == "from_array":
            out = self.vec_from_array(rv)
        else:
            out = self.vec_value(rv)
        dty = self.fn.place_type(dest)
        ptr = self.typed_ptr(self.place_address(dest), self.m.mem_type(dty))
        if isinstance(dty, T.VectorType):
            b.store(out, ptr, align=T.align_of(dty))
        else:
            b.store(out, ptr)

    def vec_to_array(self, rv: cir.VectorOp, dest: cir.Place) -> None:
        b = self.builder
        v = self.operand(rv.args[0])
        vt = self.fn.operand_type(rv.args[0])
        assert isinstance(vt, T.VectorType)
        aty = self.m.mem_type(T.ArrayType(vt.elem, vt.lanes))
        base = self.typed_ptr(self.place_address(dest), aty)
        k = 0
        while k < vt.lanes:
            x = b.extract_element(v, ir.Constant(I32, k))
            b.store(x, b.gep(base, [ir.Constant(I32, 0), ir.Constant(I32, k)], inbounds=True))
            k += 1

    def vec_from_array(self, rv: cir.VectorOp) -> ir.Value:
        b = self.builder
        vt = rv.ty
        assert isinstance(vt, T.VectorType)
        a = rv.args[0]
        aty = self.m.mem_type(T.ArrayType(vt.elem, vt.lanes))
        out: ir.Value = ir.Constant(self.vec_llty(vt), None)
        if isinstance(a, cir.Const) or not is_indirect(self.fn.operand_type(a)):
            arr = self.operand(a)
            k = 0
            while k < vt.lanes:
                out = b.insert_element(out, b.extract_value(arr, k), ir.Constant(I32, k))
                k += 1
            return out
        base = self.typed_ptr(self.operand_address(a), aty)
        k2 = 0
        while k2 < vt.lanes:
            x = b.load(b.gep(base, [ir.Constant(I32, 0), ir.Constant(I32, k2)], inbounds=True),
                       typ=self.m.mem_type(vt.elem))
            out = b.insert_element(out, x, ir.Constant(I32, k2))
            k2 += 1
        return out

    def vec_store(self, rv: cir.VectorOp) -> None:
        """``v.store_unchecked(xs, at)``: ``N`` elements from element ``at``
        of the slice, at the element alignment (a mask lane by lane: a
        `[]bool` holds one byte per element)."""
        b = self.builder
        v = self.operand(rv.args[0])
        vt = self.fn.operand_type(rv.args[0])
        assert isinstance(vt, T.VectorType)
        p = self.vec_elem_ptr(self.operand(rv.args[1]), self.operand(rv.args[2]), vt.elem)
        if vt.is_mask():
            k = 0
            while k < vt.lanes:
                b.store(b.extract_element(v, ir.Constant(I32, k)), self.byte_gep(p, ir.Constant(I64, k), ir.IntType(1)))
                k += 1
            return
        b.store(v, self.typed_ptr(p, self.vec_llty(vt)), align=T.align_of(vt.elem))

    def vec_value(self, rv: cir.VectorOp) -> ir.Value:
        b = self.builder
        op = rv.op
        args = [self.operand(a) for a in rv.args]
        t0 = self.fn.operand_type(rv.args[0]) if len(rv.args) > 0 else rv.ty
        if op == "load_unchecked":
            vt = rv.ty
            assert isinstance(vt, T.VectorType)
            p = self.vec_elem_ptr(args[0], args[1], vt.elem)
            if vt.is_mask():
                out: ir.Value = ir.Constant(self.vec_llty(vt), None)
                k = 0
                while k < vt.lanes:
                    x = b.load(self.byte_gep(p, ir.Constant(I64, k), ir.IntType(1)), typ=ir.IntType(1))
                    out = b.insert_element(out, x, ir.Constant(I32, k))
                    k += 1
                return out
            return b.load(self.typed_ptr(p, self.vec_llty(vt)), typ=self.vec_llty(vt), align=T.align_of(vt.elem))
        if op == "splat":
            vt2 = rv.ty
            assert isinstance(vt2, T.VectorType)
            return self.vec_splat(args[0], vt2)
        assert isinstance(t0, T.VectorType)
        vt = t0
        elem = vt.elem
        signed = isinstance(elem, T.IntType) and elem.signed
        isf = isinstance(elem, T.FloatType)
        if op == "extract":
            return b.extract_element(args[0], args[1])
        if op == "insert":
            return b.insert_element(args[0], args[2], args[1])
        if op in ("eq", "ne", "lt", "le", "gt", "ge"):
            return self.vec_cmp(op, vt, args[0], args[1])
        if op == "add" or op == "add_wrap":
            return b.fadd(args[0], args[1]) if isf else b.add(args[0], args[1])
        if op == "sub" or op == "sub_wrap":
            return b.fsub(args[0], args[1]) if isf else b.sub(args[0], args[1])
        if op == "mul" or op == "mul_wrap":
            return b.fmul(args[0], args[1]) if isf else b.mul(args[0], args[1])
        if op == "div":
            if isf:
                return b.fdiv(args[0], args[1])
            return b.sdiv(args[0], args[1]) if signed else b.udiv(args[0], args[1])
        if op == "rem":
            return b.srem(args[0], args[1]) if signed else b.urem(args[0], args[1])
        if op == "and":
            return b.and_(args[0], args[1])
        if op == "or":
            return b.or_(args[0], args[1])
        if op == "xor":
            return b.xor(args[0], args[1])
        if op == "neg":
            return b.fneg(args[0])
        if op == "bitnot":
            ones = ir.Constant(self.vec_llty(vt), [1 if vt.is_mask() else -1] * vt.lanes)
            if isinstance(elem, T.IntType):
                ones = self.vec_const_int(vt, -1)
            return b.xor(args[0], ones)
        if op == "shl" or op == "shr":
            bits = T.lane_bits(vt)
            amt = args[1]
            aw = amt.type.width
            lt = ir.IntType(bits)
            if aw > bits:
                amt = b.trunc(amt, lt)
            elif aw < bits:
                amt = b.zext(amt, lt)
            s = self.vec_splat(amt, vt)
            if op == "shl":
                return b.shl(args[0], s)
            return b.ashr(args[0], s) if signed else b.lshr(args[0], s)
        if op == "shl_wrapping" or op == "shr_wrapping":
            m = b.and_(args[1], self.vec_const_int(vt, T.lane_bits(vt) - 1))
            if op == "shl_wrapping":
                return b.shl(args[0], m)
            return b.ashr(args[0], m) if signed else b.lshr(args[0], m)
        if op == "min":
            return self.vec_select_cmp("le", vt, args[0], args[1])
        if op == "max":
            return self.vec_select_cmp("ge", vt, args[0], args[1])
        if op == "clamp":
            low = self.vec_select_cmp("ge", vt, args[0], args[1])
            return self.vec_select_cmp("le", vt, low, args[2])
        if op in ("saturating_add", "saturating_sub"):
            kind = "add" if op == "saturating_add" else "sub"
            return self.vec_intrinsic(("s" if signed else "u") + kind + ".sat", vt, [args[0], args[1]])
        if op == "saturating_mul":
            return self.vec_saturating_mul(vt, args[0], args[1])
        if op in ("overflows_add", "overflows_sub", "overflows_mul"):
            kind2 = op[len("overflows_"):]
            pair = ir.LiteralStructType([self.vec_llty(vt), ir.VectorType(ir.IntType(1), vt.lanes)])
            r = self.vec_intrinsic(("s" if signed else "u") + kind2 + ".with.overflow", vt, [args[0], args[1]], pair)
            flags = b.extract_value(r, 1)
            return self.vec_reduce("or", T.VectorType(vt.lanes, T.BOOL), flags)
        if op == "div_ok":
            nz = b.icmp_unsigned("!=", args[1], self.vec_const_int(vt, 0))
            if signed:
                assert isinstance(elem, T.IntType)
                not_min = b.icmp_signed("!=", args[0], self.vec_const_int(vt, elem.min))
                not_m1 = b.icmp_signed("!=", args[1], self.vec_const_int(vt, -1))
                nz = b.and_(nz, b.or_(not_min, not_m1))
            return self.vec_all(nz, vt.lanes)
        if op in ("count_ones", "leading_zeros", "trailing_zeros", "byte_swap", "reverse_bits"):
            if op == "byte_swap":
                if T.lane_bits(vt) == 8:
                    return args[0]
                return self.vec_intrinsic("bswap", vt, [args[0]])
            if op == "reverse_bits":
                return self.vec_intrinsic("bitreverse", vt, [args[0]])
            if op == "count_ones":
                return self.vec_intrinsic("ctpop", vt, [args[0]])
            name = "ctlz" if op == "leading_zeros" else "cttz"
            return self.vec_intrinsic(name, vt, [args[0], ir.Constant(ir.IntType(1), 0)])
        if op in VEC_FLOAT_INTRINSICS:
            return self.vec_intrinsic(VEC_FLOAT_INTRINSICS[op], vt, args)
        if op == "select":
            return b.select(args[0], args[1], args[2])
        if op == "all":
            return self.vec_reduce("and", vt, args[0])
        if op == "any":
            return self.vec_reduce("or", vt, args[0])
        if op == "count" or op == "to_bits":
            bits_v = b.bitcast(args[0], ir.IntType(vt.lanes))
            if op == "count":
                c = b.call(self.m.llvm_intrinsic(f"llvm.ctpop.i{vt.lanes}", ir.IntType(vt.lanes),
                                                 [ir.IntType(vt.lanes)]), [bits_v])
                return int_resize(b, c, vt.lanes, 32)
            rbits = self.m.mem_type(rv.ty).width
            return int_resize(b, bits_v, vt.lanes, rbits)
        if op == "shuffle" or op == "swizzle":
            idx = rv.extra
            assert isinstance(idx, tuple)
            other = args[1] if op == "shuffle" else args[0]
            return b.shuffle_vector(args[0], other, ir.Constant(ir.VectorType(I32, len(idx)), list(idx)))
        if op.startswith("reduce_"):
            return self.vec_reduction(op, vt, args[0])
        if op == "widen" or op == "truncate" or op == "convert":
            dst = rv.ty
            assert isinstance(dst, T.VectorType)
            return self.vec_convert(vt, dst, args[0])
        if op == "bit_cast":
            return b.bitcast(args[0], self.m.mem_type(rv.ty))
        if op == "convert_ok":
            dl = rv.extra
            assert isinstance(dl, T.Type)
            return self.vec_convert_ok(vt, dl, args[0])
        raise CodegenInternalError(f"unknown vector operation {op}")

    def vec_reduction(self, op: str, vt: T.VectorType, v: ir.Value) -> ir.Value:
        """``llvm.vector.reduce.*``; the float sum and product are the
        ordered (sequential) forms starting at ``-0.0`` / ``1.0``: no
        ``reassoc`` flag, so the result is deterministic (spec 3.6)."""
        elem = vt.elem
        b = self.builder
        if isinstance(elem, T.FloatType):
            fty = self.m.mem_type(elem)
            suffix = vector_suffix(vt)
            if op == "reduce_add" or op == "reduce_mul":
                name = "fadd" if op == "reduce_add" else "fmul"
                start = ir.Constant(fty, -0.0 if op == "reduce_add" else 1.0)
                return b.call(self.m.llvm_intrinsic(f"llvm.vector.reduce.{name}.{suffix}", fty, [fty, v.type]),
                              [start, v])
            name2 = "fminimum" if op == "reduce_minimum" else "fmaximum"
            return b.call(self.m.llvm_intrinsic(f"llvm.vector.reduce.{name2}.{suffix}", fty, [v.type]), [v])
        signed = isinstance(elem, T.IntType) and elem.signed
        names = {"reduce_add_wrapping": "add", "reduce_mul_wrapping": "mul", "reduce_and": "and",
                 "reduce_or": "or", "reduce_xor": "xor", "reduce_min": "smin" if signed else "umin",
                 "reduce_max": "smax" if signed else "umax"}
        return self.vec_reduce(names[op], vt, v)

    def vec_saturating_mul(self, vt: T.VectorType, a: ir.Value, b2: ir.Value) -> ir.Value:
        """Widen each lane to twice its width, multiply, clamp, narrow."""
        b = self.builder
        elem = vt.elem
        assert isinstance(elem, T.IntType)
        bits = elem.bits
        wide = ir.VectorType(ir.IntType(2 * bits), vt.lanes)
        if elem.signed:
            wa = b.sext(a, wide)
            wb = b.sext(b2, wide)
        else:
            wa = b.zext(a, wide)
            wb = b.zext(b2, wide)
        p = b.mul(wa, wb)
        hi = ir.Constant(wide, [elem.max] * vt.lanes)
        lo = ir.Constant(wide, [normalize_int(elem.min, 2 * bits)] * vt.lanes)
        if elem.signed:
            p = b.select(b.icmp_signed(">", p, hi), hi, p)
            p = b.select(b.icmp_signed("<", p, lo), lo, p)
        else:
            p = b.select(b.icmp_unsigned(">", p, hi), hi, p)
        return b.trunc(p, self.vec_llty(vt))

    def vec_convert(self, src: T.VectorType, dst: T.VectorType, v: ir.Value) -> ir.Value:
        """A lane-wise numeric conversion: integer resize by the source's
        signedness (widening, ``truncate``), int <-> float, float resize; the
        float-to-integer one only runs on lanes ``convert_ok`` accepted."""
        b = self.builder
        a = src.elem
        d = dst.elem
        dty = self.vec_llty(dst)
        if isinstance(a, T.IntType) and isinstance(d, T.IntType):
            if d.bits < a.bits:
                return b.trunc(v, dty)
            if d.bits > a.bits:
                return b.sext(v, dty) if a.signed else b.zext(v, dty)
            return v
        if isinstance(a, T.IntType) and isinstance(d, T.FloatType):
            return b.sitofp(v, dty) if a.signed else b.uitofp(v, dty)
        if isinstance(a, T.FloatType) and isinstance(d, T.IntType):
            return b.fptosi(v, dty) if d.signed else b.fptoui(v, dty)
        assert isinstance(a, T.FloatType) and isinstance(d, T.FloatType)
        if d.bits < a.bits:
            return b.fptrunc(v, dty)
        if d.bits > a.bits:
            return b.fpext(v, dty)
        return v

    def vec_convert_ok(self, src: T.VectorType, d: T.Type, v: ir.Value) -> ir.Value:
        """Every lane of ``v`` converts to the lane type ``d`` exactly (not
        out of range; a NaN only into integers): the vector ``try_from`` test
        (D-322, D-329)."""
        b = self.builder
        a = src.elem
        n = src.lanes
        dst = T.VectorType(n, d)
        if isinstance(a, T.IntType) and isinstance(d, T.IntType):
            ok: ir.Value = ir.Constant(ir.VectorType(ir.IntType(1), n), [1] * n)
            if d.min > a.min:
                lo = self.vec_const_int(src, d.min)
                ok = b.and_(ok, b.icmp_signed(">=", v, lo) if a.signed else b.icmp_unsigned(">=", v, lo))
            if d.max < a.max:
                hi = self.vec_const_int(src, d.max)
                ok = b.and_(ok, b.icmp_signed("<=", v, hi) if a.signed else b.icmp_unsigned("<=", v, hi))
            return self.vec_all(ok, n)
        sty = self.vec_llty(src)
        if isinstance(a, T.FloatType) and isinstance(d, T.IntType):
            lo_f = float(d.min)
            hi_f = float(1 << (d.bits - 1)) if d.signed else float(1 << d.bits)
            inr = b.and_(b.fcmp_ordered(">=", v, ir.Constant(sty, [lo_f] * n)),
                         b.fcmp_ordered("<", v, ir.Constant(sty, [hi_f] * n)))
            guarded = b.select(inr, v, ir.Constant(sty, None))
            c = self.vec_convert(src, dst, guarded)
            back = self.vec_convert(dst, src, c)
            return self.vec_all(b.and_(inr, b.fcmp_ordered("==", back, v)), n)
        if isinstance(a, T.IntType) and isinstance(d, T.FloatType):
            c2 = self.vec_convert(src, dst, v)
            cty = self.vec_llty(dst)
            lo2 = float(a.min)
            hi2 = float(1 << (a.bits - 1)) if a.signed else float(1 << a.bits)
            inr2 = b.and_(b.fcmp_ordered(">=", c2, ir.Constant(cty, [lo2] * n)),
                          b.fcmp_ordered("<", c2, ir.Constant(cty, [hi2] * n)))
            guarded2 = b.select(inr2, c2, ir.Constant(cty, None))
            back2 = self.vec_convert(dst, src, guarded2)
            return self.vec_all(b.and_(inr2, b.icmp_unsigned("==", back2, v)), n)
        c3 = self.vec_convert(src, dst, v)
        back3 = self.vec_convert(dst, src, c3)
        # Float to float: a NaN lane converts (unordered), as scalar
        # `try_from` (D-269, D-329).
        return self.vec_all(b.fcmp_unordered("==", back3, v), n)

    # --- views (phase 4h, decisions D-202) --------------------------------

    def view_of_deref(self, place: cir.Place) -> cir.Place | None:
        """The view place ``w`` when ``place`` is ``*w`` (its erased pointee),
        else None."""
        if len(place.proj) == 0 or not isinstance(place.proj[len(place.proj) - 1], cir.ProjDeref):
            return None
        base = cir.Place(place.local, place.proj[:len(place.proj) - 1])
        bt = self.fn.place_type(base)
        if isinstance(bt, T.DynType) or isinstance(bt, T.SliceType):
            return base  # a view, or a slice reborrowed (phase 5b)
        return None

    def make_view(self, rv: cir.MakeView) -> ir.Value:
        if isinstance(rv, cir.LinearDynView):
            # `{ data, vtable }` read through the reference to the `linear
            # dyn` (phase 5c, D-237).
            ldt = self.fn.operand_type(rv.ref)
            if not isinstance(ldt, T.RefType) or not isinstance(ldt.pointee, T.LinearDynType):
                raise CodegenInternalError(f"linear_dyn_view of {ldt}")
            ldty = self.m.mem_type(ldt.pointee)
            base = self.operand(rv.ref)
            d_addr = self.builder.gep(base, [ir.Constant(I32, 0), ir.Constant(I32, 0)], inbounds=True,
                                      source_etype=ldty)
            t_addr = self.builder.gep(base, [ir.Constant(I32, 0), ir.Constant(I32, 2)], inbounds=True,
                                      source_etype=ldty)
            vty = self.m.mem_type(rv.ty)
            v0 = self.builder.insert_value(ir.Constant(vty, None), self.builder.load(d_addr, typ=self.m.ptr_type), 0)
            return self.builder.insert_value(v0, self.builder.load(t_addr, typ=self.m.ptr_type), 1)
        if isinstance(rv, cir.MakeLinearDyn):
            # The box's two words, then the table (phase 5c, D-237).
            if rv.table is None:
                raise CodegenInternalError("a `linear dyn` without a function table")
            bt = self.fn.operand_type(rv.ref)
            if not isinstance(bt, T.StructType):
                raise CodegenInternalError(f"make_linear_dyn of {bt}")
            lay = self.m.struct_layout(bt)
            pi = bt.field_index("ptr")
            ai = bt.field_index("alloc")
            if pi is None or ai is None:
                raise CodegenInternalError(f"make_linear_dyn of {bt}: no `ptr` / `alloc` field")
            box = self.operand(rv.ref)
            lty = self.m.mem_type(rv.ty)
            w = self.builder.insert_value(ir.Constant(lty, None), self.builder.extract_value(box, lay.llvm_index[pi]), 0)
            w = self.builder.insert_value(w, self.builder.extract_value(box, lay.llvm_index[ai]), 1)
            return self.builder.insert_value(w, self.m.vtable_ref(rv.table), 2)
        if rv.table is None:
            raise CodegenInternalError("a view without a function table")
        llty = self.m.mem_type(rv.ty)
        v = self.builder.insert_value(ir.Constant(llty, None), self.operand(rv.ref), 0)
        return self.builder.insert_value(v, self.m.vtable_ref(rv.table), 1)

    def table_slot(self, table: ir.Value, it: T.InterfaceType, field: int) -> ir.Value:
        """The address of field ``field`` of a table of ``it``."""
        llty = self.m.vtable_type(it)
        indices = [ir.Constant(I32, 0), ir.Constant(I32, field)]
        return self.builder.gep(table, indices, inbounds=True, source_etype=llty)

    def view_const(self, rv: cir.ViewConst) -> ir.Value:
        dt = self.fn.place_type(rv.place)
        if not isinstance(dt, T.DynType) or dt.iface.view_layout is None:
            raise CodegenInternalError(f"view_const on {dt}")
        view = self.load_place(rv.place)
        table = self.builder.extract_value(view, 1)
        addr = self.table_slot(table, dt.iface, dt.iface.view_layout.const_field(rv.index))
        return self.builder.load(addr, typ=self.m.mem_type(rv.ty))

    def upcast(self, rv: cir.Upcast) -> ir.Value:
        dt = self.fn.operand_type(rv.operand)
        if not isinstance(dt, T.DynType):
            raise CodegenInternalError(f"upcast of {dt}")
        view = self.operand(rv.operand)
        table = self.builder.extract_value(view, 1)
        cur = dt.iface
        for k in rv.path:
            lay = cur.view_layout
            if lay is None:
                raise CodegenInternalError(f"the interface `{cur}` has no table layout")
            addr = self.table_slot(table, cur, lay.embed_field(k))
            table = self.builder.load(addr, typ=self.m.ptr_type)
            cur = cur.embeds[k]
        return self.builder.insert_value(view, table, 1)

    def view_callee(self, inst: cir.Call, view: ir.Value) -> ir.Value:
        """The function in the call's slot of the view's table, typed for
        the call: the member's signature with an opaque receiver (the
        concrete method's own type, so no thunk is needed; D-202)."""
        sl = inst.slot
        assert sl is not None
        it = sl.iface
        if not isinstance(it, T.InterfaceType):
            raise CodegenInternalError("a view call without an interface")
        table = self.builder.extract_value(view, 1)
        addr = self.table_slot(table, it, sl.slot)
        params: list[T.Type] = [T.RefType(T.ErasedType(it), sl.mut)]
        for p in sl.params:
            params.append(p)
        fnty = self.m.charmi_fn_type(params, sl.ret, False)
        return self.builder.load(addr, typ=ir.PointerType(fnty))

    def consumer_callee(self, inst: cir.Call, ld: ir.Value) -> ir.Value:
        """The entry in consuming slot ``slot`` of the table of the `linear
        dyn` ``ld`` (phase 5c, D-237), typed ``(p: *mut u8, alloc:
        Allocator, params..) ret``."""
        sl = inst.slot
        assert sl is not None
        it = sl.iface
        ldt = self.fn.operand_type(inst.args[0])
        if not isinstance(it, T.InterfaceType) or it.view_layout is None or not isinstance(ldt, T.LinearDynType):
            raise CodegenInternalError("a consuming call without a `linear dyn`")
        assert ldt.alloc is not None
        table = self.builder.extract_value(ld, 2)
        field = it.view_layout.consumer_field(sl.slot)
        addr = self.builder.gep(table, [ir.Constant(I32, 0), ir.Constant(I32, field)], inbounds=True,
                                source_etype=self.m.ldyn_table_type(it))
        params: list[T.Type] = [T.RawPtrType(T.U8, True), ldt.alloc]
        for p in sl.params:
            params.append(p)
        fnty = self.m.charmi_fn_type(params, sl.ret, False)
        return self.builder.load(addr, typ=ir.PointerType(fnty))

    def make_aggregate(self, rv: cir.MakeAggregate) -> ir.Value:
        llty = self.m.mem_type(rv.ty)
        n = 0
        if isinstance(rv.ty, T.TupleType):
            n = len(rv.ty.elems)
        elif isinstance(rv.ty, T.ArrayType):
            n = rv.ty.length
        if len(rv.fields) != n:
            raise CodegenInternalError(f"make_aggregate {rv.ty}: wrong element count")
        value: ir.Value = ir.Constant(llty, None)
        for i in range(n):
            value = self.builder.insert_value(value, self.operand(rv.fields[i]), i)
        return value

    def make_slice(self, rv: cir.MakeSlice, proven: bool = False) -> ir.Value:
        if not isinstance(rv.ty, T.SliceType):
            raise CodegenInternalError(f"make_slice of type {rv.ty}")
        ptr = self.operand(rv.ptr)
        if isinstance(self.fn.operand_type(rv.ptr), T.SliceType):
            ptr = self.builder.extract_value(ptr, 0)  # a sub-slice of a slice (D-119)
        start = rv.start
        if not (isinstance(start, cir.Const) and start.value == 0):
            ptr = self.elem_gep(ptr, self.m.mem_type(rv.ty.elem), [self.operand(start)], proven)
        value: ir.Value = ir.Constant(self.m.mem_type(rv.ty), None)
        value = self.builder.insert_value(value, ptr, 0)
        return self.builder.insert_value(value, self.operand(rv.len), 1)

    def bit_cast(self, rv: cir.BitCast, dest: ir.Value) -> None:
        """Store the bits of the operand into ``dest`` (memory of the target
        type; same size, plain data: decisions D-061).  A pointer value is
        stored as is into pointer memory, else as its address (``ptrtoint``),
        since llvmlite cannot spell a typed pointer to ``ptr``."""
        src_ty = self.fn.operand_type(rv.operand)
        if not isinstance(rv.operand, cir.Const) and isinstance(src_ty, T.ArrayType):
            # Same size, plain data: a byte copy (D-065).
            self.copy_memory(dest, self.place_address(rv.operand.place), src_ty, True)
            return
        value = self.operand(rv.operand)
        if isinstance(value.type, ir.PointerType):
            if isinstance(rv.to_ty, T.RawPtrType):
                self.builder.store(value, dest)
                return
            value = self.builder.ptrtoint(value, ir.IntType(T.POINTER_BITS))
        # The destination's memory is only as aligned as its own type: an
        # `i128` stored into a `[2]u64` slot gets `align 8`, not 16.
        self.builder.store(value, self.typed_ptr(dest, value.type), align=type_align(rv.to_ty))

    def repeat_array(self, rv: cir.RepeatArray, dest: ir.Value) -> None:
        """Store ``count`` copies of the ``[M]T`` operand into ``dest`` (an
        ``[M * count]T`` place) with a loop (one store for count <= 1)."""
        if not isinstance(rv.ty, T.ArrayType):
            raise CodegenInternalError(f"repeat_array of type {rv.ty}")
        chunk_ty = self.fn.operand_type(rv.operand)
        if rv.count == 0 or T.size_of(chunk_ty) == 0:
            return  # nothing to store (also for a zero-sized element)
        big = is_indirect(chunk_ty)
        chunk: ir.Value
        if big:
            chunk = self.operand_address(rv.operand)
        else:
            chunk = self.operand(rv.operand)
        chunk_llty = self.m.mem_type(chunk_ty)
        i64 = ir.IntType(64)
        if rv.count == 1:
            if big:
                self.copy_memory(dest, chunk, chunk_ty, True)
            else:
                self.builder.store(chunk, self.typed_ptr(dest, chunk_llty))
            return
        b = self.builder
        pre = b.block
        loop = self.llfn.append_basic_block(f"repeat.{len(self.llfn.blocks)}")
        done = self.llfn.append_basic_block(f"repeat.end.{len(self.llfn.blocks)}")
        b.branch(loop)
        b.position_at_end(loop)
        i = b.phi(i64)
        i.add_incoming(ir.Constant(i64, 0), pre)
        if big:
            self.copy_memory(self.elem_gep(dest, chunk_llty, [i]), chunk, chunk_ty, False)
        else:
            b.store(chunk, self.elem_gep(dest, chunk_llty, [i]))
        nxt = b.add(i, ir.Constant(i64, 1))
        i.add_incoming(nxt, loop)
        b.cbranch(b.icmp_unsigned("<", nxt, ir.Constant(i64, rv.count)), loop, done)
        b.position_at_end(done)

    def binop(self, rv: cir.BinOp, proven: bool = False) -> ir.Value:
        b = self.builder
        lhs = self.operand(rv.lhs)
        rhs = self.operand(rv.rhs)
        op = rv.op
        ty = rv.ty
        if isinstance(ty, T.RangeType):
            ty = ty.base
        if isinstance(ty, T.FloatType):
            return self.float_binop(op, lhs, rhs)
        # `nsw` / `nuw` only for an operation the range analysis proved (D-117).
        flags: list[str] = []
        if proven and (op == "add" or op == "sub" or op == "mul"):
            if is_signed(ty):
                flags.append("nsw")
            else:
                flags.append("nuw")
        if op == "ptr_add" or op == "ptr_sub":
            if not isinstance(ty, T.RawPtrType):
                raise CodegenInternalError(f"`{op}` on {ty}")
            count = rhs
            if op == "ptr_sub":
                count = b.sub(ir.Constant(rhs.type, 0), rhs)
            return self.elem_gep(lhs, self.m.mem_type(ty.pointee), [count])
        if op == "add" or op == "add_wrap":
            return b.add(lhs, rhs, flags=flags)
        if op == "sub" or op == "sub_wrap":
            return b.sub(lhs, rhs, flags=flags)
        if op == "mul" or op == "mul_wrap":
            return b.mul(lhs, rhs, flags=flags)
        if op == "div":
            if is_signed(ty):
                return b.sdiv(lhs, rhs)
            return b.udiv(lhs, rhs)
        if op == "rem":
            if is_signed(ty):
                return b.srem(lhs, rhs)
            return b.urem(lhs, rhs)
        if op == "shl" or op == "shr":
            # The amount may have any integer type (D-115): bring it to the
            # shifted value's width (a proven amount is below `bits` <= 128,
            # so neither conversion changes it), and mask it unless proven.
            bits = int_bits(ty)
            amount = rhs
            abits = int_bits(self.fn.operand_type(rv.rhs))
            if abits > bits:
                amount = b.trunc(amount, lhs.type)
            elif abits < bits:
                amount = b.zext(amount, lhs.type)
            if not proven:
                amount = b.and_(amount, ir.Constant(lhs.type, bits - 1))
            if op == "shl":
                return b.shl(lhs, amount)
            if is_signed(ty):
                return b.ashr(lhs, amount)
            return b.lshr(lhs, amount)
        if op == "and":
            return b.and_(lhs, rhs)
        if op == "or":
            return b.or_(lhs, rhs)
        if op == "xor":
            return b.xor(lhs, rhs)
        if op == "eq":
            return b.icmp_unsigned("==", lhs, rhs)
        if op == "ne":
            return b.icmp_unsigned("!=", lhs, rhs)
        if op == "lt" or op == "le" or op == "gt" or op == "ge":
            pred = "<"
            if op == "le":
                pred = "<="
            elif op == "gt":
                pred = ">"
            elif op == "ge":
                pred = ">="
            if is_signed(ty):
                return b.icmp_signed(pred, lhs, rhs)
            return b.icmp_unsigned(pred, lhs, rhs)
        raise CodegenInternalError(f"unknown binary operator `{op}`")

    def float_binop(self, op: str, lhs: ir.Value, rhs: ir.Value) -> ir.Value:
        """IEEE arithmetic and ordered comparisons (`!=` is unordered: NaN !=
        NaN), no fast-math flags (decisions D-056)."""
        b = self.builder
        if op == "fadd":
            return b.fadd(lhs, rhs)
        if op == "fsub":
            return b.fsub(lhs, rhs)
        if op == "fmul":
            return b.fmul(lhs, rhs)
        if op == "fdiv":
            return b.fdiv(lhs, rhs)
        if op == "eq":
            return b.fcmp_ordered("==", lhs, rhs)
        if op == "ne":
            return b.fcmp_unordered("!=", lhs, rhs)
        if op == "lt":
            return b.fcmp_ordered("<", lhs, rhs)
        if op == "le":
            return b.fcmp_ordered("<=", lhs, rhs)
        if op == "gt":
            return b.fcmp_ordered(">", lhs, rhs)
        if op == "ge":
            return b.fcmp_ordered(">=", lhs, rhs)
        raise CodegenInternalError(f"unknown float operator `{op}`")

    def unop(self, rv: cir.UnOp, proven: bool = False) -> ir.Value:
        b = self.builder
        v = self.operand(rv.operand)
        if rv.op == "fneg":
            return b.fneg(v)
        if rv.op == "not":
            return b.xor(v, ir.Constant(v.type, 1))
        if rv.op == "bitnot":
            bits = int_bits(rv.ty)
            return b.xor(v, ir.Constant(v.type, normalize_int(-1, bits)))
        if rv.op == "neg":
            flags: list[str] = []
            if proven:
                if is_signed(rv.ty):
                    flags.append("nsw")
                else:
                    flags.append("nuw")
            return b.sub(ir.Constant(v.type, 0), v, flags=flags)
        raise CodegenInternalError(f"unknown unary operator `{rv.op}`")

    def cast(self, rv: cir.Cast) -> ir.Value:
        b = self.builder
        v = self.operand(rv.operand)
        src = rv.from_ty
        dst = rv.to_ty
        if isinstance(src, T.RangeType):
            src = src.base  # a `Range` value is its integer (D-120)
        if isinstance(dst, T.RangeType):
            dst = dst.base
        src_int = isinstance(src, (T.IntType, T.BoolType))
        src_ptr = isinstance(src, (T.RefType, T.RawPtrType))
        dst_ptr = isinstance(dst, (T.RefType, T.RawPtrType))
        if src_int and isinstance(dst, T.IntType):
            sb = int_bits(src)
            db = dst.bits
            target = ir.IntType(db)
            if db > sb:
                if is_signed(src):
                    return b.sext(v, target)
                return b.zext(v, target)
            if db < sb:
                return b.trunc(v, target)
            return v
        if src_ptr and dst_ptr:
            return v
        if isinstance(src, T.DynType) and isinstance(dst, T.DynType):
            return v  # `dyn I` -> `dyn &I`: the same view (phase 4h)
        if isinstance(src, T.SliceType) and isinstance(dst, T.SliceType):
            return v  # `[]mut T` -> `[]T`: the same fat pointer (phase 5b)
        if src_ptr and isinstance(dst, T.IntType):
            return b.ptrtoint(v, ir.IntType(dst.bits))
        if src_int and dst_ptr:
            return b.inttoptr(v, self.m.ptr_type)
        if isinstance(src, T.FloatType) and isinstance(dst, T.IntType):
            # Only lowered after the range tests of `try_from` (phase 5g,
            # decisions D-269): the value is in range, so never poison.
            if dst.signed:
                return b.fptosi(v, ir.IntType(dst.bits))
            return b.fptoui(v, ir.IntType(dst.bits))
        if src_int and isinstance(dst, T.FloatType):
            if is_signed(src):
                return b.sitofp(v, self.m.mem_type(dst))
            return b.uitofp(v, self.m.mem_type(dst))
        if isinstance(src, T.FloatType) and isinstance(dst, T.FloatType):
            if dst.bits > src.bits:
                return b.fpext(v, self.m.mem_type(dst))
            if dst.bits < src.bits:
                return b.fptrunc(v, self.m.mem_type(dst))
            return v
        raise CodegenInternalError(f"unsupported cast {src} -> {dst}")

    def union_into(self, dest: ir.Value, rv: cir.MakeStruct) -> None:
        """A union value (phase 6a, D-332): zero bytes, then the member."""
        size = T.size_of(rv.struct)
        if size > 0:
            self.builder.call(self.m.memset_intrinsic(), [self.opaque(dest), ir.Constant(ir.IntType(8), 0),
                                                         ir.Constant(I64, size), ir.Constant(ir.IntType(1), 0)])
        op = rv.fields[0]
        if not is_novalue(self.fn.operand_type(op)):
            self.store_operand(dest, op)

    def make_struct(self, rv: cir.MakeStruct) -> ir.Value:
        if rv.union_member >= 0:
            slot = self.entry_alloca(rv.struct, "union")
            self.union_into(slot, rv)
            return self.builder.load(slot, typ=self.m.mem_type(rv.struct))
        layout = self.m.struct_layout(rv.struct)
        if len(rv.fields) != len(rv.struct.fields):
            raise CodegenInternalError(f"make_struct {rv.struct.name}: wrong field count")
        value: ir.Value = ir.Constant(layout.llvm_type, None)
        for i in range(len(rv.fields)):
            value = self.builder.insert_value(value, self.operand(rv.fields[i]), layout.llvm_index[i])
        return value

    # --- instructions -----------------------------------------------------

    def inst(self, inst: cir.Inst) -> None:
        if isinstance(inst, cir.Assign):
            rv = inst.value
            if isinstance(rv, cir.RepeatArray):
                self.repeat_array(rv, self.place_address(inst.dest))
                return
            if isinstance(rv, cir.BitCast):
                self.bit_cast(rv, self.place_address(inst.dest))
                return
            if isinstance(rv, cir.MakeEnum):
                self.make_enum(rv, inst.dest)
                return
            if isinstance(rv, cir.TakeElem):
                self.take_elem(rv, inst.dest, inst.proven)
                return
            if isinstance(rv, cir.Intrinsic):
                self.intrinsic(rv, inst.dest)
                return
            if isinstance(rv, cir.VectorOp):
                self.vector_op(rv, inst.dest)  # phase 5.3
                return
            dest_ty = self.fn.place_type(inst.dest)
            if is_indirect(dest_ty):
                if isinstance(rv, cir.Use):
                    src = self.operand_address(rv.operand)
                    self.copy_memory(self.place_address(inst.dest), src, dest_ty, True)
                    return
                if isinstance(rv, cir.MakeAggregate) or isinstance(rv, cir.MakeStruct):
                    self.aggregate_in_place(inst.dest, rv, dest_ty)
                    return
                raise CodegenInternalError(f"rvalue {rv!r} of the large aggregate type {dest_ty}")
            value = self.rvalue(rv, inst.proven)
            self.builder.store(value, self.place_address(inst.dest))
            return
        if isinstance(inst, cir.Call):
            self.call(inst)
            return
        if isinstance(inst, (cir.StorageLive, cir.StorageDead, cir.Discard, cir.Destructure, cir.IterEnd,
                             cir.ErrDeferBegin, cir.ErrDeferEnd)):
            # Scope and consumption markers for the checkers; no code.
            return
        raise CodegenInternalError(f"unknown instruction {inst!r}")

    def indirect_callee(self, op: cir.Operand, ft: T.FnType) -> ir.Value:
        """The function a `fn` value names, typed for the call (D-090).  A
        constant is the function itself (a direct call); a value loaded
        from memory is loaded as a typed function pointer, which llvmlite
        needs to form the call (LLVM reads it as `ptr`)."""
        if isinstance(op, cir.Const):
            if not isinstance(op.value, cir.Function):
                raise CodegenInternalError(f"indirect call through the constant {op.value!r}")
            return self.m.callee(op.value)
        params: list[T.Type] = []
        for p in ft.params:
            params.append(p)
        fnty = self.m.charmi_fn_type(params, ft.ret, False)
        return self.builder.load(self.place_address(op.place), typ=ir.PointerType(fnty))

    def call(self, inst: cir.Call) -> None:
        func = inst.func
        charmi = True
        if func is None and inst.slot is not None:
            self.view_call(inst)
            return
        if func is None:
            if inst.callee is None:
                raise CodegenInternalError("call without a callee")
            ft = self.fn.operand_type(inst.callee)
            if not isinstance(ft, T.FnType):
                raise CodegenInternalError(f"indirect call through a value of type {ft}")
            if ft.c_abi:
                # Through a C function pointer (phase 6a, D-333, D-334).
                sig = self.m.c_sig(list(ft.params), ft.ret, ft.variadic)
                if isinstance(inst.callee, cir.Const) and isinstance(inst.callee.value, cir.ExternFn):
                    target: ir.Value = self.m.declare_extern(inst.callee.value)
                elif isinstance(inst.callee, cir.Const) and isinstance(inst.callee.value, cir.Function):
                    target = self.m.c_entry(inst.callee.value)
                else:
                    target = self.builder.load(self.place_address(inst.callee.place), typ=ir.PointerType(sig.fnty))
                self.c_call(target, sig, list(ft.params), ft.ret, inst)
                return
            llfn = self.indirect_callee(inst.callee, ft)
            param_types = list(ft.params)
            variadic = False
            ret = ft.ret
        elif isinstance(func, cir.ExternFn):
            llfn = self.m.callee(func)
            self.c_call(llfn, self.m.c_sig(func.params, func.ret, func.variadic), func.params, func.ret, inst)
            return
        else:
            llfn = self.m.callee(func)
            param_types = []
            for lid in func.params:
                param_types.append(func.locals[lid].ty)
            variadic = False
            ret = func.ret
        if len(inst.args) < len(param_types) or (len(inst.args) > len(param_types) and not variadic):
            raise CodegenInternalError(f"call to `{llfn.name}` with {len(inst.args)} arguments")
        args: list[ir.Value] = []
        sret = charmi and by_pointer(ret)
        sret_slot: ir.Value | None = None
        sret_direct = False
        if sret:
            # The callee writes the result here when it returns (D-065).  A
            # destination behind a reference is resolved after the call, as
            # for a plain store, so the result goes to a scratch slot first.
            if inst.dest is not None:
                sret_direct = True
                for p in inst.dest.proj:
                    if isinstance(p, cir.ProjDeref):
                        sret_direct = False
            if sret_direct and inst.dest is not None:
                sret_slot = self.place_address(inst.dest)
            else:
                sret_slot = self.entry_alloca(ret, "ret")
            args.append(self.opaque(sret_slot))
        for i in range(len(inst.args)):
            op = inst.args[i]
            if i < len(param_types):
                if is_novalue(param_types[i]):
                    continue
                if charmi and by_pointer(param_types[i]):
                    args.append(self.opaque(self.arg_address(op)))
                    continue
                args.append(self.operand(op))
            else:
                args.append(self.variadic_arg(op))
        attrs: tuple[str, ...] = ()
        if isinstance(ret, T.NeverType):
            # The call site says so too: an indirect call's callee is a
            # value, and the `unreachable` after it relies on this (D-125).
            attrs = ("noreturn",)
        result = self.builder.call(llfn, args, attrs=attrs)
        if sret:
            if inst.dest is not None and not sret_direct and sret_slot is not None:
                self.copy_memory(self.place_address(inst.dest), sret_slot, ret, False)
            return
        if inst.dest is not None and not is_novalue(ret):
            self.builder.store(result, self.place_address(inst.dest))

    def view_call(self, inst: cir.Call) -> None:
        """A call through a view (D-202): the table's slot, called with the
        view's reference as the receiver."""
        sl = inst.slot
        assert sl is not None
        if len(inst.args) != len(sl.params) + 1:
            raise CodegenInternalError(f"view call of `{sl.name}` with {len(inst.args)} arguments")
        view = self.operand(inst.args[0])
        ret = sl.ret
        args: list[ir.Value] = []
        sret = by_pointer(ret)
        sret_slot: ir.Value | None = None
        if sl.consumes:
            llfn = self.consumer_callee(inst, view)
        else:
            llfn = self.view_callee(inst, view)
        if sret:
            sret_slot = self.entry_alloca(ret, "ret")
            args.append(self.opaque(sret_slot))
        if sl.consumes:
            # The entry takes the box's words (phase 5c, D-237).
            ldt = self.fn.operand_type(inst.args[0])
            assert isinstance(ldt, T.LinearDynType) and ldt.alloc is not None
            args.append(self.builder.extract_value(view, 0))
            av = self.builder.extract_value(view, 1)
            if is_indirect(ldt.alloc):
                slot_a = self.entry_alloca(ldt.alloc, "alloc")
                self.builder.store(av, slot_a)
                args.append(self.opaque(slot_a))
            elif not is_novalue(ldt.alloc):
                args.append(av)
        else:
            args.append(self.builder.extract_value(view, 0))
        i = 0
        while i < len(sl.params):
            pt = sl.params[i]
            op = inst.args[i + 1]
            i += 1
            if is_novalue(pt):
                continue
            if by_pointer(pt):
                args.append(self.opaque(self.arg_address(op)))
                continue
            args.append(self.operand(op))
        attrs: tuple[str, ...] = ()
        if isinstance(ret, T.NeverType):
            attrs = ("noreturn",)
        result = self.builder.call(llfn, args, attrs=attrs)
        if sret:
            if inst.dest is not None and sret_slot is not None:
                self.copy_memory(self.place_address(inst.dest), sret_slot, ret, False)
            return
        if inst.dest is not None and not is_novalue(ret):
            self.builder.store(result, self.place_address(inst.dest))

    # --- C calls (phase 6a, decisions D-334) -------------------------------

    def bytes_slot(self, n: int, align: int) -> ir.Value:
        """A scratch slot of ``n`` bytes in the entry block."""
        if self.entry is None:
            raise CodegenInternalError("no entry block")
        eb = ir.IRBuilder(self.entry)
        eb.position_at_start(self.entry)
        if self.sub is not None:
            eb.debug_metadata = self.sub.entry_loc
        if n < 1:
            n = 1
        a = eb.alloca(ir.ArrayType(ir.IntType(8), n), name="c")
        a.align = align
        return a

    def value_address(self, op: cir.Operand, ty: T.Type) -> ir.Value:
        """The address of the bytes of ``op`` (a place's own address, or a
        scratch copy of a constant)."""
        if isinstance(op, cir.Const):
            slot = self.entry_alloca(ty, "arg")
            self.builder.store(self.operand(op), self.typed_ptr(slot, self.m.mem_type(ty)))
            return slot
        return self.place_address(op.place)

    def c_call(self, callee: ir.Value, sig: CSig, params: list[T.Type], ret: T.Type, inst: cir.Call) -> None:
        """A call with the C convention ``sig``: aggregates are copied into
        the registers' types clang uses (through a scratch slot), or passed
        by pointer to a copy; a result comes back the same way."""
        abi = sig.abi
        b = self.builder
        args: list[ir.Value] = []
        ret_slot: ir.Value | None = None
        if abi.ret.kind == "sret":
            ret_slot = self.bytes_slot(T.size_of(ret), max(abi.ret.align, 8))
            args.append(self.opaque(ret_slot))
        i = 0
        while i < len(inst.args):
            op = inst.args[i]
            if i >= len(params):
                args.append(self.variadic_arg(op))
                i += 1
                continue
            p = params[i]
            a = abi.params[i]
            i += 1
            if a.kind == "ignore":
                continue
            if a.kind == "direct" and a.parts[0].kind == "mem":
                args.append(self.operand(op))
                continue
            src = self.value_address(op, p)
            size = T.size_of(p)
            if a.kind == "byval" or a.kind == "ref":
                tmp = self.bytes_slot(size, max(T.align_of(p), a.align, 8))
                self.copy_memory(tmp, src, p, False)
                args.append(self.opaque(tmp))
                continue
            slot = self.bytes_slot(coerce_bytes(size, a), 16)
            self.copy_memory(slot, src, p, False)
            k = 0
            while k < len(a.parts):
                llty = self.m.c_type(a.parts[k])
                args.append(b.load(self.byte_offset(slot, 8 * k, llty), typ=llty))
                k += 1
        attrs: tuple[str, ...] = ()
        if isinstance(ret, T.NeverType):
            attrs = ("noreturn",)
        result = b.call(callee, args, attrs=attrs)
        k = 0
        while k < len(sig.arg_attrs) and k < len(args):
            if len(sig.arg_attrs[k]) > 0:
                result.arg_attributes[k] = CArgAttributes(sig.arg_attrs[k])
            k += 1
        dest = inst.dest
        if dest is None or is_novalue(ret):
            return
        r = abi.ret
        if r.kind == "sret":
            assert ret_slot is not None
            self.copy_memory(self.place_address(dest), ret_slot, ret, False)
            return
        if r.kind == "direct" and r.parts[0].kind == "mem":
            b.store(result, self.place_address(dest))
            return
        slot = self.bytes_slot(coerce_bytes(T.size_of(ret), r), 16)
        if r.kind == "pair":
            lo = self.m.c_type(r.parts[0])
            hi = self.m.c_type(r.parts[1])
            b.store(b.extract_value(result, 0), self.byte_offset(slot, 0, lo))
            b.store(b.extract_value(result, 1), self.byte_offset(slot, 8, hi))
        else:
            b.store(result, self.byte_offset(slot, 0, result.type))
        self.copy_memory(self.place_address(dest), slot, ret, False)

    def byte_offset(self, base: ir.Value, off: int, llty: ir.Type) -> ir.Value:
        """``base + off`` bytes, as a pointer to ``llty``."""
        p = self.typed_ptr(base, ir.IntType(8))
        if off != 0:
            p = self.builder.gep(p, [ir.Constant(I64, off)])
        return self.typed_ptr(p, llty)

    def variadic_arg(self, op: cir.Operand) -> ir.Value:
        """C default argument promotions (decisions D-009)."""
        ty = self.fn.operand_type(op)
        if is_novalue(ty):
            raise CodegenInternalError("void value passed as a variadic argument")
        v = self.operand(op)
        if isinstance(ty, T.RangeType):
            ty = ty.base
        if isinstance(ty, T.BoolType):
            return self.builder.zext(v, I32)
        if isinstance(ty, T.IntType) and ty.bits < 32:
            if ty.signed:
                return self.builder.sext(v, I32)
            return self.builder.zext(v, I32)
        if isinstance(ty, T.FloatType) and ty.bits == 32:
            return self.builder.fpext(v, ir.DoubleType())
        return v

    # --- terminators ------------------------------------------------------

    def term(self, block: cir.BasicBlock) -> None:
        t = block.term
        b = self.builder
        if isinstance(t, cir.Goto):
            b.branch(self.blocks[t.target.id])
            return
        if isinstance(t, cir.Branch):
            b.cbranch(self.operand(t.cond), self.blocks[t.then.id], self.blocks[t.else_.id])
            return
        if isinstance(t, cir.Return):
            self.ret(t)
            return
        if isinstance(t, cir.Unreachable):
            # `unreachable` is undefined behaviour if executed, so it is only
            # emitted where the CIR contract guarantees it: after a call to a
            # never-returning function in the same block.
            if t.hint:
                # `std.hint.unreachable()` (phase 5.3, D-326): what unsafe
                # code promised; tagged for the trap audit.
                ins = LocatedUnreachable(b.block)
                b._set_terminator(ins)
                ins.set_metadata("charmi.hint", self.m.module.add_metadata([]))
                return
            if not block_calls_never(self.fn, block):
                raise CodegenInternalError(
                    f"bb{block.id} of `{self.fn.name}` ends in `unreachable` without a never-returning call"
                )
            if self.sub is not None:
                # With -g: an `unreachable` that prints its `!dbg` location.
                b._set_terminator(LocatedUnreachable(b.block))
            else:
                b.unreachable()
            return
        if t is None:
            raise CodegenInternalError(f"bb{block.id} of `{self.fn.name}` has no terminator")
        raise CodegenInternalError(f"unknown terminator {t!r}")

    def ret(self, t: cir.Return) -> None:
        b = self.builder
        ret = self.fn.ret
        if self.fn.max_depth > 0:
            self.leave_recursion()
        if isinstance(ret, T.NeverType):
            raise CodegenInternalError(f"`return` in never-returning function `{self.fn.name}`")
        if isinstance(ret, T.VoidType):
            if self.is_main:
                b.ret(ir.Constant(I32, 0))
            else:
                b.ret_void()
            return
        if t.value is None:
            raise CodegenInternalError(f"`return` without a value in `{self.fn.name}`")
        if self.sret:
            if is_indirect(ret):
                self.copy_memory(self.llfn.args[0], self.operand_address(t.value), ret, True)
            else:
                # A wide vector result (D-329) is a first-class value.
                self.builder.store(self.operand(t.value), self.typed_ptr(self.llfn.args[0], self.m.mem_type(ret)))
            b.ret_void()
            return
        b.ret(self.operand(t.value))


class CEntryGen:
    """The body of a C entry (phase 6a, decisions D-333..D-336): rebuild the
    Charmi arguments from the C ones (``ModuleGen.c_sig``), call the
    function with the Charmi convention, and hand the result back the C
    way.  With `@recursive` functions in the program it first sets the
    thread's stack limit when it is still 0 (a thread Charmi did not
    start, ``ModuleGen.foreign_limit``)."""

    def __init__(self, m: ModuleGen, fn: cir.Function, w: ir.Function):
        self.m = m
        self.fn = fn
        self.w = w

    def run(self) -> None:
        m = self.m
        fn = self.fn
        w = self.w
        params: list[T.Type] = []
        for lid in fn.params:
            params.append(fn.locals[lid].ty)
        sig = m.c_sig(params, fn.ret, False)
        abi = sig.abi
        entry = w.append_basic_block("entry")
        b = ir.IRBuilder(entry)
        if m.dbg is not None:
            sub = m.dbg.startup_subprogram(w, fn, w.linkage == "internal")
            b.debug_metadata = sub.entry_loc
        slots: list[ir.Value] = []
        for k0 in range(len(params) + 1):
            if k0 == 0:
                need = coerce_bytes(T.size_of(fn.ret), abi.ret) if not is_novalue(fn.ret) else 16
            else:
                need = coerce_bytes(T.size_of(params[k0 - 1]), abi.params[k0 - 1])
            s = b.alloca(ir.ArrayType(ir.IntType(8), need), name="c")
            s.align = 16
            slots.append(s)
        ret_tmp: ir.Value | None = None
        if by_pointer(fn.ret) and abi.ret.kind != "sret":
            ret_tmp = b.alloca(m.mem_type(fn.ret), name="ret")
        if m.has_recursive:
            limit = b.load(m.stack_limit(), typ=I64)
            set_bb = w.append_basic_block("foreign_thread")
            go = w.append_basic_block("call")
            b.cbranch(b.icmp_unsigned("==", limit, ir.Constant(I64, 0)), set_bb, go)
            b.position_at_end(set_bb)
            b.call(m.foreign_limit(), [])
            b.branch(go)
            b.position_at_end(go)
        k = 0
        sret_ptr: ir.Value | None = None
        if abi.ret.kind == "sret":
            sret_ptr = w.args[0]
            k = 1
        args: list[ir.Value] = []
        if by_pointer(fn.ret):
            if sret_ptr is not None:
                args.append(sret_ptr)
            else:
                assert ret_tmp is not None
                args.append(b.bitcast(ret_tmp, m.ptr_type))
        i = 0
        while i < len(params):
            p = params[i]
            a = abi.params[i]
            i += 1
            if a.kind == "ignore":
                continue
            if a.kind == "direct" and a.parts[0].kind == "mem":
                args.append(w.args[k])
                k += 1
                continue
            if a.kind == "byval" or a.kind == "ref":
                ptr = w.args[k]
                k += 1
            else:
                slot = slots[i]
                n = 0
                while n < len(a.parts):
                    llty = m.c_type(a.parts[n])
                    b.store(w.args[k], byte_ptr(b, slot, 8 * n, llty))
                    k += 1
                    n += 1
                ptr = slot
            if by_pointer(p):
                args.append(b.bitcast(ptr, m.ptr_type))
            else:
                args.append(b.load(byte_ptr(b, ptr, 0, m.mem_type(p)), typ=m.mem_type(p)))
        result = b.call(m.functions[fn], args)
        r = abi.ret
        if isinstance(fn.ret, T.NeverType):
            b.unreachable()
            return
        if r.kind == "ignore":
            b.ret_void()
            return
        if r.kind == "sret":
            assert sret_ptr is not None
            if not by_pointer(fn.ret):
                b.store(result, byte_ptr(b, sret_ptr, 0, m.mem_type(fn.ret)))
            b.ret_void()
            return
        if r.kind == "direct" and r.parts[0].kind == "mem":
            b.ret(result)
            return
        out = slots[0]
        if by_pointer(fn.ret):
            assert ret_tmp is not None
            out = ret_tmp
        else:
            b.store(result, byte_ptr(b, out, 0, m.mem_type(fn.ret)))
        if r.kind == "pair":
            lo = m.c_type(r.parts[0])
            hi = m.c_type(r.parts[1])
            st_ty = ir.LiteralStructType([lo, hi])
            v: ir.Value = ir.Constant(st_ty, None)
            v = b.insert_value(v, b.load(byte_ptr(b, out, 0, lo), typ=lo), 0)
            v = b.insert_value(v, b.load(byte_ptr(b, out, 8, hi), typ=hi), 1)
            b.ret(v)
            return
        llty = m.c_type(r.parts[0])
        b.ret(b.load(byte_ptr(b, out, 0, llty), typ=llty))


def byte_ptr(b: ir.IRBuilder, base: ir.Value, off: int, llty: ir.Type) -> ir.Value:
    """``base + off`` bytes as a pointer to ``llty`` (llvmlite types allocas)."""
    p = base
    if not p.type.is_opaque:
        p = b.bitcast(p, ir.PointerType(ir.IntType(8)))
    if off != 0:
        p = b.gep(p, [ir.Constant(I64, off)])
    if p.type.is_opaque:
        return p
    if isinstance(llty, ir.PointerType):
        # A slot holding a pointer is addressed as `i8**` (see
        # ``FunctionGen.typed_ptr``).
        return b.bitcast(p, ir.PointerType(ir.PointerType(ir.IntType(8))))
    return b.bitcast(p, ir.PointerType(llty))


class LocatedUnreachable(ir.Unreachable):
    """An ``unreachable`` terminator that prints its metadata: llvmlite's
    ``Unreachable.descr`` leaves out the ``!dbg`` location the builder
    attached, and D-098 puts one on every instruction (decisions D-099).
    The LLVM-C API the self-hosted compiler uses has no such gap."""

    def descr(self, buf: list[str]) -> None:
        buf.append("unreachable" + self._stringify_metadata(leading_comma=True) + "\n")


def block_calls_never(fn: cir.Function, block: cir.BasicBlock) -> bool:
    for inst in block.insts:
        if isinstance(inst, cir.Call) and isinstance(cir.call_ret(fn, inst), T.NeverType):
            return True
    return False


# ---------------------------------------------------------------------------
# Public API


def emitted_program(prog: cir.Program) -> cir.Program:
    """What codegen emits of ``prog`` (phase 4i, decisions D-207): the
    functions and function tables reachable at run time
    (``Function.reachable`` / ``VTable.reachable``, set by the call graph;
    True for a program the call graph never saw), so the binary holds no
    code nothing can run -- in particular no recursion only comptime code
    calls.  The other CIR checkers still checked every function."""
    functions: list[cir.Function] = []
    for fn in prog.functions:
        # A `@target_features` function of another architecture is checked
        # but never emitted (phase 5.3, D-325).
        if fn.reachable and not fn.foreign_target:
            functions.append(fn)
    vtables: list[cir.VTable] = []
    for vt in prog.vtables:
        if vt.reachable:
            vtables.append(vt)
    if len(functions) == len(prog.functions) and len(vtables) == len(prog.vtables):
        return prog
    return cir.Program(functions=functions, externs=prog.externs, structs=prog.structs,
                       link_libs=prog.link_libs, enums=prog.enums, prechecks=prog.prechecks, vtables=vtables,
                       test_main=prog.test_main, test_count=prog.test_count)


def generate(prog: cir.Program, opts: Options) -> str:
    """LLVM IR text for ``prog`` (unoptimized; allocas for every local):
    its functions reachable at run time (``emitted_program``)."""
    tm = create_target_machine(opts)
    gen = ModuleGen(emitted_program(prog), opts, tm.triple, str(tm.target_data))
    return gen.run()


def parse_and_verify(ir_text: str, context: "llvm.ContextRef | None" = None) -> "llvm.ModuleRef":
    """``context``: the LLVM context to parse into (None: LLVM's global one,
    where an identified struct type named like one parsed before is renamed
    with a `.N` suffix)."""
    init_llvm(False)
    try:
        mod = llvm.parse_assembly(ir_text, context)
    except RuntimeError as exc:
        raise CodegenError(f"LLVM rejected the generated IR: {exc}")
    try:
        mod.verify()
    except RuntimeError as exc:
        raise CodegenError(f"LLVM IR verification failed: {exc}")
    return mod


def optimize(mod: "llvm.ModuleRef", tm: "llvm.TargetMachine", opt_level: object, debug: bool = False) -> None:
    """-O0: SROA only (it performs mem2reg promotion of the locals' allocas),
    or no pass at all with ``debug`` (``-O0 -g``: every store keeps its
    instruction and so its line-table row, decisions D-099);
    -O1/-O2/-O3: LLVM's default per-module pipeline at that speed level;
    -Os: the -O2 pipeline on ``optsize`` functions with a smaller inlining
    threshold and no loop unrolling or SLP vectorization (decisions D-029,
    D-477)."""
    level = speed_level(opt_level)
    pto = llvm.create_pipeline_tuning_options(speed_level=level)
    if is_size_opt(opt_level):
        # The loop vectorizer stays on: LLVM-C's `default<O2>` pipeline text,
        # all the self-hosted compiler can run, forces it on (phase 8a,
        # decisions D-477; amends D-029).
        pto.inlining_threshold = 75
        pto.loop_unrolling = False
        pto.slp_vectorization = False
    pb = llvm.create_pass_builder(tm, pto)
    if level == 0:
        mpm = llvm.create_new_module_pass_manager()
        if not debug:
            mpm.add_sroa_pass()
    else:
        mpm = pb.getModulePassManager()
    mpm.run(mod, pb)


# LLVM's report of a frame (``FrameSizeAttributes``), as its default
# diagnostic handler prints it: "warning: <location>: stack frame size (N)
# exceeds limit (0) in function 'f'".
FRAME_SIZE_RE = re.compile(r"stack frame size \((\d+)\) exceeds limit \((\d+)\) in function '(.*)'")


def parse_frame_sizes(text: str, frames: dict[str, int]) -> str:
    """Collect the frame sizes LLVM reported in ``text`` into ``frames``
    (symbol -> bytes); returns the other lines of ``text``."""
    rest: list[str] = []
    for line in text.splitlines():
        m = FRAME_SIZE_RE.search(line)
        if m is not None and "warning" in line:
            name = m.group(3)
            size = int(m.group(1))
            if size > frames.get(name, 0):
                frames[name] = size
        elif line.strip() != "":
            rest.append(line)
    if len(rest) == 0:
        return ""
    return "\n".join(rest) + "\n"


def emit_capturing_stderr(tm: "llvm.TargetMachine", mod: "llvm.ModuleRef") -> tuple[bytes, str]:
    """``tm.emit_object(mod)`` with its standard error (file descriptor 2,
    where LLVM's default diagnostic handler prints) captured: the object and
    what LLVM printed (decisions D-130).  The emission runs in a child
    process (``os.fork``) whose descriptor 2 is a temporary file, so the
    compiler's own standard error is never redirected, and an LLVM fatal
    error -- ``report_fatal_error`` prints "LLVM ERROR: ..." and aborts, an
    error diagnostic exits -- ends only the child: the parent reports what
    it printed as a ``CodegenError`` (D002).  ``mod`` is unchanged in the
    parent.  llvmlite installs neither a diagnostic nor a fatal-error
    handler; the self-hosted compiler sets both through the LLVM-C API
    (``LLVMContextSetDiagnosticHandler``, ``LLVMInstallFatalErrorHandler``)
    and needs no child."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except (OSError, ValueError):
        pass
    err = tempfile.TemporaryFile()
    out = tempfile.TemporaryFile()
    try:
        pid = os.fork()
        if pid == 0:
            os._exit(emit_in_child(tm, mod, err.fileno(), out.fileno()))
        _pid, status = os.waitpid(pid, 0)
        err.seek(0)
        text = err.read().decode("utf-8", errors="replace")
        if os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0:
            out.seek(0)
            return out.read(), text
    finally:
        err.close()
        out.close()
    printed = parse_frame_sizes(text, {}).strip()
    if os.WIFEXITED(status) and os.WEXITSTATUS(status) == EMIT_FAILED:
        raise CodegenError(f"LLVM object emission failed: {printed}")
    if os.WIFSIGNALED(status):
        how = f"LLVM stopped with signal {os.WTERMSIG(status)} while emitting the object"
    else:
        how = f"LLVM stopped with exit status {os.WEXITSTATUS(status)} while emitting the object"
    if printed == "":
        raise CodegenError(how + " (it printed nothing)")
    raise CodegenError(how + ": " + printed)


# The child's exit status when `emit_object` raised (its message is on the
# captured standard error).
EMIT_FAILED = 3


def emit_in_child(tm: "llvm.TargetMachine", mod: "llvm.ModuleRef", err_fd: int, out_fd: int) -> int:
    """The child of ``emit_capturing_stderr``: emit with descriptor 2 on
    ``err_fd``, write the object to ``out_fd``; the exit status."""
    try:
        os.dup2(err_fd, 2)
        obj = tm.emit_object(mod)
        view = memoryview(obj)
        while len(view) > 0:
            n = os.write(out_fd, view)
            view = view[n:]
        return 0
    except RuntimeError as exc:
        try:
            os.write(2, ("\n" + str(exc) + "\n").encode("utf-8", errors="replace"))
        except OSError:
            pass
        return EMIT_FAILED
    except BaseException:
        return EMIT_FAILED + 1


def emit_object(ir_text: str, opts: Options, frames: dict[str, int] | None = None,
                leftover: list[str] | None = None) -> bytes:
    """Verify ``ir_text``, write it to ``opts.emit_llvm_path`` if set,
    optimize, and return an object file for the target triple.  The frame
    size of every function LLVM laid out a non-empty frame for goes into
    ``frames`` (symbol -> bytes; decisions D-130).  Anything else LLVM
    printed while emitting goes to ``leftover`` (the build cache keeps it
    with the object, phase 7c) or, without one, to standard error."""
    tm = create_target_machine(opts)
    # A fresh LLVM context per object: in the global one, a struct type named
    # like one an earlier compile of this process parsed would be renamed,
    # so the IR would depend on what the process compiled before (spec 8.6;
    # the language server compiles many programs, decisions D-147).
    context = llvm.create_context()
    mod = parse_and_verify(ir_text, context)
    try:
        return emit_parsed(mod, tm, opts, frames, leftover)
    finally:
        mod.close()  # before its context goes away


def write_ir_file(ir_text: str, opts: Options) -> None:
    """What ``emit_object`` writes to ``opts.emit_llvm_path`` (the verified,
    unoptimized module), without making an object: the build cache's
    hit (phase 7c)."""
    if not opts.emit_llvm_path:
        return
    tm = create_target_machine(opts)
    context = llvm.create_context()
    mod = parse_and_verify(ir_text, context)
    try:
        mod.triple = tm.triple
        mod.data_layout = str(tm.target_data)
        write_module_text(mod, opts)
    finally:
        mod.close()


def write_module_text(mod: "llvm.ModuleRef", opts: Options) -> None:
    if opts.emit_llvm_path:
        try:
            with open(opts.emit_llvm_path, "w", encoding="utf-8") as f:
                f.write(str(mod))
        except OSError as exc:
            raise CodegenError(f"cannot write `{opts.emit_llvm_path}`: {exc}")


def emit_parsed(mod: "llvm.ModuleRef", tm: "llvm.TargetMachine", opts: Options,
                frames: dict[str, int] | None, leftover: list[str] | None = None) -> bytes:
    mod.triple = tm.triple
    mod.data_layout = str(tm.target_data)
    write_module_text(mod, opts)
    optimize(mod, tm, opts.opt_level, opts.debug)
    try:
        mod.verify()
    except RuntimeError as exc:
        raise CodegenError(f"LLVM IR verification failed after optimization: {exc}")
    sizes: dict[str, int] = {}
    obj, text = emit_capturing_stderr(tm, mod)
    rest = parse_frame_sizes(text, sizes)
    if rest != "":
        if leftover is not None:
            leftover.append(rest)
        else:
            sys.stderr.write(rest)  # anything else LLVM printed
            sys.stderr.flush()
    if frames is not None:
        for name in sizes:
            frames[name] = sizes[name]
    return obj


# -- the self-relocation entry of a static-PIE executable (phase 7f, D-501) --

# The entry symbol of a static-PIE executable (`-Wl,-e,...`): it applies the
# executable's own relocations and then jumps to LLVM-libc's `_start` with
# the kernel's stack untouched.  No `:` in the name (it goes through
# `-Wl,-e,NAME` to GNU ld and zig's ld.lld).
RSTART_SYMBOL = "__charmi_rstart"
# `R_X86_64_RELATIVE` and `R_AARCH64_RELATIVE`.
RELATIVE_TYPE = {"x86_64": 8, "aarch64": 1027}
# The status and the line of a relocation the entry cannot apply (the
# post-link check, staticlink.check_static_pie, refuses such an executable
# first; this is the run-time backstop).
RSTART_FAILED = 127
RSTART_MESSAGE = "charmi: cannot start: the static-pie executable has a relocation other than RELATIVE\n"
# `fail(msg, len)`: write(2, msg, len); exit_group(127) -- raw system calls
# as machine code in the text section (llvmlite assembles inline assembly for
# the host only, D-391), register-only, so it needs no relocation.
RSTART_FAIL_X86_64 = bytes.fromhex(
    "4889f24889febf02000000b8010000000f05bf7f000000b8e70000000f050f0b")
RSTART_FAIL_AARCH64 = bytes.fromhex(
    "e20301aae10300aa400080d2080880d2010000d4e00f80d2c80b80d2010000d4000020d4")


def self_relocation_ir(triple: str) -> str:
    """The LLVM IR of the self-relocation entry for ``triple`` (D-501).

    ``charmi:self_relocate`` walks ``_DYNAMIC`` for ``DT_RELA``/``DT_RELASZ``
    (7, 8) and ``DT_RELR``/``DT_RELRSZ`` (36, 35), applies every
    ``R_*_RELATIVE`` (``*(base + off) = base + addend``) and every RELR
    entry (an even word is an address, an odd one a 63-bit bitmap of the
    words after it), skips ``R_*_NONE`` and stops at any other type with
    ``RSTART_MESSAGE`` and status ``RSTART_FAILED``.  ``base`` is the
    address of ``__ehdr_start`` (the first ``PT_LOAD`` is at virtual
    address 0 in a PIE).  Both symbols are hidden and NOT weak: a weak one
    is read through the GOT, itself not yet relocated (measured crash).  It
    makes no call, uses no thread-local (the thread pointer is not set yet)
    and no stack protector.  ``__charmi_rstart`` (``stackrealign`` on x86-64:
    the ELF entry has ``rsp`` 16-aligned and no return address) calls it and
    then tail-calls ``_start``, which finds ``argc`` where the kernel put it."""
    arch = targets.parse_triple(triple).arch
    rel = RELATIVE_TYPE[arch]
    code = RSTART_FAIL_AARCH64 if arch == "aarch64" else RSTART_FAIL_X86_64
    msg = RSTART_MESSAGE.encode("ascii")

    def bytes_ir(data: bytes) -> str:
        return "".join("\\%02X" % c for c in data)

    realign = ' "stackrealign"' if arch == "x86_64" else ""
    return f'''target triple = "{targets.llvm_triple(triple)}"

@__ehdr_start = external hidden global [0 x i8]
@_DYNAMIC = external hidden global [0 x i64]
@"charmi:rstart_message" = private unnamed_addr constant [{len(msg)} x i8] c"{bytes_ir(msg)}", align 1
@"charmi:rstart_fail" = internal constant [{len(code)} x i8] c"{bytes_ir(code)}", section ".text", align 16

declare void @_start()

define internal void @"charmi:self_relocate"() noinline nounwind "no-builtins" "no-stack-protector" {{
entry:
  %base = ptrtoint ptr @__ehdr_start to i64
  %rela = alloca i64
  %relasz = alloca i64
  %relr = alloca i64
  %relrsz = alloca i64
  %dyn = alloca ptr
  %cur = alloca i64
  %where = alloca i64
  %bits = alloca i64
  %w = alloca i64
  store i64 0, ptr %rela
  store i64 0, ptr %relasz
  store i64 0, ptr %relr
  store i64 0, ptr %relrsz
  store ptr @_DYNAMIC, ptr %dyn
  br label %dyn_loop
dyn_loop:
  %p = load ptr, ptr %dyn
  %tag = load i64, ptr %p
  %dyn_end = icmp eq i64 %tag, 0
  br i1 %dyn_end, label %rela_start, label %dyn_body
dyn_body:
  %vp = getelementptr i64, ptr %p, i64 1
  %val = load i64, ptr %vp
  %t7 = icmp eq i64 %tag, 7
  %o7 = load i64, ptr %rela
  %n7 = select i1 %t7, i64 %val, i64 %o7
  store i64 %n7, ptr %rela
  %t8 = icmp eq i64 %tag, 8
  %o8 = load i64, ptr %relasz
  %n8 = select i1 %t8, i64 %val, i64 %o8
  store i64 %n8, ptr %relasz
  %t36 = icmp eq i64 %tag, 36
  %o36 = load i64, ptr %relr
  %n36 = select i1 %t36, i64 %val, i64 %o36
  store i64 %n36, ptr %relr
  %t35 = icmp eq i64 %tag, 35
  %o35 = load i64, ptr %relrsz
  %n35 = select i1 %t35, i64 %val, i64 %o35
  store i64 %n35, ptr %relrsz
  %np = getelementptr i64, ptr %p, i64 2
  store ptr %np, ptr %dyn
  br label %dyn_loop
rela_start:
  %ra = load i64, ptr %rela
  %rs = load i64, ptr %relasz
  %has_rela = icmp ne i64 %ra, 0
  %rs2 = select i1 %has_rela, i64 %rs, i64 0
  %rstart = add i64 %base, %ra
  %rend = add i64 %rstart, %rs2
  store i64 %rstart, ptr %cur
  br label %rela_loop
rela_loop:
  %c = load i64, ptr %cur
  %more = icmp ult i64 %c, %rend
  br i1 %more, label %rela_body, label %relr_start
rela_body:
  %cp = inttoptr i64 %c to ptr
  %off = load i64, ptr %cp
  %ip = getelementptr i8, ptr %cp, i64 8
  %info = load i64, ptr %ip
  %ap = getelementptr i8, ptr %cp, i64 16
  %addend = load i64, ptr %ap
  %type = and i64 %info, 4294967295
  %is_rel = icmp eq i64 %type, {rel}
  br i1 %is_rel, label %rela_apply, label %rela_other
rela_apply:
  %target = add i64 %base, %off
  %tp = inttoptr i64 %target to ptr
  %value = add i64 %base, %addend
  store volatile i64 %value, ptr %tp
  br label %rela_next
rela_other:
  %is_none = icmp eq i64 %type, 0
  br i1 %is_none, label %rela_next, label %bad
rela_next:
  %c2 = add i64 %c, 24
  store i64 %c2, ptr %cur
  br label %rela_loop
relr_start:
  %la = load i64, ptr %relr
  %ls = load i64, ptr %relrsz
  %has_relr = icmp ne i64 %la, 0
  %ls2 = select i1 %has_relr, i64 %ls, i64 0
  %lstart = add i64 %base, %la
  %lend = add i64 %lstart, %ls2
  store i64 %lstart, ptr %cur
  store i64 0, ptr %where
  br label %relr_loop
relr_loop:
  %e = load i64, ptr %cur
  %emore = icmp ult i64 %e, %lend
  br i1 %emore, label %relr_body, label %done
relr_body:
  %ep = inttoptr i64 %e to ptr
  %entry_word = load i64, ptr %ep
  %odd = and i64 %entry_word, 1
  %is_addr = icmp eq i64 %odd, 0
  br i1 %is_addr, label %relr_addr, label %relr_bitmap
relr_addr:
  %at = add i64 %base, %entry_word
  %atp = inttoptr i64 %at to ptr
  %old = load i64, ptr %atp
  %new = add i64 %old, %base
  store volatile i64 %new, ptr %atp
  %after = add i64 %at, 8
  store i64 %after, ptr %where
  br label %relr_next
relr_bitmap:
  %b0 = lshr i64 %entry_word, 1
  store i64 %b0, ptr %bits
  %w0 = load i64, ptr %where
  store i64 %w0, ptr %w
  br label %bit_loop
bit_loop:
  %bv = load i64, ptr %bits
  %bany = icmp ne i64 %bv, 0
  br i1 %bany, label %bit_body, label %bit_done
bit_body:
  %bl = and i64 %bv, 1
  %bset = icmp ne i64 %bl, 0
  %wv = load i64, ptr %w
  br i1 %bset, label %bit_apply, label %bit_next
bit_apply:
  %wp = inttoptr i64 %wv to ptr
  %bo = load i64, ptr %wp
  %bn = add i64 %bo, %base
  store volatile i64 %bn, ptr %wp
  br label %bit_next
bit_next:
  %bv2 = lshr i64 %bv, 1
  store i64 %bv2, ptr %bits
  %wv2 = add i64 %wv, 8
  store i64 %wv2, ptr %w
  br label %bit_loop
bit_done:
  %wd = load i64, ptr %where
  %wd2 = add i64 %wd, 504
  store i64 %wd2, ptr %where
  br label %relr_next
relr_next:
  %e2 = add i64 %e, 8
  store i64 %e2, ptr %cur
  br label %relr_loop
bad:
  call void @"charmi:rstart_fail"(ptr @"charmi:rstart_message", i64 {len(msg)})
  unreachable
done:
  ret void
}}

define void @{RSTART_SYMBOL}() nounwind{realign} {{
entry:
  call void @"charmi:self_relocate"()
  musttail call void @_start()
  ret void
}}
'''


def self_relocation_object(triple: str) -> bytes:
    """The object of the self-relocation entry for ``triple``
    (``self_relocation_ir``): position-independent, the same bytes for the
    same compiler and triple (spec 8.6)."""
    init_llvm(targets.llvm_triple(triple) != host_triple())
    target = llvm.Target.from_triple(targets.llvm_triple(triple))
    tm = target.create_target_machine(cpu="", features="", opt=2, reloc="pic", codemodel="default")
    context = llvm.create_context()
    mod = llvm.parse_assembly(self_relocation_ir(triple), context)
    try:
        mod.verify()
        return tm.emit_object(mod)
    finally:
        mod.close()
