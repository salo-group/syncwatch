"""Stage the operator's public account service origin in a native package."""

import ipaddress
import re


NAME = "AccountServiceOrigin.txt"
_ORIGIN = re.compile(r"https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::([0-9]{1,5}))?/?")
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def validate(value):
    if value is None:
        return
    address = _ORIGIN.fullmatch(value) if len(value) <= 256 else None
    if address is None or address[2] is not None and not 1 <= int(address[2]) <= 65535:
        raise ValueError("The account service must be an HTTPS origin")
    host = address[1]
    if host.startswith("["):
        ipaddress.IPv6Address(host[1:-1])
    else:
        domain = host.removesuffix(".")
        if re.fullmatch(r"[0-9.]+", domain):
            ipaddress.IPv4Address(domain)
        elif len(domain) > 253 or not all(_LABEL.fullmatch(label) for label in domain.split(".")):
            raise ValueError("Invalid account service host")


def stage(directory, value):
    validate(value)
    if value is not None:
        with (directory / NAME).open("xb") as profile:
            profile.write((value + "\n").encode("ascii"))
