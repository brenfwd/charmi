# Charmi: one-command setup.  `make help` lists the targets.
#
#   make            build the compiler (wasm route; cached)
#   make doctor     check required & optional tools, lld/wasmtime, memory slice, disk
#   make vscode     build the VS Code extension (.vsix; needs bun + wasi-sdk)
#   make install    build the vendored libraries (LLVM-libc, aws-lc, SQLite, libc++) and link `charmi`/`charmc` into $(PREFIX)/bin
#   make vendored   fetch and build the vendored libraries for this host (cached; `vendored-all`: every target)
#   make hello      create and run a hello-world project in scratch/hello

export PATH := $(HOME)/.local/bin:$(HOME)/.bun/bin:$(HOME)/.cargo/bin:$(PATH)

PREFIX     ?= $(HOME)/.local
ROUTE      ?= wasm            # wasm (fast, cached) or chain (the audit path)
VSCODE_DIR := editors/vscode
VSIX       := $(VSCODE_DIR)/charmi-0.1.0.vsix
BIN        := $(CURDIR)/build/bin
LINKED     := charmi charmc

# Find LLVM 22 when CHARMI_LLVM_CONFIG is not set: tools/llvm_config.py's pick (tools/llvm_static_build.py's
# entry first: charmc links its clang and lld archives, which no packaged LLVM ships), else llvm-config-22 or
# llvm-config on PATH (if it is 22.x), ~/.local/opt/llvm-22, then Homebrew's llvm@22.
ifeq ($(origin CHARMI_LLVM_CONFIG), undefined)
  LLVM_CONFIG_FOUND := $(shell python3 -I tools/llvm_config.py --config 2>/dev/null)
  ifeq ($(LLVM_CONFIG_FOUND),)
    LLVM_CONFIG_FOUND := $(shell command -v llvm-config-22 2>/dev/null)
  endif
  ifeq ($(LLVM_CONFIG_FOUND),)
    ifneq ($(filter 22.%,$(shell llvm-config --version 2>/dev/null)),)
      LLVM_CONFIG_FOUND := $(shell command -v llvm-config)
    endif
  endif
  ifeq ($(LLVM_CONFIG_FOUND),)
    LLVM_CONFIG_FOUND := $(wildcard $(HOME)/.local/opt/llvm-22/bin/llvm-config)
  endif
  ifeq ($(LLVM_CONFIG_FOUND),)
    LLVM_CONFIG_FOUND := $(wildcard /opt/homebrew/opt/llvm@22/bin/llvm-config)
  endif
  ifeq ($(LLVM_CONFIG_FOUND),)
    LLVM_CONFIG_FOUND := $(wildcard /usr/local/opt/llvm@22/bin/llvm-config)
  endif
  ifneq ($(LLVM_CONFIG_FOUND),)
    export CHARMI_LLVM_CONFIG := $(LLVM_CONFIG_FOUND)
  endif
endif

ifeq ($(strip $(ROUTE)),chain)
  BUILD_SCRIPT := tests/charmc/build.py
else
  BUILD_SCRIPT := tests/charmc/wasm_build.py
endif

.PHONY: all help doctor deps vendored vendored-all compiler wasi-sdk vscode install install-compiler link-compiler install-vscode uninstall hello check test clean

all: compiler ## Build the compiler (run `make vscode` for the VS Code extension)

help: ## List the targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*## "}{printf "  \033[36m%-18s\033[0m %s\n",$$1,$$2}'

doctor: ## Check toolchain, accelerators (lld, wasmtime), memory slice, and disk health
	@./x doctor

deps: ## Check prerequisites and sync Python deps
	@command -v uv >/dev/null || { echo "missing: uv (https://docs.astral.sh/uv/)"; exit 1; }
	@python3 -I tools/llvm_config.py --version >/dev/null || { echo "missing: LLVM 22 (set CHARMI_LLVM_CONFIG or run ./x doctor)"; exit 1; }
	@command -v clang >/dev/null || command -v cc >/dev/null || { echo "missing: a C compiler"; exit 1; }
	uv sync

compiler: deps ## Bootstrap charmc from the checked-in seed (cached; ~4 min cold with wasmtime, ~2 min warm)
	./x run -- uv run python $(BUILD_SCRIPT)
	@$(BIN)/charmi --version

