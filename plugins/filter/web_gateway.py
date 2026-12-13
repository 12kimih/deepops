"""The web gateway's address (roles/web_gateway_defaults), one formula for every role
that names it.

    {{ web_gateway_server_name | web_url(web_gateway_port) }}
        https://NAME/, or https://NAME:PORT/ where PORT is not 443; "" without a NAME
    {{ hosts | web_roots(hostvars, 'grafana_root_url', web_gateway_server_name, web_gateway_port) }}
        each host's root URL: its own OVERRIDE (a setting of its inventory) where it has
        one, else web_url of its own name and port

A Slack app serves the Grafana of every host it lists (monitoring_scope host: one per
server), so the manifest names each host's address. A role's defaults are not in another
host's hostvars, only its inventory's settings: a host without one of its own takes the
value this host has (NAME, PORT).
"""


def web_url(name, port=443):
    if not name:
        return ""
    port = int(port)
    return f"https://{name}{'' if port == 443 else f':{port}'}/"


def web_roots(hosts, hostvars, override, name, port):
    out = []
    for host in hosts:
        own = hostvars[host]
        root = own[override] if override in own else ""
        out.append(
            str(root)
            if root
            else web_url(own.get("web_gateway_server_name", name), own.get("web_gateway_port", port))
        )
    return out


class FilterModule:
    def filters(self):
        return {"web_url": web_url, "web_roots": web_roots}
