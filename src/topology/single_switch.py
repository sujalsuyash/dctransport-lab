"""Single-switch star topology builder with Linux tc rate, delay, ECN, and RTO_min setup."""

from mininet.net import Mininet
from mininet.node import OVSBridge
from mininet.topo import Topo


class StarIncastTopo(Topo):
    """N senders (h1..hN) and 1 receiver (h_recv) attached to switch s1."""

    def build(self, num_senders: int = 8):
        switch = self.addSwitch("s1")
        receiver = self.addHost("h_recv")
        self.addLink(receiver, switch)

        for i in range(1, num_senders + 1):
            sender = self.addHost(f"h{i}")
            self.addLink(sender, switch)


def _apply_queue_qdisc(
    switch,
    iface: str,
    qdisc: str,
    buffer_bytes: int,
    ecn_threshold_bytes: int,
    bandwidth_mbps: float,
) -> None:
    """Attach pfifo or step-function ECN-enabled RED under HTB root 1: class 1:10."""
    switch.cmd(f"tc qdisc del dev {iface} parent 1:10 2>/dev/null || true")

    if qdisc == "pfifo":
        pkt_limit = max(10, buffer_bytes // 1500)
        switch.cmd(
            f"tc qdisc add dev {iface} parent 1:10 handle 10: pfifo limit {pkt_limit}"
        )
    elif qdisc == "red":
        min_th = max(1500, int(ecn_threshold_bytes))
        max_th = min_th + 1
        limit_th = max(max_th + 1500, int(buffer_bytes))
        burst = max(2, (min_th // 1500) + 1)
        switch.cmd(
            f"tc qdisc add dev {iface} parent 1:10 handle 10: red "
            f"limit {limit_th} min {min_th} max {max_th} avpkt 1500 "
            f"burst {burst} bandwidth {bandwidth_mbps}mbit probability 1 ecn nodrop"
        )
    else:
        raise ValueError(f"Unsupported qdisc '{qdisc}' (expected 'pfifo' or 'red')")


def _apply_rto_min(host, rto_min_ms: float) -> None:
    """Configure TCP RTO_min via sysctl (Linux 6.11+) with per-route fallback."""
    rto_us = max(1000, int(round(float(rto_min_ms) * 1000)))
    res = host.cmd(f"sysctl -w net.ipv4.tcp_rto_min_us={rto_us} 2>/dev/null")
    if "tcp_rto_min_us" in res:
        return

    # Fallback for kernels < 6.11: apply rto_min on the host's connected subnet route
    intf_name = host.defaultIntf().name
    route_out = host.cmd(f"ip route show dev {intf_name}").strip().splitlines()
    if route_out:
        prefix = route_out[0].split()[0]
        rto_ms = max(1, int(round(float(rto_min_ms))))
        host.cmd(
            f"ip route change {prefix} dev {intf_name} "
            f"proto kernel scope link src {host.IP()} rto_min {rto_ms}ms"
        )


def build_single_switch_net(topo_cfg: dict, proto_cfg: dict) -> tuple[Mininet, dict]:
    """Create and configure the Mininet network from YAML topology + protocol dicts."""
    num_senders = int(topo_cfg["num_senders"])
    bw = float(topo_cfg["bandwidth_mbps"])
    delay_ms = float(topo_cfg["delay_ms"])
    buffer_bytes = int(topo_cfg["buffer_bytes"])
    ecn_th = int(topo_cfg.get("ecn_threshold_bytes", 30000))
    rto_min_ms = topo_cfg.get("rto_min_ms")

    cc = proto_cfg["cc"]
    ecn = int(proto_cfg["ecn"])
    qdisc = proto_cfg["qdisc"]

    topo = StarIncastTopo(num_senders=num_senders)
    net = Mininet(topo=topo, switch=OVSBridge, controller=None, autoSetMacs=True)
    net.start()

    try:
        switch = net.get("s1")
        receiver = net.get("h_recv")
        senders = [net.get(f"h{i}") for i in range(1, num_senders + 1)]
        all_hosts = senders + [receiver]

        # Disable TSO/GSO/GRO, silence IPv6 chatter, and set CC/ECN/RTO_min on all hosts
        for host in all_hosts:
            for intf in host.intfList():
                if intf.name != "lo":
                    host.cmd(f"ethtool -K {intf.name} tso off gso off gro off")
            host.cmd(
                "sysctl -w net.ipv6.conf.all.disable_ipv6=1 "
                "net.ipv6.conf.default.disable_ipv6=1"
            )
            host.cmd(
                f"sysctl -w net.ipv4.tcp_congestion_control={cc} net.ipv4.tcp_ecn={ecn}"
            )
            if rto_min_ms is not None:
                _apply_rto_min(host, float(rto_min_ms))

        for intf in switch.intfList():
            if intf.name != "lo":
                switch.cmd(f"ethtool -K {intf.name} tso off gso off gro off")

        # Pre-warm ARP caches and OVS MAC tables before attaching bottleneck qdiscs
        recv_ip = receiver.IP()
        for sender in senders:
            sender.cmd(f"ping -c 1 -W 1 {recv_ip}")

        # Add host-side propagation delay after ARP warm-up
        if delay_ms > 0:
            for host in all_hosts:
                host.cmd(
                    f"tc qdisc add dev {host.defaultIntf().name} root netem delay {delay_ms}ms"
                )

        # Rate-limit each sender's switch port
        for sender in senders:
            s_port = switch.connectionsTo(sender)[0][0].name
            switch.cmd(f"tc qdisc add dev {s_port} root handle 1: htb default 10")
            switch.cmd(
                f"tc class add dev {s_port} parent 1: classid 1:10 htb rate {bw}mbit ceil {bw}mbit"
            )
            switch.cmd(
                f"tc qdisc add dev {s_port} parent 1:10 handle 10: pfifo limit {max(10, buffer_bytes // 1500)}"
            )

        # Bottleneck link: switch port facing h_recv (counters start clean at 0)
        recv_port = switch.connectionsTo(receiver)[0][0].name
        switch.cmd(f"tc qdisc add dev {recv_port} root handle 1: htb default 10")
        switch.cmd(
            f"tc class add dev {recv_port} parent 1: classid 1:10 htb rate {bw}mbit ceil {bw}mbit"
        )
        _apply_queue_qdisc(switch, recv_port, qdisc, buffer_bytes, ecn_th, bw)

        return net, {
            "senders": senders,
            "receiver": receiver,
            "switch": switch,
            "recv_port": recv_port,
        }
    except Exception:
        net.stop()
        raise