RUNTIME := $(shell command -v podman || command -v docker)

IMAGE_NAME=prism6

.PHONY: runtime-check
runtime-check:
	@test -n "$(RUNTIME)" || (echo "Neither podman nor docker is installed" >&2; exit 1)

.PHONY: build
build: runtime-check
	${RUNTIME} build -f Containerfile -t ${IMAGE_NAME} .

.PHONY: push
push: runtime-check
	${RUNTIME} push ${IMAGE_NAME}

.PHONY: run
run: runtime-check
	${RUNTIME} run \
		--rm \
		-it \
		--network=host ${IMAGE_NAME}
