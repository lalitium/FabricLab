# FabricLab

Run a virtual leaf-spine fabric with Linux containers, FRRouting, and real packet forwarding. Compare kernel ECMP with static hashing, least-utilized routing, and queue-aware steering of new flows.

## Quickstart

Use Linux with Python 3.11+, Docker Engine, and Containerlab 0.83.0.

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
make image
.venv/bin/fabric create --config profiles/smoke.yaml
sudo .venv/bin/fabric deploy
sudo .venv/bin/fabric verify --all
sudo .venv/bin/fabric destroy
```

The development, integration, and benchmark profiles contain 14, 44, and 84 nodes. See the [architecture](docs/architecture.md), [experiment guide](docs/experiments.md), and [measured results](results/README.md).

Use `make test PYTHON=.venv/bin/python` for unit tests. Run the live suite or demo with `sudo make integration PYTHON=.venv/bin/python` or `sudo make demo PYTHON=.venv/bin/python`.
