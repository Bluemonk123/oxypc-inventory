"""The visitor's real IP address, for logs (2026-12-30, Pankaj).

The app sits behind nginx, so request.client.host is the proxy (172.19.0.1)
for everyone. nginx appends the address it really saw to X-Forwarded-For, so
the chain is read from the RIGHT: the first public address; with none (office
LAN), the last entry. The left end can be typed by the caller, so it is never
taken first. limiter.py keeps its own stricter rule for the login limit."""
import ipaddress


def client_ip(request):
    if request is None:
        return None
    chain = []
    for part in ((getattr(request, "headers", None) or {}).get("x-forwarded-for") or "").split(","):
        try:
            chain.append(ipaddress.ip_address(part.strip()))
        except ValueError:
            continue
    for ip in reversed(chain):
        if ip.is_global:
            return str(ip)
    if chain:
        return str(chain[-1])
    peer = getattr(request, "client", None)
    return peer.host if peer else None
