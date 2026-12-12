## C sources and system libraries

`build.project.sections.read_c_key` reads `[build] c_sources | c_include | c_flags` into `Manifest`
(`system_libs` was removed for static linking: `removed_system_libs` reports K0001; `c_flag_ok` in
`build.project.tables` is the checked flag list).  `csources.manifest_words_for` appends marker words (first byte 1) to a
package's link arguments (`driver.package_link_args_for`), only when the package has `c_sources`; the `build` entry
stores and replays them like any link argument.  `driver.stage_link` sees `csources.has_native`, makes a temp
directory and calls `csources.resolve`, which per package expands the globs (`inside` refuses `..` and absolute
paths), and per file `compile_one`: the key
(`obj` namespace, word `csrc`: path, sha256, flags, target, `-O`/`-g`, `buildstore.tool_words`), `from_cache`
(re-hashes the headers of the entry's `-MMD` list), else the compile (`driver.run_tool`) and `to_cache`.  `link_with`
is the rest of `stage_link`, given the resolved words; `remove_made` deletes the temp files.
