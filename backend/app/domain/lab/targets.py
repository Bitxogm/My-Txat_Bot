"""What a lab authorizes: its targets and the user's own addresses, and what is inside of them."""

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

HostKind = Literal["ip", "range", "domain"]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_TARGETS = 50
MAX_VALUE_LENGTH = 253
# Nothing wider than a /16 in IPv4 or a /48 in IPv6.
_MAX_SIZE = {4: 2**16, 6: 2**80}

_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
# Nobody's: "this network", and the reserved block with the broadcast address.
_RESERVED = (ipaddress.ip_network("0.0.0.0/8"), ipaddress.ip_network("240.0.0.0/4"))
# Addresses of private networks. Not ip.is_private: it includes other blocks, with public ones
# between them, and changes with the Python version.
_PRIVATE = tuple(
    ipaddress.ip_network(block)
    for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)

_LABEL = r"(?!-)[a-z0-9_-]{1,63}(?<!-)"
_DOMAIN = re.compile(rf"(?:{_LABEL}\.){{1,10}}[a-z][a-z0-9-]{{0,61}}[a-z0-9]")
# Names only labs use. .local and .internal are not here: companies use them.
_LAB_SUFFIXES = (".htb", ".thm", ".test", ".lab")
# Names under which anyone can register one, so a wildcard would cover strangers. Not the whole
# public suffix list: the user also confirms any domain that isn't a lab's.
_PUBLIC_SUFFIX = re.compile(
    r"(?:com|co|org|net|gob|gov|edu|ac|nom|or|ne|go|mil|ltd|plc|me)\.[a-z]{2}"
    r"|(?:github|gitlab|netlify|vercel|herokuapp|pages|web|workers|azurewebsites|cloudfront"
    r"|amazonaws|appspot|blogspot|firebaseapp|ngrok|trycloudflare|duckdns|no-ip|ddns|onrender"
    r"|fly|render|repl|surge|glitch)\.[a-z]{2,4}"
    r"|eu\.org|ngrok-free\.app|elasticbeanstalk\.com|k12\.[a-z]{2}\.us"
    r"|(?:[a-z0-9-]+\.)*(?:amazonaws|azure|windows|googleapis|cloudapp)\.(?:com|net)"
)


class InvalidTargetError(ValueError):
    """A target the lab can't have. The message is for the user and doesn't include the value."""


@dataclass(frozen=True, slots=True)
class Target:
    """An authorized target, in its canonical form.

    Attributes:
        kind: ``ip``, ``range`` (CIDR or first-last) or ``domain`` (exact, or ``*.`` for its
            subdomains).
        value: The canonical text.
        needs_confirmation: Whether it may belong to somebody else (public address, or a domain
            that isn't a lab's), so the user has to confirm that there is an authorization.
    """

    kind: HostKind
    value: str
    needs_confirmation: bool


def parse_ip(value: str) -> IPAddress | None:
    """An address in its canonical form, or None.

    Octal, hexadecimal, short or integer forms are rejected: each tool reads them differently.
    So are zone ids and IPv4 addresses inside an IPv6 one.
    """
    if "%" in value:
        return None
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if str(ip) != value.lower():
        return None
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip.ipv4_mapped
        or ip.sixtofour
        or ip.teredo
        or any(ip in network for network in _NAT64)
        or 1 < int(ip) < 2**32  # ::a.b.c.d
    ):
        return None
    return ip


def parse_domain(value: str) -> str | None:
    """A full domain name in lowercase, or None. Without punycode nor other alphabets: a name
    that only looks like the authorized one is another one."""
    name = value.lower()
    if not value.isascii() or len(name) > MAX_VALUE_LENGTH or not _DOMAIN.fullmatch(name):
        return None
    return None if any(label.startswith("xn--") for label in name.split(".")) else name


def parse_range(value: str) -> tuple[IPAddress, IPAddress] | None:
    """First and last address of a CIDR (without host bits) or a ``first-last`` range, or None.
    The end may be just the last octet: ``10.0.0.1-50``."""
    if "/" in value:
        base, _, prefix = value.partition("/")
        ip = parse_ip(base)
        if ip is None or not re.fullmatch(r"0|[1-9]\d{0,2}", prefix):
            return None
        try:
            network = ipaddress.ip_network(value)
        except ValueError:
            return None
        return network[0], network[-1]
    start, dash, end = value.partition("-")
    first = parse_ip(start)
    if not dash or first is None:
        return None
    if first.version == 4 and re.fullmatch(r"\d{1,3}", end):
        end = f"{start.rpartition('.')[0]}.{end}"
    last = parse_ip(end)
    if last is None or last.version != first.version or int(last) < int(first):
        return None
    return first, last


