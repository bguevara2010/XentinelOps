.PHONY: bootstrap check

bootstrap:
	./scripts/bootstrap.sh

check:
	bash -n scripts/bootstrap.sh
	./scripts/bootstrap.sh --check
