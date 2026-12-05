#!/usr/bin/env python3
"""One-off setup of a GS1200's own address and admin password, kept out of the
tofu layout on purpose (changing any of them severs the session that is changing it).

  zyxel-bootstrap.py <host> mgmt-vlan <vid>
  zyxel-bootstrap.py <host> ip <address> <netmask> <gateway>
  zyxel-bootstrap.py <host> password            (new one in SWITCH_NEW_PASSWORD)
    SWITCH_PASSWORD   admin password
"""
import os
import sys

from zyxel import Zyxel

host, action, *args = sys.argv[1:]
with Zyxel(host, os.environ["SWITCH_PASSWORD"]) as z:
    if action == "mgmt-vlan":
        z.get(f"zmanage_vid.cgi?mgmt_vlan={int(args[0])}")
        print(z.get("zVLAN_1Q_List.html").split("mgmt_vlan:")[1][:12])
    elif action == "ip":
        address, netmask, gateway = args
        z.get(f"zip_setting.cgi?dhcpSetting=0&ip_address={address}&ip_netmask={netmask}&ip_gateway={gateway}&ip_dns=0.0.0.0")
        print(f"{host}: address change sent; the switch now answers on {address}")
    elif action == "password":
        new = os.environ["SWITCH_NEW_PASSWORD"]
        z.post("mchange_password.cgi", {"old_pw_na": z.password, "new_pw_na": new, "cfm_pw_na": new},
               "application/x-www-form-urlencoded")
        print(f"{host}: password change sent; verify by logging in with the new one")
    else:
        sys.exit(__doc__)
