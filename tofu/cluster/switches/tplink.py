"""TP-Link Easy Smart (TL-SG108E) over its HTTP web UI, via tplink-tool."""
from tplink_tool import make_switch

from layout import State


def bits(mask):
    return frozenset(i + 1 for i in range(32) if mask >> i & 1)


class TPLink:
    def __init__(self, host, password):
        self.host = host
        self.password = password

    def __enter__(self):
        self.sw = make_switch(self.host, username="admin", password=self.password, timeout=20)
        enabled, _ = self.sw.get_dot1q_vlans()
        if not enabled:
            raise SystemExit(f"{self.host}: 802.1Q VLAN mode is off; enable it in the web UI first")
        return self

    def __exit__(self, *exc):
        self.sw.logout()

    def read(self):
        _, entries = self.sw.get_dot1q_vlans()
        pvids = self.sw.get_pvids()
        trunk = self.sw.get_port_trunk()
        self.names = {e.vid: e.name for e in entries}
        return State(
            ports=len(pvids),
            vlans={e.vid: (bits(e.tagged_members), bits(e.untagged_members)) for e in entries},
            pvid={i + 1: vid for i, vid in enumerate(pvids)},
            lags=[frozenset(g) for g in trunk.groups.values()],
        )

    def write_vlan(self, vid, tagged, untagged, current):
        self.sw.add_dot1q_vlan(vid, name=self.names.get(vid, str(vid)), tagged_ports=sorted(tagged), untagged_ports=sorted(untagged))

    def delete_vlan(self, vid, current):
        self.sw.delete_dot1q_vlan(vid)

    def set_pvid(self, port, vid, current):
        self.sw.set_pvid([port], vid)

    def set_lags(self, lags, current):
        trunk = self.sw.get_port_trunk()
        wanted = list(lags)
        for group in range(1, trunk.max_groups + 1):
            members = frozenset(trunk.groups.get(group, []))
            if members and members not in wanted:
                self.sw.set_port_trunk(group, [])
            elif members in wanted:
                wanted.remove(members)
        free = [g for g in range(1, trunk.max_groups + 1) if g not in self.sw.get_port_trunk().groups]
        for group, members in zip(free, wanted):
            self.sw.set_port_trunk(group, sorted(members))
