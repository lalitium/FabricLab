# FabricLab

Run a virtual leaf-spine fabric with Linux containers, FRRouting, and real packet forwarding. Compare kernel ECMP with static hashing, least-utilized routing, and queue-aware steering of new flows.

## Quickstart

Use Linux with Python 3.11+, Docker Engine, and Containerlab 0.83.0.

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
sudo make image
.venv/bin/fabric create --config profiles/hybrid.yaml
sudo .venv/bin/fabric deploy
sudo .venv/bin/fabric verify --all
```

### Open a node shell

To use these examples, select `profiles/hybrid.yaml` in the `create` step. After deployment, run either command from the host. Type `exit` to return to the host.

```sh
sudo docker exec -it -e 'PS1=spine-1# ' clab-fabric-hybrid-spine-1 sh
sudo docker exec -it -e 'PS1=leaf-1# ' clab-fabric-hybrid-leaf-1 sh
```

Tear down the lab when you are finished.

```sh
sudo .venv/bin/fabric destroy
```

The development, integration, and benchmark profiles contain 14, 44, and 84 nodes. See the [architecture](docs/architecture.md), [experiment guide](docs/experiments.md), and [measured results](results/README.md).

Use `make test PYTHON=.venv/bin/python` for unit tests. Run the live suite or demo with `sudo make integration PYTHON=.venv/bin/python` or `sudo make demo PYTHON=.venv/bin/python`.
