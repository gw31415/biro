PREFIX ?= /usr/local
BLOOD ?= blood
PYTHON ?= python3
BUILD_FLAGS ?= --release
LIB := build/cache/libbiro_tokens.a
BIN := build/bin/biro
DATA := build/share/biro
PROFILE := kakehashi.toml
QUERY := queries/diff/injections.scm

.PHONY: all check test integration bench install
all: $(BIN) $(DATA)/$(PROFILE) $(DATA)/$(QUERY)

$(LIB): cache/build.py $(wildcard cache/*.rs cache/*.h)
	$(PYTHON) -B cache/build.py

$(BIN): $(LIB) package.blood $(wildcard src/*.blood)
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
	$(PYTHON) -B verification/cache.py $(BIN)

bench: all
	$(PYTHON) -B verification/bench.py

install: all
	install -d "$(DESTDIR)$(PREFIX)/bin" "$(DESTDIR)$(PREFIX)/share/biro/queries/diff"
	install -m 755 $(BIN) "$(DESTDIR)$(PREFIX)/bin/biro"
	install -m 644 $(DATA)/$(PROFILE) "$(DESTDIR)$(PREFIX)/share/biro/$(PROFILE)"
	install -m 644 $(DATA)/$(QUERY) "$(DESTDIR)$(PREFIX)/share/biro/$(QUERY)"
