export PYTHONPATH := $(PWD):$(PYTHONPATH)
.PHONY: bxdb kraken kraken-one flexus-build
# bxdb tree the QEMUs are configured against (headers in c-test/, libbxdb.so in target/release/); the image build points it at /opt/qflex/bxdb.
BXDB ?= $(PWD)/bxdb


serve-docs:
	uv run --group docs mkdocs serve -a 0.0.0.0:8888

build-docs:
	uv run --group docs mkdocs build --clean

# Set QFLEX_RECOMPILE=1 to recompile timing-qemu + fw-qemu + flexus inside the
# qflex_test container before pytest runs (starts the container if needed).
# Useful when an iteration on submodule C source needs to reach real-run tests.
test:
ifeq ($(QFLEX_RECOMPILE),1)
	python -m tests.container_compiler --include-flexus
endif
	python -m pytest tests/ -v

# Same as `test` but with -s (don't capture stdout — see prints / dry-run output
# / the alpine ls output live) and longer tracebacks. Combine with QFLEX_REAL_RUN_TESTS=1
# to actually run the docker-based tests in tests/test_dev_container_smoke.py:
#     QFLEX_REAL_RUN_TESTS=1 make test-verbose
test-verbose:
	python -m pytest tests/ -v -s --tb=long

# Run one dry-run test (or file) by pytest nodeid:
#     make test-one TEST=tests/test_compare.py[::test_name]
test-one:
ifndef TEST
	$(error TEST is not set. Usage: make test-one TEST=tests/test_compare.py[::test_name])
endif
	python -m pytest -v --tb=long $(TEST)

# Run a single real-mode test (or file). Sets QFLEX_REAL_RUN_TESTS=1 so the
# real-run gate opens, then runs the pytest nodeid you pass via TEST=...
# Example:
#     make test-real-one TEST=tests/test_dev_image_contents.py
#     make test-real-one TEST=tests/test_dev_image_contents.py::test_iputils_ping_installed
test-real-one:
ifndef TEST
	$(error TEST is not set. Usage: make test-real-one TEST=tests/test_dev_image_contents.py[::test_name])
endif
	QFLEX_REAL_RUN_TESTS=1 python -m pytest -v -s --tb=long $(TEST)

# Recompile timing-qemu/ + fw-qemu/ inside a dedicated long-lived
# `qflex-test-iterate` container. Reuses the prebuilt -saved/ trees baked into
# the image, so only changed files recompile — much faster than rebuilding the
# whole docker image. Use during iteration on PDES / QEMU source.
test-iterate:
	python -m tests.container_compiler

bump-major:
	bump-my-version bump major --allow-dirty

bump-minor:
	bump-my-version bump minor --allow-dirty

bump-patch:
	bump-my-version bump patch --allow-dirty

install-dev-requirements:
	pip install -r requirements.txt && \
	pip install uv && \
	uv tool install bump-my-version

flexus-config:
	conan profile detect --force


# Memory controller counts the simulators are built for, covering 1 and 8 (1), 2 and 16 (2), 4 and 32 (4),
# 48 (6) and 64 (8) cores. Must match MEMORY_CONTROLLER_POSITIONS in commands/config.py.
KRAKEN_MEM_COUNTS ?= 1 2 4 6 8
KRAKEN_SIMS = knottykraken semikraken phantomkraken
# The controller count is a compile-time constant in the wiring; patch it for one build and restore the file.
KRAKEN_WIRING_PATTERN = (FLEXUS_INSTANTIATE_COMPONENT_ARRAY\( MemoryLoopback, theMemoryCfg, theMemory, FIXED, DIVIDE, )[0-9]+ \);

# Build one simulator for one memory-controller count into kraken_out/mem<MEM>/: make kraken-one SIM=knottykraken MEM=2 MODE=release
kraken-one:
ifndef MODE
	$(error MODE is not set. Usage: make kraken-one SIM=<sim> MEM=<n> MODE=debug|release)
