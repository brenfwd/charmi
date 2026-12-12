## Generators

`project.read_generators` reads `[[build.generate]]` into `Manifest.generators` (`Generator`, its globs in
`generator_inputs`).  `generate.run_all` is called by `driver.stage_project` after the features resolve: per
generator `run_one` expands the input globs (`csources.expand`, shared with C sources), makes the key (`gen`
namespace: name, module, quota, input hashes), asks `from_cache` (entry = outputs + the files the run read, each
hashed), else `run_child`: it writes `target/gen/NAME/_run.charmi` (`runner_text`: the inputs as `@embed_file`s,
`generate` called in a `comptime` block), runs `env -i ... charmc check --no-cache --emit-deps` on it with
`CHARMI_GEN_OUT` / `_NAME` / `_INPUTS` / `_STEPS` set, reads the outputs the child wrote and the deps list, and
`restore` writes the outputs under `target/gen/NAME/`; `project.add_generated_root` makes that directory a source
root (kind package).  Inside the child `cli` calls `generate.child_setup` (`Diagnostics.gen_inputs`, `gen_quota`)
before the compile and `generate.child_flush` after it; `ct.eval.allocator.ev_gen_write` (the intrinsic
`build.gen_write` of std/build/gen.charmi) appends to `Diagnostics.gen_outputs`; `sema.embed_check` (`gen_read`, `gen_fetched`, `gen_may_embed_dir`)
refuses any other file; `sema.fnbody.run_comptime` applies `gen_quota`.  In the child (`CHARMI_GEN_NAME` set)
`run_all` only adds the roots of the generators before it.
