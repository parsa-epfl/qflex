export PYTHONPATH := $(PWD):$(PYTHONPATH)


serve-docs:
	mkdocs serve -a 0.0.0.0:8888

build-docs:
	mkdocs build --clean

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
	pip install -r requirements.docs.txt && \
	pip install uv && \
	uv tool install bump-my-version

flexus-config:
	conan profile detect --force


build-kraken:
	python3 build-multiple-kraken_vanilla.py && \
	rm -rf ./kraken_out&& \
	mkdir -p ./kraken_out && \
	cp -r out/lib/Release/* ./kraken_out && \
	rm -rf out

flexus-build:
ifndef MODE
	$(error MODE is not set. Usage: make flexus-config MODE=debug|release)
endif
	conan build flexus -pr flexus/target/_profile/${MODE} --name=knottykraken -of ./out -b missing && \
	conan build flexus -pr flexus/target/_profile/${MODE} --name=semikraken -of ./out -b missing && \
	conan build flexus -pr flexus/target/_profile/${MODE} --name=phantomkraken -of ./out -b missing && \
	conan export-pkg flexus -pr flexus/target/_profile/${MODE} --name=knottykraken -of ./out && \
	conan export-pkg flexus -pr flexus/target/_profile/${MODE} --name=semikraken -of ./out && \
	conan export-pkg flexus -pr flexus/target/_profile/${MODE} --name=phantomkraken -of ./out && \
	make build-kraken

flexus-clean-build:
ifndef MODE
	$(error MODE is not set. Usage: make flexus-config MODE=debug|release)
endif
	make flexus-build MODE=$(MODE) && \
	conan cache clean -v && \
	conan remove -c "*"

timing-qemu-config:
ifndef MODE
	$(error MODE is not set. Usage: make timing-qemu-build MODE=debug|release)
endif
	cd timing-qemu && \
	./configure --target-list=aarch64-softmmu       \
	--disable-docs                      \
	--enable-capstone                   \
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
	./configure --target-list=aarch64-softmmu --disable-gtk --enable-capstone && \
	cd ..

fw-qemu-build:
	cd fw-qemu && \
  	ninja -C build && \
	cd .. && \
	rm -rf fw-qemu-saved  && mkdir -p fw-qemu-saved && \
	cp -r fw-qemu/build fw-qemu-saved/build && \
	cp -r fw-qemu/pc-bios fw-qemu-saved/pc-bios && \
	mv fw-qemu-saved/build/pc-bios fw-qemu-saved/pc-bios