endif
	wiring=flexus/target/$(SIM)/wiring.cpp; \
	if grep -qE '$(KRAKEN_WIRING_PATTERN)' $$wiring; then cp $$wiring $$wiring.orig; sed -i -E 's/$(KRAKEN_WIRING_PATTERN)/\1$(MEM) );/' $$wiring; fi; \
	conan build flexus -pr flexus/target/_profile/$(MODE) --name=$(SIM) -of ./out -b missing && \
	conan export-pkg flexus -pr flexus/target/_profile/$(MODE) --name=$(SIM) -of ./out; rc=$$?; \
	if [ -f $$wiring.orig ]; then mv $$wiring.orig $$wiring; fi; \
	[ $$rc -eq 0 ] && mkdir -p kraken_out/mem$(MEM) && cp out/lib/*/lib$(SIM).so kraken_out/mem$(MEM)/

# Build every simulator for every memory-controller count (qflex picks kraken_out/mem<N>/ by the experiment's core count).
kraken:
ifndef MODE
	$(error MODE is not set. Usage: make kraken MODE=debug|release)
endif
	rm -rf ./kraken_out && \
	for mem in $(KRAKEN_MEM_COUNTS); do for sim in $(KRAKEN_SIMS); do $(MAKE) kraken-one SIM=$$sim MEM=$$mem MODE=$(MODE) || exit 1; done; done && \
	rm -rf out

# Kept as the name the docs use; builds the per-memory-controller variants.
flexus-build: kraken

# bxdb: the Rust checkpoint database linked by both QEMUs (--with-bxdb) and the `bxdb` CLI qflex copies into experiments.
# The cdylib is re-linked with a SONAME so the QEMUs record `libbxdb.so` instead of its build path (resolved via ld.so.conf in the image).
bxdb:
	cargo build --manifest-path bxdb/Cargo.toml -p bxdb-core -p bxdb-util --release
	cargo rustc --manifest-path bxdb/Cargo.toml -p bxdb-core --lib --release --crate-type cdylib -- -C link-arg=-Wl,-soname,libbxdb.so

flexus-clean-build:
ifndef MODE
	$(error MODE is not set. Usage: make flexus-clean-build MODE=debug|release)
endif
	make flexus-build MODE=$(MODE) && \
	conan cache clean -v && \
	conan remove -c "*"

timing-qemu-config:
ifndef MODE
	$(error MODE is not set. Usage: make timing-qemu-config MODE=debug|release)
endif
	cd timing-qemu && \
	./configure --target-list=aarch64-softmmu       \
	--disable-docs                      \
	--enable-capstone                   \
	--enable-zstd                       \
	--disable-werror                    \
	--with-bxdb=$(BXDB)                 \
	--enable-slirp                      \
	--enable-libqflex                   \
	--enable-snapvm-external            \
	--disable-gtk                       \
	$(if $(filter debug,$(MODE)),--enable-debug) && \
	cd ..

	
# TODO this still has some config in it, move it to speed up building

timing-qemu-move-files:
	rm -rf ./timing-qemu-saved && \
	mkdir -p timing-qemu-saved && \
	cp -r ./timing-qemu/pc-bios ./timing-qemu-saved/pc-bios && \
	cp -r ./timing-qemu/build ./timing-qemu-saved/build



timing-qemu-ninja:
	cd timing-qemu && \
	ninja -C build && \
	cd .. && \
	make timing-qemu-move-files

# TODO check if it can be replaced with timing-qemu-ninja
timing-qemu-build:
	make -C timing-qemu -j && \
	make timing-qemu-move-files

fw-qemu-config:
	cd fw-qemu && \
	./configure --target-list=aarch64-softmmu --disable-gtk --enable-capstone --enable-zstd --disable-werror --with-bxdb=$(BXDB) && \
	cd ..

fw-qemu-build:
	cd fw-qemu && \
  	ninja -C build && \
	cd .. && \
	rm -rf fw-qemu-saved  && mkdir -p fw-qemu-saved && \
	cp -r fw-qemu/build fw-qemu-saved/build && \
	cp -r fw-qemu/pc-bios fw-qemu-saved/pc-bios && \
	mv fw-qemu-saved/build/pc-bios fw-qemu-saved/pc-bios
