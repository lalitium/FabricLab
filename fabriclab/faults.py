from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from time import monotonic

from .config import Shape
from .generate import link_seed, shape_command
from .runtime import LabError, Runtime, atomic_json, lock

LINK_FAULTS = (
    "link-down",
    "silent-drop",
    "rate",
    "latency",
    "loss",
    "bgp-down",
)
NODE_FAULTS = ("spine-down", "bgpd-stop", "agent-stop")
FAULT_TYPES = (*LINK_FAULTS, *NODE_FAULTS, "controller-pause")


@dataclass(frozen=True)
class Fault:
    id: str
    kind: str
    target: str
    resource: str
    timestamp: float
    shape: dict | None = None
    state: str = "pending"


class Faults:
    def __init__(self, rt: Runtime):
        self.runtime = rt
        self.graph = rt.graph
        self.journal = rt.directory / "faults.json"
        self.events = rt.directory / "fault-events.jsonl"
        self.guard = rt.directory / ".faults.lock"

    def list(self) -> list[Fault]:
        if not self.journal.exists():
            return []
        return [
            Fault(**event) for event in json.loads(self.journal.read_text())
        ]

    def _save(self, events: list[Fault]) -> None:
        atomic_json(self.journal, [asdict(event) for event in events])

    def _event(self, action: str, fault: Fault) -> None:
        with self.events.open("a") as out:
            out.write(
                json.dumps(
                    {
                        **asdict(fault),
                        "action": action,
                        "timestamp": monotonic(),
                    }
                )
                + "\n"
            )

    def _new(self, kind: str, target: str, value: float | None) -> Fault:
        if kind not in FAULT_TYPES:
            raise LabError(f"Unknown fault: {kind}")
        shape = None
        if kind in LINK_FAULTS:
            link = self.graph.links.get(target)
            if link is None:
                reverse = ":".join(reversed(target.split(":")))
                link = self.graph.links.get(reverse)
            if link is None:
                raise LabError(f"Unknown link: {target}")
            if kind == "bgp-down" and self.graph.link_protocol(link) != "ebgp":
                raise LabError("BGP faults require an eBGP link")
            target = link.name
            scope = kind if kind in ("link-down", "bgp-down") else "qdisc"
            resource = f"{scope}:{target}"
            if kind == "silent-drop":
                shape = replace(link.shape, loss_pct=100)
            if kind == "rate":
                if (
                    value is None
                    or not 1 <= value <= 100_000
                    or int(value) != value
                ):
                    raise LabError("rate needs an integer --value in Mbps")
                shape = replace(link.shape, rate_mbps=int(value))
            if kind == "latency":
                if value is None or not 0 <= value <= 10_000:
                    raise LabError("latency needs --value in milliseconds")
                shape = replace(link.shape, delay_ms=value)
            if kind == "loss":
                if value is None or not 0 <= value <= 100:
                    raise LabError("loss needs --value as a percentage")
                shape = replace(link.shape, loss_pct=value)
        elif kind in NODE_FAULTS:
            node = self.graph.nodes.get(target)
            if (
                node is None
                or (kind == "spine-down" and node.role != "spine")
                or (
                    kind == "bgpd-stop"
                    and "ebgp" not in self.graph.protocols(target)
                )
            ):
                raise LabError(f"Invalid target for {kind}: {target}")
            resource = f"{kind}:{target}"
        else:
            if target:
                raise LabError("controller-pause takes no node or link")
            resource = kind
        if value is not None and kind not in ("rate", "latency", "loss"):
            raise LabError(f"{kind} does not take --value")
        now = monotonic()
        return Fault(
            f"f{round(now * 1e9):x}",
            kind,
            target,
            resource,
            now,
            asdict(shape) if shape else None,
        )

    def inject(
        self, kind: str, target: str = "", value: float | None = None
    ) -> dict:
        with lock(self.guard):
            self.runtime.refresh()
            if not self.runtime.containers:
                raise LabError("Lab is not deployed")
            active = self.list()
            fault = self._new(kind, target, value)
            if any(prior.resource == fault.resource for prior in active):
                raise LabError(
                    f"A fault is already registered for {fault.resource}"
                )
            self._save([*active, fault])
            self._event("injecting", fault)
            self._apply(fault, restore=False)
            applied = replace(fault, state="active")
            self._save([*active, applied])
            self._event("injected", applied)
            return asdict(applied)

    def restore(self, identifier: str | None = None) -> list[dict]:
        with lock(self.guard):
            self.runtime.refresh()
            active = self.list()
            selected = [
                fault
                for fault in active
                if identifier is None or identifier == fault.id
            ]
            if identifier and not selected:
                raise LabError(f"Unknown fault ID: {identifier}")
            restored = []
            errors = []
            for fault in reversed(selected):
                try:
                    self._apply(fault, restore=True)
                except LabError as exc:
                    errors.append(str(exc))
                else:
                    active.remove(fault)
                    self._save(active)
                    self._event("restored", fault)
                    restored.append(asdict(fault))
            if errors:
                raise LabError("; ".join(errors))
            return restored

    def _apply(self, fault: Fault, *, restore: bool) -> None:
        kind, target = fault.kind, fault.target
        rt = self.runtime
        if kind in LINK_FAULTS:
            link = self.graph.links[target]
            if kind == "link-down":
                rt.exec(
                    link.a.node,
                    "ip",
                    "link",
                    "set",
                    "dev",
                    link.a.interface,
                    "up" if restore else "down",
                )
            elif kind == "bgp-down":
                asn = self.graph.nodes[link.a.node].asn
                command = f"neighbor {link.b.ip} shutdown"
                rt.exec(
                    link.a.node,
                    "vtysh",
                    "-c",
                    "configure terminal",
                    "-c",
                    f"router bgp {asn}",
                    "-c",
                    f"no {command}" if restore else command,
                )
            else:
                shape = link.shape if restore else Shape(**fault.shape)
                for port in (link.a, link.b):
                    seed = link_seed(self.graph, port.node, port.interface)
                    rt.exec(
                        port.node, *shape_command(port.interface, shape, seed)
                    )
        elif kind == "spine-down":
            for link in self.graph.adjacent[target]:
                port, _ = link.ends(target)
                rt.exec(
                    target,
                    "ip",
                    "link",
                    "set",
                    "dev",
                    port.interface,
                    "up" if restore else "down",
                )
        elif kind == "bgpd-stop":
            signal = "CONT" if restore else "STOP"
            rt.exec(
                target,
                "sh",
                "-ec",
                f'kill -{signal} "$(cat /run/frr/bgpd.pid)"',
            )
        elif kind == "agent-stop":
            rt.exec(
                target,
                "rm" if restore else "touch",
                *(("-f",) if restore else ()),
                "/run/fabric-agent.paused",
            )
        else:
            path = rt.directory / "controller.paused"
            if restore:
                path.unlink(missing_ok=True)
            else:
                path.touch()
