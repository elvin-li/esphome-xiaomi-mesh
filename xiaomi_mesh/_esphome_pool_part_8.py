from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def discover_esphome_mdns(timeout: float = 2.0) -> list[DiscoveredEspHome]:
    """Send a one-shot mDNS PTR query for `_esphomelib._tcp.local.` (QU + multicast listener)."""
    mcast_grp = "224.0.0.251"
    mcast_port = 5353
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with contextlib.suppress(AttributeError, OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        # Join multicast group on port 5353 when permitted so multicast-only responders are captured too
        joined_mcast = False
        try:
            sock.bind(("", mcast_port))
            mreq = socket.inet_aton(mcast_grp) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            joined_mcast = True
        except OSError:
            pass
        sock.settimeout(0.25)
        sock.sendto(_build_mdns_ptr_query(unicast_response=True), (mcast_grp, mcast_port))
        if joined_mcast:
            with contextlib.suppress(OSError):
                sock.sendto(_build_mdns_ptr_query(unicast_response=False), (mcast_grp, mcast_port))

        srv_map: dict[str, tuple[str, int]] = {}  # instance -> (target_host, port)
        a_map: dict[str, str] = {}  # target_host -> ipv4
        aaaa_map: dict[str, str] = {}  # target_host -> ipv6
        rejected_fake_targets: set[str] = set()
        txt_map: dict[str, dict[str, str]] = {}  # instance -> kv

        deadline = time.monotonic() + max(0.3, min(10.0, timeout))
        while time.monotonic() < deadline:
            try:
                pkt, _addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            if len(pkt) < 12:
                continue
            _tid, _flags, qd, an, ns, ar = struct.unpack_from(">HHHHHH", pkt, 0)
            pos = 12
            for _ in range(qd):
                if pos >= len(pkt):
                    break
                _, pos = _dns_read_name(pkt, pos)
                pos += 4
            for _ in range(an + ns + ar):
                if pos >= len(pkt):
                    break
                rname, pos = _dns_read_name(pkt, pos)
                if pos + 10 > len(pkt):
                    break
                rtype, _rclass, _ttl, rdlen = struct.unpack_from(">HHIH", pkt, pos)
                pos += 10
                rdata_start = pos
                pos += rdlen
                if pos > len(pkt):
                    break
                rlow = rname.lower()
                if rtype == 33 and rdlen >= 6:  # SRV
                    _prio, _wt, port = struct.unpack_from(">HHH", pkt, rdata_start)
                    target, _ = _dns_read_name(pkt, rdata_start + 6)
                    if "_esphomelib._tcp" in rlow:
                        srv_map[rlow] = (target.lower(), port)
                elif rtype == 1 and rdlen == 4:  # A
                    ip_str = socket.inet_ntoa(pkt[rdata_start : rdata_start + 4])
                    if _is_fake_ip(ip_str):
                        rejected_fake_targets.add(rlow)
                    else:
                        a_map[rlow] = ip_str
                elif rtype == 28 and rdlen == 16:  # AAAA
                    ip6_str = socket.inet_ntop(socket.AF_INET6, pkt[rdata_start : rdata_start + 16])
                    if _is_fake_ip(ip6_str):
                        rejected_fake_targets.add(rlow)
                    else:
                        aaaa_map[rlow] = ip6_str
                elif rtype == 16:  # TXT
                    if "_esphomelib._tcp" in rlow:
                        kv: dict[str, str] = {}
                        p = rdata_start
                        while p < rdata_start + rdlen:
                            tl = pkt[p]
                            p += 1
                            if p + tl > rdata_start + rdlen:
                                break
                            item = pkt[p : p + tl].decode("utf-8", errors="replace")
                            p += tl
                            if "=" in item:
                                k, v = item.split("=", 1)
                                kv[k.strip().lower()] = v.strip()
                        txt_map[rlow] = kv

        found: dict[str, DiscoveredEspHome] = {}
        for inst, (target, port) in srv_map.items():
            ip = a_map.get(target) or aaaa_map.get(target)
            if ip is None:
                if target in rejected_fake_targets:
                    continue
                ip = target
            if _is_fake_ip(ip):
                continue
            name = inst.split("._esphomelib._tcp")[0]
            kv = txt_map.get(inst, {})
            found[f"{ip}:{port}"] = DiscoveredEspHome(
                name=name,
                host=ip,
                port=port,
                mac=kv.get("mac", ""),
                board=kv.get("board", ""),
            )
        return sorted(found.values(), key=lambda x: x.name)
    except OSError:
        return []
    finally:
        sock.close()
