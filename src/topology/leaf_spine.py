"""2-tier Layer-3 Leaf-Spine Clos topology with Linux ECMP and multi-hop ECN."""

from mininet.net import Mininet
from mininet.node import Node


class LinuxRouter(Node):
    """Mininet Node configured as a Layer-3 IPv4 router with L4 ECMP."""

    def config(self, **params):
        super().config(**params)
        self.cmd(
            "sysctl -w net.ipv4.ip_forward=1 "
            "net.ipv4.fib_multipath_hash_policy=1 "
            "net.ipv4.conf.all.rp_filter=0 "
            "net.ipv4.conf.default.rp_filter=0 "
            "net.ipv6.conf.all.disable_ipv6=1 "
            "net.ipv6.conf.default.disable_ipv6=1"
        )

    def terminate(self):
        self.cmd("sysctl -w net.ipv4.ip_forward=0")
        super().terminate()


def _attach_egress_qdisc(
    node,
    iface: str,
    bandwidth_mbps: float,
    qdisc: str,
    buffer_bytes: int,
    ecn_threshold_bytes: int,
) -> None:
    """Attach HTB rate limiter + pfifo/RED-ECN child (handle 10:) with no nested netem."""
    node.cmd(f"tc qdisc del dev {iface} root 2>/dev/null || true")
    node.cmd(f"tc qdisc add dev {iface} root handle 1: htb default 10")
    node.cmd(
        f"tc class add dev {iface} parent 1: classid 1:10 "
        f"htb rate {bandwidth_mbps}mbit ceil {bandwidth_mbps}mbit"
    )

    if qdisc == "pfifo":
        pkt_limit = max(10, int(buffer_bytes) // 1500)
        node.cmd(
            f"tc qdisc add dev {iface} parent 1:10 handle 10: pfifo limit {pkt_limit}"
        )
    elif qdisc == "red":
        min_th = max(1500, int(ecn_threshold_bytes))
        max_th = min_th + 1
        limit_th = max(max_th + 1500, int(buffer_bytes))
        burst = max(2, (min_th // 1500) + 1)
        node.cmd(
            f"tc qdisc add dev {iface} parent 1:10 handle 10: red "
            f"limit {limit_th} min {min_th} max {max_th} avpkt 1500 "
            f"burst {burst} bandwidth {bandwidth_mbps}mbit probability 1 ecn nodrop"
        )
    else:
        raise ValueError(f"Unsupported qdisc '{qdisc}'")


def build_leaf_spine_net(topo_cfg: dict, proto_cfg: dict) -> tuple[Mininet, dict]:
    """Build a Layer-3 Leaf-Spine Clos network with ECMP and multi-hop ECN."""
    num_spines = int(topo_cfg.get("num_spines", 2))
    num_leafs = int(topo_cfg.get("num_leafs", 2))
    if num_leafs < 2:
        raise ValueError("leaf_spine topology requires num_leafs >= 2")

    num_senders = int(topo_cfg["num_senders"])
    host_bw = float(topo_cfg["bandwidth_mbps"])
    fabric_bw = float(topo_cfg.get("fabric_bandwidth_mbps", host_bw))
    hop_delay_ms = float(topo_cfg.get("delay_ms", 0.25))
    one_way_delay_ms = 3.0 * hop_delay_ms  # 3 routed hops -> 6 * hop_delay_ms base RTT
    buffer_bytes = int(topo_cfg["buffer_bytes"])
    ecn_th = int(topo_cfg.get("ecn_threshold_bytes", 20000))

    cc = proto_cfg["cc"]
    ecn = int(proto_cfg["ecn"])
    qdisc = proto_cfg["qdisc"]

    net = Mininet(controller=None, autoSetMacs=True)

    try:
        spines = [net.addHost(f"sp{s}", cls=LinuxRouter, ip=None) for s in range(1, num_spines + 1)]
        leafs = [net.addHost(f"lf{l}", cls=LinuxRouter, ip=None) for l in range(1, num_leafs + 1)]
        dst_leaf = leafs[-1]
        dst_leaf_id = num_leafs

        fabric_links = {}
        for l_idx, leaf in enumerate(leafs, start=1):
            for s_idx, spine in enumerate(spines, start=1):
                l_intf = f"{leaf.name}-sp{s_idx}"
                s_intf = f"{spine.name}-lf{l_idx}"
                l_ip = f"10.100.{l_idx * 10 + s_idx}.1"
                s_ip = f"10.100.{l_idx * 10 + s_idx}.2"
                net.addLink(
                    leaf, spine,
                    intfName1=l_intf, intfName2=s_intf,
                    params1={"ip": f"{l_ip}/30"},
                    params2={"ip": f"{s_ip}/30"},
                )
                fabric_links[(l_idx, s_idx)] = (l_intf, s_intf, l_ip, s_ip)

        senders = []
        sender_links = []
        src_leaf_count = num_leafs - 1
        for i in range(1, num_senders + 1):
            l_idx = ((i - 1) % src_leaf_count) + 1
            leaf = leafs[l_idx - 1]
            h_ip = f"10.{l_idx}.{i}.2"
            gw_ip = f"10.{l_idx}.{i}.1"
            host = net.addHost(f"h{i}", ip=f"{h_ip}/30", defaultRoute=f"via {gw_ip}")
            l_intf = f"{leaf.name}-h{i}"
            h_intf = f"h{i}-eth0"
            net.addLink(
                host, leaf,
                intfName1=h_intf, intfName2=l_intf,
                params1={"ip": f"{h_ip}/30"},
                params2={"ip": f"{gw_ip}/30"},
            )
            senders.append(host)
            sender_links.append((host, h_intf, leaf, l_intf))

        recv_ip = f"10.{dst_leaf_id}.250.2"
        recv_gw = f"10.{dst_leaf_id}.250.1"
        receiver = net.addHost("h_recv", ip=f"{recv_ip}/30", defaultRoute=f"via {recv_gw}")
        recv_leaf_intf = f"{dst_leaf.name}-recv"
        net.addLink(
            receiver, dst_leaf,
            intfName1="h_recv-eth0", intfName2=recv_leaf_intf,
            params1={"ip": f"{recv_ip}/30"},
            params2={"ip": f"{recv_gw}/30"},
        )

        net.start()

        all_hosts = senders + [receiver]
        for host in all_hosts:
            for intf in host.intfList():
                if intf.name != "lo":
                    host.cmd(f"ethtool -K {intf.name} tso off gso off gro off")
            host.cmd(
                "sysctl -w net.ipv6.conf.all.disable_ipv6=1 "
                "net.ipv6.conf.default.disable_ipv6=1 "
                f"net.ipv4.tcp_congestion_control={cc} net.ipv4.tcp_ecn={ecn}"
            )

        for router in spines + leafs:
            for intf in router.intfList():
                if intf.name != "lo":
                    router.cmd(f"ethtool -K {intf.name} tso off gso off gro off")

        for l_idx, leaf in enumerate(leafs, start=1):
            for remote_l in range(1, num_leafs + 1):
                if remote_l == l_idx:
                    continue
                nexthops = " ".join(
                    f"nexthop via {fabric_links[(l_idx, s_idx)][3]} dev {fabric_links[(l_idx, s_idx)][0]} weight 1"
                    for s_idx in range(1, num_spines + 1)
                )
                leaf.cmd(f"ip route replace 10.{remote_l}.0.0/16 {nexthops}")

        for s_idx, spine in enumerate(spines, start=1):
            for l_idx in range(1, num_leafs + 1):
                _, s_intf, l_ip, _ = fabric_links[(l_idx, s_idx)]
                spine.cmd(f"ip route replace 10.{l_idx}.0.0/16 via {l_ip} dev {s_intf}")

        # Pre-warm ARP across all hops before attaching bottleneck qdiscs
        for sender in senders:
            sender.cmd(f"ping -c 1 -W 1 {recv_ip}")

        # Apply identical one-way propagation delay on host egress interfaces
        if one_way_delay_ms > 0:
            for host in all_hosts:
                host.cmd(
                    f"tc qdisc add dev {host.defaultIntf().name} root netem delay {one_way_delay_ms}ms"
                )

        # Attach fabric egress qdiscs (multi-hop ECN marking across leaf <-> spine)
        for (l_idx, s_idx), (l_intf, s_intf, _, _) in fabric_links.items():
            _attach_egress_qdisc(
                leafs[l_idx - 1], l_intf, fabric_bw, qdisc, buffer_bytes, ecn_th
            )
            _attach_egress_qdisc(
                spines[s_idx - 1], s_intf, fabric_bw, qdisc, buffer_bytes, ecn_th
            )

        # Attach sender-facing leaf egress qdiscs (for ACKs)
        for _, _, leaf, l_intf in sender_links:
            _attach_egress_qdisc(leaf, l_intf, host_bw, "pfifo", buffer_bytes, ecn_th)

        # Bottleneck downlink: dst_leaf -> h_recv
        _attach_egress_qdisc(
            dst_leaf, recv_leaf_intf, host_bw, qdisc, buffer_bytes, ecn_th
        )

        return net, {
            "senders": senders,
            "receiver": receiver,
            "switch": dst_leaf,
            "recv_port": recv_leaf_intf,
            "recv_port_pid": dst_leaf.pid,
        }
    except Exception:
        net.stop()
        raise