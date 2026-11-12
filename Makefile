# Charmi: one-command setup.  `make help` lists the targets.
#
#   make            build the compiler (wasm route) and the VS Code extension
#   make install    link `charmi` and `charmc` into $(PREFIX)/bin, install the .vsix
#   make hello      create and run a hello-world project in scratch/hello

PREFIX     ?= $(HOME)/.local
ROUTE      ?= wasm            # wasm (fast, cached) or chain (the audit path)
VSCODE_DIR := editors/vscode
VSIX       := $(VSCODE_DIR)/charmi-0.1.0.vsix
BIN        := $(CURDIR)/build/bin

# Find LLVM 22 when CHARMI_LLVM_CONFIG is not set: llvm-config-22 or llvm-config on PATH (if it is 22.x),
# then Homebrew's llvm@22.
ifeq ($(origin CHARMI_LLVM_CONFIG), undefined)
  LLVM_CONFIG_FOUND := $(shell command -v llvm-config-22 2>/dev/null)
  ifeq ($(LLVM_CONFIG_FOUND),)
    ifneq ($(filter 22.%,$(shell llvm-config --version 2>/dev/null)),)
      LLVM_CONFIG_FOUND := $(shell command -v llvm-config)
    endif
  endif
  ifeq ($(LLVM_CONFIG_FOUND),)
    LLVM_CONFIG_FOUND := $(wildcard /opt/homebrew/opt/llvm@22/bin/llvm-config)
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

.PHONY: all help deps compiler wasi-sdk vscode install install-compiler install-vscode uninstall hello check test clean

all: compiler vscode ## Build the compiler and the VS Code extension

help: ## List the targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*## "}{printf "  \033[36m%-18s\033[0m %s\n",$$1,$$2}'

deps: ## Check prerequisites and sync Python deps
	@command -v uv >/dev/null || { echo "missing: uv (https://docs.astral.sh/uv/)"; exit 1; }
	@uv run python tools/llvm_config.py --version >/dev/null || { echo "missing: LLVM 22 (set CHARMI_LLVM_CONFIG)"; exit 1; }
	@command -v clang >/dev/null || command -v cc >/dev/null || { echo "missing: a C compiler"; exit 1; }
	uv sync

compiler: deps ## Bootstrap charmc from the checked-in seed (cached; ~12 min cold, ~2 min warm)
	uv run python $(BUILD_SCRIPT)
	@$(BIN)/charmi --version

wasi-sdk: ## Install the WASI SDK the extension's bundled server links with (~190 MB, once)
	@if [ -n "$$CHARMI_WASI_SDK" ] || [ -x $(HOME)/.cache/charmc/wasi-sdk/bin/clang ]; then \
		echo "wasi-sdk: present"; else uv run python tools/wasi_sdk.py; fi

vscode: wasi-sdk ## Build the VS Code extension (.vsix); needs bun
	@command -v bun >/dev/null || { echo "missing: bun (https://bun.sh)"; exit 1; }
	cd $(VSCODE_DIR) && bun install && bun run package

install: install-compiler install-vscode ## Install charmi on PATH and the VS Code extension

install-compiler: compiler ## Link charmi/charmc into $(PREFIX)/bin (std is found through the checkout)
	mkdir -p $(PREFIX)/bin
	ln -sf $(BIN)/charmi $(PREFIX)/bin/charmi
	ln -sf $(BIN)/charmc $(PREFIX)/bin/charmc
	@echo "installed: $(PREFIX)/bin/charmi -> $$(readlink $(BIN)/charmi)"
	@case ":$$PATH:" in *":$(PREFIX)/bin:"*) ;; *) echo "note: add $(PREFIX)/bin to your PATH";; esac

install-vscode: vscode ## Install the .vsix into VS Code (needs `code` on PATH)
	code --install-extension $(VSIX) --force

uninstall: ## Remove the links from $(PREFIX)/bin
	rm -f $(PREFIX)/bin/charmi $(PREFIX)/bin/charmc

hello: ## Create and run a hello-world project in scratch/hello
	rm -rf scratch/hello
	cd scratch && $(BIN)/charmi new hello
	cd scratch/hello && $(BIN)/charmi run && $(BIN)/charmi test

check: ## Quick test tier (./ci.sh --quick, about a minute)
	./ci.sh --quick

test: ## The full test tier (~14 min)
	./ci.sh

clean: ## Remove local build outputs (the host-wide cache in ~/.cache/charmi-chain stays)
	rm -rf build/bin build/dev $(VSIX)
