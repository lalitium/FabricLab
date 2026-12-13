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

Containerlab creates veth links between Docker network namespaces. The profile compiler allocates /31 transport links, /32 router loopbacks, and /30 host links. FRR installs IPv4 routes through Zebra. Hosts route to the private host pool through their access router. Management uses Docker exec, so containers have no management NIC or default route.

## Routing

OSPFv2 forms area 0 adjacencies on point-to-point leaf-spine links. Loopbacks and host-facing links advertise their prefixes passively. Equal link costs allow ECMP, and BFD is optional. Set `routing.protocol: ebgp` to select the original eBGP underlay used for EVPN and the published traffic-engineering benchmarks.

The hybrid profile uses OSPF inside the fabric and eBGP between a border spine and an isolated external router. Configure `routing.external` with a private IPv4 prefix, a border spine index, and two private ASNs. The border imports only that prefix, redistributes it into OSPF, and exports only the lab's /30 host subnets to the eBGP peer. Lab hosts use an explicit route to the external prefix. `fabric verify --all` checks both protocols and probes the external peer in both directions.

To exercise withdrawal, run `fabric fault inject --link spine-1:external-1 --type bgp-down`. Use `fabric fault restore --all` to reestablish the session.


[Containerlab networking](https://containerlab.dev/manual/network/) · [FRR OSPFv2](https://docs.frrouting.org/en/stable-10.3/ospfd.html) · [FRR BGP](https://docs.frrouting.org/en/stable-10.3/bgp.html) · [FRR EVPN](https://docs.frrouting.org/en/stable-10.3/evpn.html) · [nftables](https://netfilter.org/projects/nftables/manpage.html)
