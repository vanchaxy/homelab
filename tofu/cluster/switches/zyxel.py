"""Zyxel GS1200 v3 over its HTTPS web UI.

Endpoints and quirks as mapped by github.com/FernschreiberDev/terraform-provider-gs1200:
one web session at a time (always log out), port bitmaps with port 1 at bit 1,
parameters in the firmware's own order, and HTTP 200 whether a write worked or
not, so every write is verified by reading back.
"""
import hashlib
import re
import ssl
import warnings

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import InsecureRequestWarning

from layout import State

warnings.simplefilter("ignore", InsecureRequestWarning)

LAG_PORTS = [(3, 4), (7, 8)]
LAG_GROUPS = len(LAG_PORTS)
LACP = 2


class LegacyTLS(HTTPAdapter):
    """The switch offers only TLS_RSA_WITH_AES_128_GCM_SHA256 and a self-signed certificate."""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_ciphers("DEFAULT:AES128-GCM-SHA256:@SECLEVEL=1")
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)


def encode(ports):
    return sum(1 << p for p in ports)


def decode(bitmap):
    return frozenset(p for p in range(1, 32) if bitmap >> p & 1)


def js_list(html, name):
    m = re.search(name + r"\s*[:=]\s*\[([0-9,\s']*)\]", html)
    return [int(x.strip(" '")) for x in m.group(1).split(",") if x.strip(" '")] if m else None


class Zyxel:
    def __init__(self, host, password):
        self.host = host
        self.password = password
        self.base = f"https://{host}"
        self.http = requests.Session()
        self.http.mount("https://", LegacyTLS())
        self.http.headers["User-Agent"] = "homelab-switches"

    def get(self, path, **kw):
        r = self.http.get(f"{self.base}/{path}", timeout=30, verify=False, **kw)
        r.raise_for_status()
        return r.text

    def post(self, path, data, content_type):
        r = self.http.post(f"{self.base}/{path}", data=data, timeout=30, verify=False,
                           headers={"Content-Type": content_type})
        r.raise_for_status()
        return r.text

    def __enter__(self):
        digest = hashlib.sha256(self.password.encode()).hexdigest()
        body = self.post("logon.cgi", f"password={digest}", "application/x-www-form-urlencoded")
        err = re.search(r'var\s+errType\s*=\s*"(\d+)"', body)
        if err and err.group(1) == "1":
            raise SystemExit(f"{self.host}: the switch rejected the password")
        if err and err.group(1) == "2":
            raise SystemExit(f"{self.host}: another web session is open; close it or wait for it to time out")
        if self.stub(self.get("zVLAN_1Q_List.html")):
            raise SystemExit(f"{self.host}: login not accepted (a failed attempt or an open session locks the web UI until reboot)")
        return self

    @staticmethod
    def stub(page):
        """What the firmware serves for a protected page without a session."""
        return "var pvids" not in page and "all_info" not in page and len(page) < 1000

    def __exit__(self, *exc):
        token = self.http.cookies.get("Cookies", "")
        self.post("zlogout.cgi", f"Cookies={token}\r\n", "text/plain")

    def read(self):
        self.index = {}
        vlans = {}
        for record in self.get("vlanEntry.xml").split(";"):
            fields = [f.strip() for f in record.split(",")]
            if len(fields) < 6 or not fields[0].isdigit():
                continue
            idx, vid = int(fields[0]), int(fields[1])
            self.index[vid] = idx
            tagged = decode(int(fields[4]))
            vlans[vid] = (tagged, decode(int(fields[5])) - tagged)

        page = self.get("zVLAN_1Q_List.html")
        pvids = js_list(page, r"var\s+pvids")
        self.trunk_info = js_list(page, "_trunk_info")[: len(pvids)]
        self.lag_modes = js_list(page, "laginfo")[:LAG_GROUPS]
        return State(
            ports=len(pvids),
            vlans=vlans,
            pvid={i + 1: vid for i, vid in enumerate(pvids)},
            lags=[frozenset(LAG_PORTS[g]) for g, mode in enumerate(self.lag_modes) if mode],
        )

    def trunk_bitmap(self):
        """TrunkBitMap() from the firmware's VLAN page: ports in any LAG, port 1 at bit 0."""
        return sum(1 << i for i, group in enumerate(self.trunk_info) if group)

    def cgi(self, path, params):
        query = "&".join(f"{k}={v}" for k, v in params)
        self.get(f"{path}?{query}")

    def write_vlan(self, vid, tagged, untagged, current):
        untagged = untagged - tagged
        if vid in current.vlans:
            old = set().union(*current.vlans[vid])
            new = tagged | untagged
            added, removed = new - old, old - new
            self.cgi("zqvlanSet.cgi", [
                ("action", "mod"), ("vid", vid), ("vidx", self.index[vid]),
                ("untagMbrs", encode(untagged)), ("tagMbrs", encode(tagged)),
                ("addPbmp", encode(added)), ("delPbmp", encode(removed)),
                ("changePcnt", len(added) + len(removed)),
                ("name", vid), ("trunkBitMap", self.trunk_bitmap()),
            ])
        else:
            free = next(i for i in range(1, 4096) if i not in self.index.values())
            self.cgi("zqvlanSet.cgi", [
                ("action", "add"), ("vid", vid), ("vidx", free), ("fid", 0),
                ("untagMbrs", encode(untagged)), ("tagMbrs", encode(tagged)),
                ("name", vid), ("trunkBitMap", self.trunk_bitmap()),
            ])

    def delete_vlan(self, vid, current):
        tagged, untagged = current.vlans[vid]
        self.cgi("zqvlanSet.cgi", [
            ("action", "del"), ("vid", vid), ("vidx", self.index[vid]),
            ("untagMbrs", encode(untagged)), ("tagMbrs", encode(tagged)),
            ("trunkBitMap", self.trunk_bitmap()),
        ])

    def set_pvid(self, port, vid, current):
        pvids = {**current.pvid, port: vid}
        self.cgi("zqvlanPvidSet.cgi", [(f"vid{p - 1}", pvids[p]) for p in sorted(pvids)] + [
            ("changePbmp", encode([port])), ("changePcnt", 1), ("trunkBitMap", self.trunk_bitmap()),
        ])

    def set_lags(self, lags, current):
        wanted = {frozenset(g) for g in lags}
        unknown = wanted - {frozenset(p) for p in LAG_PORTS}
        if unknown:
            raise SystemExit(f"{self.host}: the hardware only aggregates the fixed pairs {LAG_PORTS}, not {sorted(map(sorted, unknown))}")
        before = sum(1 << g for g, mode in enumerate(self.lag_modes) if mode)
        after = sum(1 << g for g, pair in enumerate(LAG_PORTS) if frozenset(pair) in wanted)
        form = [("mac_algorithm", 0), ("global_group_map", before ^ after)]
        for g, pair in enumerate(LAG_PORTS):
            if frozenset(pair) in wanted:
                form.append((f"global_g_state{g}", 1))
            form.append((f"agg_protocol{g + 1}", LACP))
        self.post("zstatic_trunk_set.cgi", "&".join(f"{k}={v}" for k, v in form), "application/x-www-form-urlencoded")