# The vendored C libraries charmc links (third_party/deps.toml; tools/vendored.py): LLVM-libc for static Linux
# builds, aws-lc for std.awslc, SQLite for std.sqlite3, libc++/libc++abi/libunwind for C++ (a static charmc).  Cached under ~/.cache/charmi/deps and ~/.cache/charmc;
# a target already built is a no-op.  TARGETS: `host` (default), `all`, or a list such as
# "x86_64-linux aarch64-linux wasm32-wasi".
TARGETS ?= host

vendored: deps ## Fetch and build LLVM-libc, aws-lc, SQLite, libc++ and (host) charmc's static LLVM (TARGETS=host|all|"x86_64-linux wasm32-wasi ..."; cached)
	./x run -- uv run --group libcbuild python tools/vendored.py --targets "$(TARGETS)"

vendored-all: ## The vendored libraries for every target this host can build (Linux: both Linux arches + wasm32)
	@$(MAKE) --no-print-directory vendored TARGETS=all

wasi-sdk: ## Install the WASI SDK the extension's bundled server links with (~190 MB, once)
	@if [ -n "$$CHARMI_WASI_SDK" ] || [ -x $(HOME)/.cache/charmc/wasi-sdk/bin/clang ]; then \
		echo "wasi-sdk: present"; else uv run python tools/wasi_sdk.py; fi

vscode: wasi-sdk ## Build the VS Code extension (.vsix); needs bun
	@command -v bun >/dev/null || { echo "missing: bun (https://bun.sh)"; exit 1; }
	cd $(VSCODE_DIR) && bun install && bun run package

install: vendored install-compiler ## Build the vendored libraries, install charmi/charmc on PATH (run `make install-vscode` for the VS Code extension)

install-compiler: compiler ## Link charmi/charmc into $(PREFIX)/bin (std is found through the checkout)
	@$(MAKE) --no-print-directory link-compiler

# The links alone (no build).  A file there that is not a link is the user's: never replaced.
link-compiler:
	mkdir -p "$(PREFIX)/bin"
	@for n in $(LINKED); do \
		if [ -e "$(PREFIX)/bin/$$n" ] && [ ! -L "$(PREFIX)/bin/$$n" ]; then \
			echo "error: $(PREFIX)/bin/$$n is a file, not a link: not replacing it (move it away, or set PREFIX)"; exit 1; \
		fi; \
	done
	@for n in $(LINKED); do ln -sfn "$(BIN)/$$n" "$(PREFIX)/bin/$$n"; done
	@echo "installed: $(PREFIX)/bin/charmi -> $$(readlink "$(BIN)/charmi")"
	@case ":$$PATH:" in *":$(PREFIX)/bin:"*) ;; *) echo "note: add $(PREFIX)/bin to your PATH";; esac

install-vscode: vscode ## Install the .vsix into VS Code (skips with a note if `code` is not on PATH)
	@if command -v code >/dev/null 2>&1; then \
		code --install-extension $(VSIX) --force; \
	else \
		echo "note: VS Code CLI 'code' is not on PATH; install $(VSIX) manually via Extensions -> Install from VSIX"; \
	fi

uninstall: ## Remove the links from $(PREFIX)/bin (only links into this checkout)
	@for n in $(LINKED); do \
		if [ -L "$(PREFIX)/bin/$$n" ] && [ "$$(readlink "$(PREFIX)/bin/$$n")" = "$(BIN)/$$n" ]; then \
			rm -f "$(PREFIX)/bin/$$n" && echo "removed $(PREFIX)/bin/$$n"; \
		elif [ -e "$(PREFIX)/bin/$$n" ] || [ -L "$(PREFIX)/bin/$$n" ]; then \
			echo "kept $(PREFIX)/bin/$$n: not a link into this checkout"; \
		fi; \
	done

hello: ## Create and run a hello-world project in scratch/hello
	mkdir -p scratch && rm -rf scratch/hello
	cd scratch && $(BIN)/charmi new hello
	cd scratch/hello && $(BIN)/charmi run && $(BIN)/charmi test

check: ## Quick test tier (./x run -- ./ci.sh --quick, about a minute)
	./x run -- ./ci.sh --quick

test: ## The full test tier (~14 min)
	./x run -- ./ci.sh

clean: ## Remove local build outputs (the host-wide cache in ~/.cache/charmi-chain stays)
	rm -rf build/bin build/dev $(VSIX)