def _check_address(first: IPAddress, last: IPAddress) -> None:
    for ip in (first, last):
        if (
            ip.is_loopback
            or ip.is_multicast
            or ip.is_unspecified
            or any(ip in network for network in _RESERVED)
        ):
            raise InvalidTargetError("no puede ser una dirección local, vacía o multicast")


def _may_be_foreign(first: IPAddress, last: IPAddress) -> bool:
    # Both ends in the same block: between two of them there are public addresses.
    # Link-local ones also ask: 169.254.169.254 is the metadata service of a cloud.
    return not any(first in block and last in block for block in _PRIVATE)


def parse_target(value: str) -> Target:
    """Check a target written by the user.

    Args:
        value: An address, a CIDR, a ``first-last`` range, a domain or ``*.domain``.

    Returns:
        The target in its canonical form.

    Raises:
        InvalidTargetError: It isn't one of those, or is too wide.
    """
    value = value.strip()
    if (ip := parse_ip(value)) is not None:
        _check_address(ip, ip)
        return Target("ip", str(ip), _may_be_foreign(ip, ip))
    if (ends := parse_range(value)) is not None:
        first, last = ends
        if int(last) - int(first) + 1 > _MAX_SIZE[first.version]:
            raise InvalidTargetError("es demasiado amplio: como máximo un /16, o un /48 en IPv6")
        _check_address(first, last)
        canonical = value.lower() if "/" in value else f"{first}-{last}"
        return Target("range", canonical, _may_be_foreign(first, last))
    wildcard = value.startswith("*.")
    name = parse_domain(value[2:] if wildcard else value)
    if name is None:
        raise InvalidTargetError(
            "debe ser una IP, un rango (10.0.0.0/24 o 10.0.0.1-10.0.0.50) o un dominio"
        )
    if wildcard and _PUBLIC_SUFFIX.fullmatch(name):
        raise InvalidTargetError("el comodín abarcaría dominios de otras personas")
    return Target(
        "domain", f"*.{name}" if wildcard else name, not f".{name}".endswith(_LAB_SUFFIXES)
    )


def parse_targets(values: Iterable[str]) -> tuple[Target, ...]:
    """Check the whole list, without repeated ones. Raises InvalidTargetError."""
    targets = tuple(dict.fromkeys(parse_target(value) for value in values))
    if len(targets) > MAX_TARGETS:
        raise InvalidTargetError(f"como máximo {MAX_TARGETS} objetivos")
    return targets


def parse_own_address(value: str) -> str:
    """Check one of the user's own addresses: a single IP. Raises InvalidTargetError."""
    ip = parse_ip(value.strip())
    if ip is None:
        raise InvalidTargetError("debe ser una IP suelta, sin rangos ni nombres")
    _check_address(ip, ip)
    return str(ip)


@dataclass(frozen=True)
class LabScope:
    """What a lab authorizes.

    Attributes:
        targets: The authorized targets.
        own: The user's own addresses: valid to come back to, never as a target.
    """

    targets: tuple[Target, ...] = ()
    own: tuple[str, ...] = ()

    @cached_property
    def _spans(self) -> dict[int, list[tuple[int, int]]]:
        """The authorized addresses by IP version, as sorted intervals that don't touch."""
        spans: dict[int, list[tuple[int, int]]] = {4: [], 6: []}
        for target in self.targets:
            if target.kind == "domain":
                continue
            ip = parse_ip(target.value)
            ends = (ip, ip) if ip is not None else parse_range(target.value)
            if ends is not None:
                spans[ends[0].version].append((int(ends[0]), int(ends[1])))
        for version, found in spans.items():
            merged: list[tuple[int, int]] = []
            for first, last in sorted(found):
                if merged and first <= merged[-1][1] + 1:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], last))
                else:
                    merged.append((first, last))
            spans[version] = merged
        return spans

    def has_span(self, first: IPAddress, last: IPAddress) -> bool:
        """Whether every address from first to last is authorized."""
        return any(
            low <= int(first) and int(last) <= high for low, high in self._spans[first.version]
        )

    def has_domain(self, name: str) -> bool:
        """Whether a canonical name is authorized. It says nothing about its address."""
        return any(
            name.endswith(target.value[1:]) and name != target.value[2:]
            if target.value.startswith("*.")
            else name == target.value
            for target in self.targets
            if target.kind == "domain"
        )

    def is_own(self, ip: IPAddress) -> bool:
        """Whether it is one of the user's own addresses."""
        return str(ip) in self.own
