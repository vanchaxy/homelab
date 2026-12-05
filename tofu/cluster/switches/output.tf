output "switches" {
  value = {
    for name, sw in local.switches : name => {
      kind  = sw.kind
      host  = sw.host
      state = jsonencode({ uplink = sw.uplink, lag = sw.lag, ports = sw.ports })
    }
  }
}

output "passwords" {
  value     = { for name, pw in random_password.admin : name => pw.result }
  sensitive = true
}
