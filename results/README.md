# Reference measurements

The development lab ran on one four-vCPU Linux host. The 14-node profile has two spines, four leaves, and two hosts per leaf. Fabric and access links are set to 100 Mb/s. Native ECMP uses Linux L4 hashing with profile seed 42.

## Skewed TCP workload

Ten repetitions for each policy produced 40 trials. The summary excludes 3 trials flagged for host pressure. The completion-time column is the median of each trial's mouse-flow p99.

| Policy | Valid trials | Mouse p99 (ms) | Goodput (Mb/s) |
| --- | ---: | ---: | ---: |
| ecmp | 10 | 327.0 | 187.0 |
| static | 9 | 283.9 | 126.4 |
| least | 10 | 221.9 | 95.9 |
| adaptive | 8 | 359.7 | 95.6 |

Calibration observed the chosen tuples on the first spine. The second uplink carried at least 8 MiB in 10 of ten native ECMP trials, based on the recorded leaf egress byte deltas. The observed workload therefore includes partial collisions. The sampled deltas and trial exclusions are available in the index.

[Chart](collision-summary.svg) · [CSV](collision-summary.csv) · [Trial index](collision-index.json) · [Raw TCP records](collision-flows.jsonl.gz) · [Run metadata](collision-metadata.json)

## Link failure

Three paired repetitions compared native ECMP with adaptive steering. UDP probes ran every 25 ms. Recovery is the first of five consecutive successful probes after injection.

| Policy | Valid trials | Recovery (ms) | Post-fault loss (%) |
| --- | ---: | ---: | ---: |
| ecmp | 3 | 167.8 | 3.0 |
| adaptive | 3 | 599.6 | 13.2 |

[Chart](failure-summary.svg) · [CSV](failure-summary.csv) · [Trial index](failure-index.json) · [Raw UDP probes](failure-probes.jsonl.gz) · [Run metadata](failure-metadata.json)

The [silent-loss BFD trace](silent-bfd.json) used the six-node BFD profile. Host pressure flagged this trial, so it is included as a trace only.

## Deployment checks

The 14-node profile passed all 56 ordered host probes. The 44- and 84-node profiles passed representative host probes, every expected adjacency, and the FIB next-hop checks for all remote host prefixes. The overlay suite passed same-tenant MTU checks and forced on-link cross-tenant isolation. See the [verification record](verification.json) and [reproduction instructions](../docs/experiments.md).
