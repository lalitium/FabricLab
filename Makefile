PYTHON ?= python3
DOCKER ?= docker
IMAGE ?= fabriclab/node:0.1.0

.PHONY: image test integration demo
image:
	$(DOCKER) build -t $(IMAGE) -f images/Dockerfile images

test:
	$(PYTHON) -m unittest discover -s tests -v

integration:
	FABRIC_INTEGRATION=1 $(PYTHON) -m unittest discover -s tests -p 'test_integration.py' -v

demo:
	$(PYTHON) tools/demo.py

.PHONY: lint
lint:
	ruff check fabriclab tests tools
	ruff format --check fabriclab tests tools
