# FabricLab

Run a virtual leaf-spine fabric with Linux containers and FRRouting. OSPFv2 routes inside the fabric by default. Add an external eBGP peer at a border spine to exchange routes with the lab's simulated external network.

## Quickstart

Use Linux with Python 3.11+, Docker Engine, and Containerlab 0.83.0.

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
make image
.venv/bin/fabric create --config profiles/hybrid.yaml
sudo .venv/bin/fabric deploy
sudo .venv/bin/fabric verify --all
sudo .venv/bin/fabric routes --node spine-1
sudo .venv/bin/fabric destroy
```

The hybrid profile verifies internal ECMP and eBGP reachability in both directions. Use `profiles/smoke.yaml` for OSPF alone or `profiles/dev.yaml` to reproduce the eBGP underlay benchmarks. See the [architecture](docs/architecture.md) and [measured results](results/README.md).

Use `make test PYTHON=.venv/bin/python` for unit tests. Run the live suite or demo with `sudo make integration PYTHON=.venv/bin/python` or `sudo make demo PYTHON=.venv/bin/python`.
