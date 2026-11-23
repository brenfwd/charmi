## C sources and system libraries (phase 12h unit 1, D-2058..D-2065)

`project.read_c_key` reads `[build] c_sources | c_include | c_flags` into `Manifest` (`system_libs` was removed for static linking: `project.removed_system_libs` reports K0001) (`c_flag_ok` is the
checked flag list).  `csources.manifest_words` appends marker words (first byte 1) to a package's link arguments
(`driver.package_link_args_of`), only when the package has `c_sources`; the `build` entry stores and
replays them like any link argument.  `driver.stage_link` sees `csources.has_native`, makes a temp directory and calls
`csources.resolve`, which per package runs `pkg-config` (its `-I`/`-D` into the C flags, the rest into the link
words), expands the globs (`inside` refuses `..` and absolute paths), and per file `compile_one`: the key (`obj`
namespace, word `csrc`: path, sha256, flags, target, `-O`/`-g`, `buildstore.tool_words`), `from_cache` (re-hashes
the headers of the entry's `-MMD` list), else the compile (`driver.run_tool`) and `to_cache`.  `link_with` is the
old rest of `stage_link`, given the resolved words; `remove_made` deletes the temp files.


