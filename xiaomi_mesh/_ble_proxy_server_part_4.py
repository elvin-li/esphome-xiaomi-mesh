from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.ble_proxy_server', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class EspHomeMdnsAdvertiser:
    """Minimal best-effort mDNS responder advertising `_esphomelib._tcp.local.`."""

    _MCAST_GRP = "224.0.0.251"
    _MCAST_PORT = 5353
    _SVC_TYPE = "_esphomelib._tcp.local."

    def __init__(self, *, name: str, port: int, mac: str, host_ip: str = "") -> None:
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-") or "esphome-ble-proxy"
        self.instance_name = f"{clean}.{self._SVC_TYPE}"
        self.host_fqdn = f"{clean}.local."
        self.port = int(port)
        self.mac = mac.replace(":", "").lower()
        self.host_ip = host_ip or _detect_local_ipv4()
        self._sock: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cached_ann: bytes | None = None

    def build_announcement_packet(self, *, ttl: int = 120) -> bytes:
        if ttl == 120 and self._cached_ann is not None:
            return self._cached_ann
        hdr = struct.pack(">HHHHHH", 0, 0x8400, 0, 4, 0, 0)
        ptr_rdata = _dns_encode_name(self.instance_name)
        ptr_rr = _dns_encode_name(self._SVC_TYPE) + struct.pack(">HHIH", 12, 1, ttl, len(ptr_rdata)) + ptr_rdata

        srv_rdata = struct.pack(">HHH", 0, 0, self.port) + _dns_encode_name(self.host_fqdn)
        srv_rr = _dns_encode_name(self.instance_name) + struct.pack(">HHIH", 33, 0x8001, ttl, len(srv_rdata)) + srv_rdata

        txt_items = [
            f"mac={self.mac}",
            f"version={__version__}",
            "platform=Linux",
            "board=ble_proxy",
            "network=ethernet",
        ]
        txt_rdata = b"".join(bytes((len(b),)) + b for b in (s.encode("utf-8") for s in txt_items))
        txt_rr = _dns_encode_name(self.instance_name) + struct.pack(">HHIH", 16, 0x8001, ttl, len(txt_rdata)) + txt_rdata

        a_rdata = socket.inet_aton(self.host_ip)
        a_rr = _dns_encode_name(self.host_fqdn) + struct.pack(">HHIH", 1, 0x8001, ttl, len(a_rdata)) + a_rdata
        pkt = hdr + ptr_rr + srv_rr + txt_rr + a_rr
        if ttl == 120:
            self._cached_ann = pkt
        return pkt

    def start(self, loop: asyncio.AbstractEventLoop) -> bool:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        except OSError as exc:
            _LOGGER.debug("mDNS advertiser unavailable (%s); continuing without mDNS", exc)
            return False
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with contextlib.suppress(AttributeError, OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(("", self._MCAST_PORT))
            mreq = socket.inet_aton(self._MCAST_GRP) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setblocking(False)
        except OSError as exc:
            with contextlib.suppress(OSError):
                sock.close()
            _LOGGER.debug("mDNS advertiser unavailable (%s); continuing without mDNS", exc)
            return False

        self._sock = sock
        self._loop = loop
        loop.add_reader(sock.fileno(), self._on_readable)
        with contextlib.suppress(OSError):
            sock.sendto(self.build_announcement_packet(), (self._MCAST_GRP, self._MCAST_PORT))
        return True

    def _on_readable(self) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            pkt, addr = sock.recvfrom(2048)
        except OSError:
            return
        if len(pkt) < 12:
            return
        _tid, flags, qd, _an, _ns, _ar = struct.unpack_from(">HHHHHH", pkt, 0)
        if (flags & 0x8000) != 0 or qd <= 0:
            return
        pos = 12
        matched = False
        unicast = False
        for _ in range(qd):
            qname, pos = _dns_decode_name(pkt, pos)
            if pos + 4 > len(pkt):
                break
            _qtype, qclass = struct.unpack_from(">HH", pkt, pos)
            pos += 4
            qname_norm = qname.lower().rstrip(".")
            if qname_norm in (
                self._SVC_TYPE.rstrip("."),
                self.instance_name.lower().rstrip("."),
                self.host_fqdn.lower().rstrip("."),
            ):
                matched = True
                if qclass & 0x8000:
                    unicast = True
        if matched:
            resp = self.build_announcement_packet()
            with contextlib.suppress(OSError):
                target = addr if unicast else (self._MCAST_GRP, self._MCAST_PORT)
                sock.sendto(resp, target)

    def stop(self) -> None:
        sock = self._sock
        loop = self._loop
        self._sock = None
        self._loop = None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.sendto(self.build_announcement_packet(ttl=0), (self._MCAST_GRP, self._MCAST_PORT))
            if loop is not None:
                with contextlib.suppress(Exception):
                    loop.remove_reader(sock.fileno())
            with contextlib.suppress(OSError):
                sock.close()
