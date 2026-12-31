PREFIX ?= /usr/local
BLOOD ?= blood
PYTHON ?= python3
BUILD_FLAGS ?= --release
LIB := build/cache/libbiro_tokens.a
BIN := build/bin/biro

.PHONY: all check test integration bench install
all: $(BIN)

$(LIB): cache/build.py cache/recovery.patch $(wildcard cache/*.rs cache/*.h)
	$(PYTHON) -B cache/build.py

$(BIN): $(LIB) package.blood $(wildcard src/*.blood)
	mkdir -p $(@D)
	$(BLOOD) build $(BUILD_FLAGS) -o $@

check:
	$(BLOOD) check
	$(BLOOD) lint

test: all
	$(BLOOD) test
	$(PYTHON) -B cache/build.py --test
	$(PYTHON) -B verification/cli.py

integration: all
	$(PYTHON) -B verification/cli.py --real
	$(PYTHON) -B verification/detection.py
	$(PYTHON) -B verification/injection.py
	$(PYTHON) -B verification/capture.py
	$(PYTHON) -B verification/asset_safety.py
	$(PYTHON) -B verification/toml.py
	$(PYTHON) -B verification/cache.py $(BIN)

bench: all
	$(PYTHON) -B verification/bench.py

install: all
	install -d "$(DESTDIR)$(PREFIX)/bin"
	install -m 755 $(BIN) "$(DESTDIR)$(PREFIX)/bin/biro"
