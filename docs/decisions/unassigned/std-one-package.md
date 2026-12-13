# The standard library is one package for `pub(package)`

Spec 7.6 says `pub(package)` is visible to every module in the same package directory.  The installed compiler
rejects a use from `a` of a `pub(package)` item of `a.b` in a user project, but accepts any use between two
modules of `std`, whatever their directories (`std.sys` uses items of `std.sys.linux`; probed with a copy of std
holding items in unrelated directories).  `sema.resolve.visible.same_package` mirrors it: every module whose path
starts with `std` is in one package.  The spec does not say so; it should name the rule.
