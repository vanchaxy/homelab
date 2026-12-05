locals {
  access   = { for vid in [10, 20, 60] : vid => { pvid = vid, untagged = [vid], tagged = [] } }
  ap_vlans = [10, 20, 30, 40, 50, 70]

  switches = {
    entrance = {
      kind   = "zyxel"
      host   = "10.10.10.4"
      uplink = [7, 8]
      lag    = [[7, 8]]
      ports = {
        1 = { pvid = 10, untagged = [10], tagged = [20, 60] }
        2 = { pvid = 10, untagged = [], tagged = local.ap_vlans }
        3 = local.access[20]
        4 = local.access[20]
        5 = local.access[20]
        6 = local.access[20]
        7 = { pvid = 10, untagged = [], tagged = [10, 20, 30, 40, 50, 60, 70] }
        8 = { pvid = 10, untagged = [], tagged = [10, 20, 30, 40, 50, 60, 70] }
      }
    }
    homelab = {
      kind   = "tplink"
      host   = "10.10.10.3"
      uplink = [1]
      lag    = []
      ports = {
        1 = { pvid = 10, untagged = [10], tagged = [20, 60] }
        2 = local.access[10]
        3 = local.access[20]
        4 = local.access[20]
        5 = local.access[60]
        6 = local.access[60]
        7 = local.access[60]
        8 = local.access[60]
      }
    }
  }
}

# Set on each switch once out of band (zyxel-bootstrap.py password / tplink-tool change_password);
# rotate with `tofu apply -replace='module.switches.random_password.admin["homelab"]'` and set it again.
resource "random_password" "admin" {
  for_each = local.switches
  length   = 16
  special  = false
  lifecycle { ignore_changes = all }
}
