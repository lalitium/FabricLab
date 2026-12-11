# Experiments

Create and deploy the 14-node development profile in a directory distinct from the smoke lab. The commands use a checkout with the FabricLab virtual environment and node image already built.

```sh
.venv/bin/fabric --lab-dir .fabric-dev create --config profiles/dev.yaml
sudo .venv/bin/fabric --lab-dir .fabric-dev deploy
sudo .venv/bin/fabric --lab-dir .fabric-dev verify --all
sudo .venv/bin/fabric --lab-dir .fabric-dev benchmark \
  --scenario experiments/scenarios/collision.yaml --seed 42 \
  --repetitions 10 --out runs/collision
sudo .venv/bin/fabric report --run runs/collision
```

Collision workloads run short TCP transfers and record the tuples observed on the same spine. Calibration finishes before the measured trial. Each repetition reuses the traffic plan across policies and shuffles policy order. Two sending and two receiving hosts keep the bottleneck in the fabric. Completion time runs from socket start through the receiver's acknowledgement of the entire payload. The run stores per-flow timing, interface samples, controller decisions, image identity, package versions, and host load. The report gives medians and interquartile ranges across trials. Trials with at least 90% aggregate CPU busy or any increase in softnet drops are flagged and excluded from the chart.

Other patterns include uniform pairs, elephant/mouse traffic, incast, all-to-all, and a changing traffic matrix. For a convergence run, replace the scenario with `experiments/scenarios/failure.yaml` and use `--policies ecmp adaptive`. Sequence-numbered UDP probes run every 25 ms. Recovery is the first of five consecutive replies to probes sent after injection. FIB withdrawal is sampled separately at roughly 500 ms. Use `experiments/scenarios/silent.yaml` with the smoke and smoke-BFD profiles to compare forwarding loss while carrier remains up.

```sh
sudo .venv/bin/fabric --lab-dir .fabric-dev fault inject \
  --link leaf-1:spine-1 --type link-down
sudo .venv/bin/fabric --lab-dir .fabric-dev diagnose
sudo .venv/bin/fabric --lab-dir .fabric-dev fault restore --all
sudo .venv/bin/fabric --lab-dir .fabric-dev destroy
```

The diagnostic engine reports evidence for carrier loss, failed BGP adjacency, missing FIB paths, congestion, and probable blackholes. Overlapping symptoms can yield several findings. To see decisions as they happen, run `fabric controller start --policy adaptive` and inspect `decisions.jsonl` in the lab directory.

## Interpretation

These labs share one Linux kernel and scheduler. The dataplane, traffic generation, and collectors compete for CPU. The timings represent this lab and its configured links. An access link can cap goodput regardless of spine selection. Queue occupancy includes packets delayed by netem, and the probe interval limits recovery resolution.

See the [recorded results](../results/README.md) for the reference runs and raw measurements.
