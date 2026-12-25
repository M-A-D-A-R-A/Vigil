APP_NAME := vigil
GO_PACKAGES := ./cmd/... ./internal/... ./web/...
GO_ENV := GOCACHE=$(CURDIR)/.gocache GOMODCACHE=$(CURDIR)/.gomodcache GOPATH=$(CURDIR)/.gopath
UI_RUNNER := $(shell command -v bun >/dev/null 2>&1 && echo bun || echo npm)

.PHONY: run build test test-python test-typescript smoke ui-install ui-dev ui-build size size-release build-linux-arm64 seed-sample bench

run:
	@env $(GO_ENV) go run ./cmd/vigil

build:
	@mkdir -p bin
	@env $(GO_ENV) go build -o bin/$(APP_NAME) ./cmd/vigil

test:
	@env $(GO_ENV) go test $(GO_PACKAGES)

test-python:
	@PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$(CURDIR)/sdk/python/src python3 -m unittest discover -s sdk/python/tests

test-typescript:
	@PATH=$(CURDIR)/ui/node_modules/.bin:$$PATH npm_config_update_notifier=false npm test --prefix sdk/typescript

smoke: ui-build
	@env $(GO_ENV) go test -count=1 -tags smoke ./test/smoke

ui-install:
	cd ui && $(UI_RUNNER) install

ui-dev:
	cd ui && $(UI_RUNNER) run dev

ui-build:
	cd ui && $(UI_RUNNER) run build

size: ui-build
	@mkdir -p bin
	@env $(GO_ENV) go build -o bin/$(APP_NAME) ./cmd/vigil
	@GO_BYTES=$$(stat -f%z bin/$(APP_NAME)); \
	UI_BYTES=$$(find web/dist -type f ! -name '.gitkeep' -exec stat -f%z {} \; | awk '{sum += $$1} END {print sum + 0}'); \
	TOTAL_BYTES=$$((GO_BYTES + UI_BYTES)); \
	GO_HUMAN=$$(ls -lh bin/$(APP_NAME) | awk '{print $$5}'); \
	UI_HUMAN=$$(du -sh web/dist | awk '{print $$1}'); \
	TOTAL_HUMAN=$$(awk 'BEGIN { printf "%.2f MB", '"$$TOTAL_BYTES"' / 1024 / 1024 }'); \
	printf "Go binary: %s (%s bytes)\n" "$$GO_HUMAN" "$$GO_BYTES"; \
	printf "UI bundle: %s (%s bytes)\n" "$$UI_HUMAN" "$$UI_BYTES"; \
	printf "Combined:  %s (%s bytes)\n" "$$TOTAL_HUMAN" "$$TOTAL_BYTES"

size-release: ui-build
	@mkdir -p bin
	@env $(GO_ENV) go build -ldflags="-s -w" -o bin/$(APP_NAME)-release ./cmd/vigil
	@GO_BYTES=$$(stat -f%z bin/$(APP_NAME)-release); \
	UI_BYTES=$$(find web/dist -type f ! -name '.gitkeep' -exec stat -f%z {} \; | awk '{sum += $$1} END {print sum + 0}'); \
	TOTAL_BYTES=$$((GO_BYTES + UI_BYTES)); \
	GO_HUMAN=$$(ls -lh bin/$(APP_NAME)-release | awk '{print $$5}'); \
	UI_HUMAN=$$(du -sh web/dist | awk '{print $$1}'); \
	TOTAL_HUMAN=$$(awk 'BEGIN { printf "%.2f MB", '"$$TOTAL_BYTES"' / 1024 / 1024 }'); \
	printf "Go release binary: %s (%s bytes)\n" "$$GO_HUMAN" "$$GO_BYTES"; \
	printf "UI bundle:         %s (%s bytes)\n" "$$UI_HUMAN" "$$UI_BYTES"; \
	printf "Combined release:  %s (%s bytes)\n" "$$TOTAL_HUMAN" "$$TOTAL_BYTES"

build-linux-arm64:
	@mkdir -p bin
	@env $(GO_ENV) GOOS=linux GOARCH=arm64 go build -ldflags="-s -w" -o bin/$(APP_NAME)-linux-arm64 ./cmd/vigil
	@ls -lh bin/$(APP_NAME)-linux-arm64

seed-sample:
	@env $(GO_ENV) go run ./cmd/vigil-seed $(ARGS) $(if $(ADDR),-addr $(ADDR),) $(if $(PROJECT_ID),-project-id $(PROJECT_ID),) $(if $(PROJECT_NAME),-project-name $(PROJECT_NAME),) $(if $(INGEST_KEY),-ingest-key $(INGEST_KEY),)

bench:
	@env $(GO_ENV) go run ./cmd/vigil-bench $(ARGS)

# Isolated comparison lab. No existing Vigil or demo database is reused.
LAB := benchmarks/work
LAB_PY := benchmarks/.venv/bin/python
CAPTURE ?= $(LAB)/capture
REPORT_FILES ?= $(LAB)/review.jsonl
.PHONY: lab-setup lab-build lab-capture lab-smoke lab-review lab-scale lab-full lab-recovery lab-soak lab-incident lab-report lab-test lab-preview

lab-setup:
	python3 -m venv benchmarks/.venv
	$(LAB_PY) -m pip install -r benchmarks/requirements.txt
	$(LAB_PY) -m playwright install chromium --only-shell

lab-build: build
	@env $(GO_ENV) go build -o bin/replay ./benchmarks

lab-capture:
	@test -n "$(DEMO)" || (echo 'Set DEMO to the OTel demo checkout'; exit 1)
	$(LAB_PY) benchmarks/capture.py "$(DEMO)" "$(CAPTURE)"

lab-smoke lab-review lab-full lab-recovery lab-scale lab-soak: lab-build
	$(LAB_PY) benchmarks/lab.py $(@:lab-%=%) "$(CAPTURE)" "$(LAB)/$(@:lab-%=%).jsonl"

lab-incident: lab-build
	$(LAB_PY) benchmarks/investigate.py "$(CAPTURE)"

lab-report:
	$(LAB_PY) benchmarks/report.py $(REPORT_FILES)

lab-test:
	@env $(GO_ENV) go test ./benchmarks
	$(LAB_PY) -m unittest discover -s benchmarks

lab-preview:
	python3 -m http.server 8099 --bind 127.0.0.1 --directory site
