# hello_pkg

A multi-module package: module paths come from directories, and `main` shows the import forms.

```
cd examples/packages/hello_pkg && charmi run
```

Read `src/main.charmi` first: its header lists the four import forms (a module, a module `as` another name, one `pub`
item, and `greet.*` for every module of a package).  `src/greet/polite.charmi` declares a `pub(package)` constant that
`src/greet/english.charmi` reads and `main` cannot.  `src/util/out.charmi` is a one-function package, imported by item.

It shows that a module's path mirrors its directory under `src`, that `package greet` groups the files of a directory
into one package, and that `pub(package)` is the visibility between them.
