# wasm

WebAssembly modules from Charmi, over [WAMR](https://github.com/bytecodealliance/wasm-micro-runtime) (the
interpreter and AOT runtime, built from the pinned release in `third_party/deps.toml` and linked statically).
Add it with `charmi add wasm` (`wasm = "toolchain"`).

The package has no public API yet: `pkg/wasm/src/wasm.charmi` holds smoke tests that drive the raw runtime (load,
instantiate, call an export, a trap that leaves the instance usable).  The bindings themselves are `std.wamr_raw`,
every function of WAMR's `wasm_export.h`, all `unsafe`.  They are usable today; a typed engine / instance layer
over them is not written.

The smallest working program loads a hand-written module with one export, `add`, and calls it.  `unsafe` needs
`allow_unsafe = ["main"]` under `[audit]` in `charmi.toml` (the `charmi new` default denies it):

```charmi
import std.wamr_raw as c

/// `(module (func (export "add") (param i32 i32) (result i32) local.get 0 local.get 1 i32.add))`
const ADD: [_]u8 = [
    0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00,          // magic, version 1
    0x01, 0x07, 0x01, 0x60, 0x02, 0x7f, 0x7f, 0x01, 0x7f,    // type 0: (i32, i32) -> i32
    0x03, 0x02, 0x01, 0x00,                                  // function 0 has type 0
    0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,    // export "add" = function 0
    0x0a, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01, 0x6a, 0x0b,    // body: a + b
]

const STACK: u32 = 65536
const ERROR_BYTES: u32 = 128

/// Loads `ADD`, calls its export and returns the sum, or `None` when WAMR refuses a step.
fn add(a: u32, b: u32) ?u32 {
    var bytes = ADD
    var err = [0u8] ** 128
    // SAFETY: `bytes` and `err` outlive the module; each handle is used only while it is live and released once.
    unsafe {
        if not c.wasm_runtime_init() { return None }
        let ep = @bit_cast(*mut i8, &mut err as *mut [128]u8)
        let module = c.wasm_runtime_load(bytes.ptr, bytes.len.truncate(u32), ep, ERROR_BYTES) ?? return None
        let args = c.InstantiationArgs { default_stack_size: STACK, host_managed_heap_size: 0, max_memory_pages: 1 }
        let inst = c.wasm_runtime_instantiate_ex(module, &args as *c.InstantiationArgs, ep, ERROR_BYTES) ?? return None
        let exec = c.wasm_runtime_create_exec_env(inst, STACK) ?? return None
        let f = c.wasm_runtime_lookup_function(inst, @bit_cast(*i8, "add\x00".ptr)) ?? return None
        var argv = [a, b]
        let ok = c.wasm_runtime_call_wasm(exec, f, 2, argv.ptr)
        c.wasm_runtime_destroy_exec_env(exec)
        c.wasm_runtime_deinstantiate(inst)
        c.wasm_runtime_unload(module)
        if ok { Some(argv[0]) } else { None }
    }
}

pub fn main(env: &Env) !void {
    env.stdout().println("40 + 2 = {:?}", add(40, 2))
}
```

`charmi run` prints `40 + 2 = Some(42)`.  WAMR keeps the module's bytes while it lives, so the buffer outlives the
module; a trap makes `wasm_runtime_call_wasm` return false, and `wasm_runtime_get_exception(inst)` has the message.
