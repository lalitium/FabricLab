FROM debian:trixie-20260824-slim@sha256:d7e12182ce18b85b93007c1dedf31f2d29e01ccf3182cc4017c709b6259bc132

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        conntrack=1:1.4.8-2 ethtool=1:6.14.2-1 frr=10.3-3+deb13u1 \
        iperf3=3.18-2+deb13u2 iproute2=6.15.0-1 iputils-ping=3:20240905-3 \
        nftables=1.1.3-1 procps=2:4.0.4-9 python3=3.13.5-1 \
        tcpdump=4.99.5-2 tini=0.19.0-3+b8 \
    && rm -rf /var/lib/apt/lists/*

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
