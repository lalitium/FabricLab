# Architecture

```mermaid
flowchart TB
    C[Fabric controller] -. FIB and queue samples .-> L1[Leaf 1]
    C -. policy rules .-> L2[Leaf 2]
    H1[Host 1] --- L1
    L1 --- S1[Spine 1]
    L1 --- S2[Spine 2]
    S1 --- L2
    S2 --- L2
    L2 --- H2[Host 2]
```

Containerlab creates veth links between Docker network namespaces. The profile compiler allocates /31 transport links, /32 router loopbacks, and /30 host links. Spines share a private ASN and each leaf has a distinct private ASN. FRR exports approved prefixes and installs IPv4 routes through Zebra. The host route covers the private host pool via the access link. Management uses Docker exec, so the containers have no management NIC or default route.

## Traffic engineering

The node sampler reads Linux interface statistics and qdisc counters. Routing verification reads the kernel FIB and queries FRR for BGP and, when configured, BFD. A path is eligible when the source leaf and spine both have the expected next hop and all four fabric interfaces report carrier.

Adaptive scoring uses the maximum utilization, queue occupancy, and drop ratio across the two forward egress links. The three values are normalized to [0, 1]. The score is 0.65 × utilization + 0.25 × queue occupancy + 0.10 × drop ratio, with exponential smoothing (α = 0.35), minimum dwell of 2 s, and minimum score improvement of 0.08. The default cycle permits up to 64 voluntary changes. Withdrawals bypass dwell and the update limit. Active ICMP probes report RTT and loss separately.

nftables classifies access ingress to remote workload IPs. Linux conntrack tracks the IPv4 TCP or UDP tuple and stores its selected spine in the connection mark. Each leaf selects its outbound direction independently. Static mode hashes the addresses and ports. Least-utilized mode compares raw utilization. Established flows retain their marks until the path is invalid or conntrack state expires. Failed marks fall through to the main table. Expiring nftables entries stop steering when telemetry goes stale or the controller stops refreshing them. Per-spine routing tables contain only validated workload prefixes, so FRR owns the main table throughout.

## Overlay

The overlay profile adds separate host access links and one VLAN-aware Linux bridge per VNI. Leaves act as VTEPs. An eBGP EVPN address family carries Type 2 MAC and Type 3 membership routes, retaining the VTEP next hop through the spines. Import and export use an explicit route target per VNI. The 1550-byte underlay supports 1500-byte IP packets in the overlay. The overlay is L2-only. Routed tenant VRFs and L3VNIs are future work.

[Containerlab networking](https://containerlab.dev/manual/network/) · [FRR BGP](https://docs.frrouting.org/en/stable-10.3/bgp.html) · [FRR EVPN](https://docs.frrouting.org/en/stable-10.3/evpn.html) · [nftables](https://netfilter.org/projects/nftables/manpage.html)
