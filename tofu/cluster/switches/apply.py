#!/usr/bin/env python3
"""Apply a switch's VLAN/PVID/LAG layout over its web UI.

  apply.py <zyxel|tplink> <host>
    SWITCH_STATE      JSON: {"uplink": [ports], "lag": [[ports]], "ports": {"1": {"pvid", "untagged", "tagged"}}}
    SWITCH_PASSWORD   admin password
    APPLY_MODE        apply | dry-run
    ALLOW_DISRUPTIVE  1 permits changes to the uplink ports and LAGs (the switch's own management path)

Reads the live layout and prints the difference; dry-run stops there. Otherwise
leaves the undeletable VLAN 1 alone and writes in an order that never leaves a port without its PVID VLAN (dissolve
LAGs, grow memberships, PVIDs, shrink memberships, delete VLANs, form LAGs) and
reads the switch back after every write.
"""
import json
import os
import sys

from layout import State


def desired_state(spec):
    ports = {int(p): cfg for p, cfg in spec["ports"].items()}
    vlans = {}
    for port, cfg in ports.items():
        for vid in cfg["tagged"]:
            vlans.setdefault(vid, (set(), set()))[0].add(port)
        for vid in cfg["untagged"]:
            vlans.setdefault(vid, (set(), set()))[1].add(port)
    return State(
        ports=max(ports),
        vlans={vid: (frozenset(t), frozenset(u)) for vid, (t, u) in vlans.items()},
        pvid={port: cfg["pvid"] for port, cfg in ports.items()},
        lags=[frozenset(g) for g in spec["lag"]],
    )


def membership(state, vid):
    return state.vlans.get(vid, (frozenset(), frozenset()))


def merged(current, want, vid):
    """Union of the live and wanted membership of a VLAN, the wanted mode winning."""
    cur_t, cur_u = membership(current, vid)
    want_t, want_u = membership(want, vid)
    tagged = set(want_t) | {p for p in cur_t if p not in want_u}
    untagged = set(want_u) | {p for p in cur_u if p not in want_t}
    return frozenset(tagged), frozenset(untagged)


def describe(current, want):
    lines = []
    for vid in sorted(set(current.vlans) | set(want.vlans)):
        if vid not in want.vlans:
            if vid != 1:
                lines.append(f"vlan {vid}: delete")
            continue
        for port in range(1, want.ports + 1):
            before, after = current.mode(vid, port), want.mode(vid, port)
            if before != after:
                lines.append(f"vlan {vid} port {port}: {before or '-'} -> {after or '-'}")
    for port in range(1, want.ports + 1):
        if current.pvid.get(port) != want.pvid[port]:
            lines.append(f"port {port}: pvid {current.pvid.get(port)} -> {want.pvid[port]}")
    if current.lag_set() != want.lag_set():
        lines.append(f"lag: {sorted(map(sorted, current.lags))} -> {sorted(map(sorted, want.lags))}")
    return lines


def guard(current, want, uplink):
    vids = (set(current.vlans) | set(want.vlans)) - ({1} - set(want.vlans))
    touched = [
        port for port in uplink
        if current.pvid.get(port) != want.pvid[port]
        or any(current.mode(vid, port) != want.mode(vid, port) for vid in vids)
    ]
    lag_change = current.lag_set() != want.lag_set()
    if (touched or lag_change) and os.environ.get("ALLOW_DISRUPTIVE") != "1":
        what = f"uplink port(s) {touched}" if touched else "the LAG layout"
        sys.exit(f"refusing to change {what}: it carries the switch's own management; set ALLOW_DISRUPTIVE=1")


def check(driver, what, ok):
    state = driver.read()
    if not ok(state):
        sys.exit(f"{driver.host}: {what} did not apply (read back differs); stopping")
    return state


def apply(driver, current, want):
    if current.lag_set() - want.lag_set():
        driver.set_lags([g for g in current.lags if g in want.lag_set()], current)
        current = check(driver, "LAG removal", lambda s: s.lag_set() <= want.lag_set())

    for vid in sorted(want.vlans):
        target = merged(current, want, vid)
        if membership(current, vid) != target:
            driver.write_vlan(vid, *target, current)
            current = check(driver, f"vlan {vid}", lambda s, v=vid, t=target: membership(s, v) == t)

    for port in range(1, want.ports + 1):
        if current.pvid.get(port) != want.pvid[port]:
            driver.set_pvid(port, want.pvid[port], current)
            current = check(driver, f"port {port} pvid", lambda s, p=port: s.pvid.get(p) == want.pvid[p])

    for vid in sorted(set(current.vlans) | set(want.vlans)):
        target = membership(want, vid)
        if vid == 1 and vid not in want.vlans:
            continue
        if vid in want.vlans:
            if membership(current, vid) != target:
                driver.write_vlan(vid, *target, current)
                current = check(driver, f"vlan {vid}", lambda s, v=vid, t=target: membership(s, v) == t)
        else:
            driver.delete_vlan(vid, current)
            current = check(driver, f"vlan {vid} delete", lambda s, v=vid: v not in s.vlans)

    if current.lag_set() != want.lag_set():
        driver.set_lags(want.lags, current)
        current = check(driver, "LAG", lambda s: s.lag_set() == want.lag_set())

    return current


def main():
    kind, host = sys.argv[1], sys.argv[2]
    mode = os.environ.get("APPLY_MODE", "apply")
    spec = json.loads(os.environ["SWITCH_STATE"])
    want = desired_state(spec)

    if kind == "zyxel":
        from zyxel import Zyxel as Driver
    elif kind == "tplink":
        from tplink import TPLink as Driver
    else:
        sys.exit(f"unknown switch kind {kind}")

    with Driver(host, os.environ["SWITCH_PASSWORD"]) as driver:
        current = driver.read()
        if current.ports != want.ports:
            sys.exit(f"{host}: has {current.ports} ports, the layout describes {want.ports}")
        changes = describe(current, want)
        if not changes:
            print(f"{host}: no changes")
            return
        print(f"{host}: changes\n  " + "\n  ".join(changes))
        if mode != "apply":
            return
        guard(current, want, spec["uplink"])
        final = apply(driver, current, want)
        left = describe(final, want)
        if left:
            sys.exit(f"{host}: still differs after apply:\n  " + "\n  ".join(left))
        print(f"{host}: applied and verified")


if __name__ == "__main__":
    main()
