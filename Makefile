PREFIX ?= /usr/local
BLOOD ?= blood
PYTHON ?= python3
BUILD_FLAGS ?= --release
BIN := build/bin/biro
DATA := build/share/biro
PROFILE := kakehashi.toml
QUERY := queries/diff/injections.scm

.PHONY: all check test integration bench install
all: $(BIN) $(DATA)/$(PROFILE) $(DATA)/$(QUERY)

$(BIN): package.blood $(wildcard src/*.blood)
	mkdir -p $(@D)
	$(BLOOD) build $(BUILD_FLAGS) -o $@

$(DATA)/%: runtime/%
	mkdir -p $(@D)
	install -m 644 $< $@

check:
	$(BLOOD) check
	$(BLOOD) lint

test: all
	$(BLOOD) test
	$(PYTHON) -B verification/cli.py

integration: all
	$(PYTHON) -B verification/cli.py --real

bench: all
	$(PYTHON) -B verification/bench.py

install: all
	install -d "$(DESTDIR)$(PREFIX)/bin" "$(DESTDIR)$(PREFIX)/share/biro/queries/diff"
	install -m 755 $(BIN) "$(DESTDIR)$(PREFIX)/bin/biro"
	install -m 644 $(DATA)/$(PROFILE) "$(DESTDIR)$(PREFIX)/share/biro/$(PROFILE)"
	install -m 644 $(DATA)/$(QUERY) "$(DESTDIR)$(PREFIX)/share/biro/$(QUERY)"

# Keep the portable build usable without a Rust toolchain. Stage a complete
# private installation separately so the stock transport stays testable.
HELPER := build/cache/biro-tokens
STAGE := $(CURDIR)/build/native
STOCK ?= $(shell command -v kakehashi)

.PHONY: native install-native test-native
$(HELPER): cache/build.py cache/native.rs $(wildcard cache/*.h)
	$(PYTHON) -B cache/build.py

install-native: install $(HELPER)
	install -d "$(DESTDIR)$(PREFIX)/share/biro/libexec"
	install -m 755 $(HELPER) "$(DESTDIR)$(PREFIX)/share/biro/libexec/biro-tokens"

native: all $(HELPER)
	$(MAKE) install-native DESTDIR= PREFIX="$(STAGE)"

test-native: native
	$(PYTHON) -B verification/cache.py $(HELPER) "$(STOCK)"
	$(PYTHON) -B verification/cli.py --real "$(STAGE)/bin/biro"
