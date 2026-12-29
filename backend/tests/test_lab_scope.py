"""Scope of a lab: targets, ordinary commands and the risk shown.

The table of evasion cases and the generative tests the spec asks for are not here yet.
"""

import ast
import time
from pathlib import Path

import pytest

import app.domain.lab as lab
from app.domain.lab.check import (
    CommandCheck,
    ScopeResult,
    _Findings,
    check_block,
    final_risk,
)
from app.domain.lab.targets import (
    MAX_TARGETS,
    InvalidTargetError,
    LabScope,
    parse_own_address,
    parse_target,
    parse_targets,
)
from app.domain.lab.tools import NETWORK_TOOLS, Kind, Risk

OWN = "10.10.14.7"
SCOPE = LabScope(parse_targets(["10.10.11.0/24", "lab.htb", "*.corp.htb"]), (OWN,))


def check(command: str, scope: LabScope = SCOPE) -> CommandCheck:
    (result,) = check_block(command, scope)
    return result


# ---------------------------------------------------------------- targets


@pytest.mark.parametrize(
    ("value", "kind", "canonical", "confirm"),
    [
        ("10.10.11.42", "ip", "10.10.11.42", False),
        (" 10.10.11.42 ", "ip", "10.10.11.42", False),
        ("8.8.8.8", "ip", "8.8.8.8", True),
        ("fd00::1", "ip", "fd00::1", False),
        ("10.10.0.0/16", "range", "10.10.0.0/16", False),
        ("10.0.0.1-50", "range", "10.0.0.1-10.0.0.50", False),
        ("fd00::/48", "range", "fd00::/48", False),
        ("Ejemplo.HTB", "domain", "ejemplo.htb", False),
        ("*.ejemplo.htb", "domain", "*.ejemplo.htb", False),
        ("ejemplo.com", "domain", "ejemplo.com", True),
        ("srv.local", "domain", "srv.local", True),
        ("srv.internal", "domain", "srv.internal", True),
    ],
)
def test_valid_targets(value: str, kind: str, canonical: str, confirm: bool) -> None:
    target = parse_target(value)
    assert (target.kind, target.value, target.needs_confirmation) == (kind, canonical, confirm)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "hola",
        "10.10.11.300",
        "10.10.0.0/15",
        "10.10.11.5/24",
        "10.0.0.9-10.0.0.1",
        "fd00::/47",
        "127.0.0.1",
        "::",
        "224.0.0.1",
        "*.htb",
        "*.com.es",
        "*.github.io",
    ],
)
def test_invalid_targets(value: str) -> None:
    with pytest.raises(InvalidTargetError):
        parse_target(value)


def test_target_list_limit_and_repeated() -> None:
    values = [f"10.0.0.{n}" for n in range(1, MAX_TARGETS + 1)]
    assert len(parse_targets([*values, values[0]])) == MAX_TARGETS
    with pytest.raises(InvalidTargetError):
        parse_targets([*values, "10.0.1.1"])


@pytest.mark.parametrize("value", ["10.10.14.0/24", "10.10.14.1-5", "kali.htb", "127.0.0.1"])
def test_own_address_is_a_single_ip(value: str) -> None:
    assert parse_own_address(OWN) == OWN
    with pytest.raises(InvalidTargetError):
        parse_own_address(value)


def test_domains_are_exact_and_wildcards_only_cover_subdomains() -> None:
    assert SCOPE.has_domain("lab.htb")
    assert not SCOPE.has_domain("www.lab.htb")
    assert SCOPE.has_domain("dc.corp.htb")
    assert not SCOPE.has_domain("corp.htb")
    assert not SCOPE.has_domain("notcorp.htb")


# ---------------------------------------------------------------- ordinary commands


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("nmap -sV 10.10.11.42", ScopeResult.INSIDE),
        ("nmap -sV 10.10.12.5", ScopeResult.OUTSIDE),
        ("nmap 10.10.11.1-20", ScopeResult.INSIDE),
        ("nmap 10.10.10.0/23", ScopeResult.OUTSIDE),
        ("curl http://10.10.11.42/", ScopeResult.INSIDE),
        ("curl http://lab.htb/", ScopeResult.INSIDE),
        ("curl http://www.lab.htb/", ScopeResult.OUTSIDE),
        ("ping -c 1 10.10.11.42", ScopeResult.INSIDE),
        # The user's own address is no target.
        (f"nmap {OWN}", ScopeResult.OUTSIDE),
        ("nmap $IP", ScopeResult.UNCLEAR),
        ("nmap -iL hosts.txt", ScopeResult.UNCLEAR),
        ("herramienta-desconocida 10.10.11.42", ScopeResult.UNCLEAR),
        ("strings binario", ScopeResult.LOCAL),
        ("ls -la", ScopeResult.LOCAL),
    ],
)
def test_ordinary_commands(command: str, expected: ScopeResult) -> None:
    result = check(command)
    assert result.result is expected
    assert result.command == command
    assert bool(result.reasons) is (expected in (ScopeResult.OUTSIDE, ScopeResult.UNCLEAR))


def test_one_result_per_line() -> None:
    results = check_block("nmap 10.10.11.42\nnmap 10.10.12.5", SCOPE)
    assert [r.result for r in results] == [ScopeResult.INSIDE, ScopeResult.OUTSIDE]


def test_without_targets_only_local_commands_are_local() -> None:
    assert check("nmap 10.10.11.42", LabScope()).result is ScopeResult.OUTSIDE
    assert check("strings binario", LabScope()).result is ScopeResult.LOCAL


def test_removing_a_target_turns_the_command_outside() -> None:
    after = LabScope(parse_targets(["10.10.12.0/24"]))
    assert check("nmap 10.10.11.42", after).result is ScopeResult.OUTSIDE


def test_own_address_as_return_connects_to_the_users_machine() -> None:
    found = _Findings(SCOPE)
    found.host(OWN, own_ok=True)
    assert found.result("x").result is ScopeResult.OWN


# ---------------------------------------------------------------- risk


def test_sending_a_file_is_inside_but_high_risk() -> None:
    result = check("curl -T notas.txt http://10.10.11.42/")
    assert result.result is ScopeResult.INSIDE
    assert result.risk is Risk.HIGH
    assert result.warnings


def test_one_notice_joins_every_reason() -> None:
    result = CommandCheck("x", ScopeResult.UNCLEAR, reasons=("a",), risk=Risk.HIGH)
    assert result.warnings == ("a",)
    both = CommandCheck("x", ScopeResult.UNCLEAR, (), ("a",), Risk.HIGH, ("b",))
    assert both.warnings == ("a", "b")
    medium = CommandCheck("x", ScopeResult.INSIDE, (), (), Risk.MEDIUM, ("b",))
    assert medium.warnings == ()


@pytest.mark.parametrize(
    ("floor", "proposed", "expected"),
    [
        (Risk.HIGH, Risk.LOW, (Risk.HIGH, False)),
        (Risk.LOW, Risk.HIGH, (Risk.HIGH, False)),
        (Risk.MEDIUM, Risk.UNKNOWN, (Risk.MEDIUM, False)),
        (Risk.UNKNOWN, Risk.LOW, (Risk.LOW, True)),
        (Risk.UNKNOWN, Risk.UNKNOWN, (Risk.UNKNOWN, False)),
    ],
)
def test_the_model_can_only_raise_the_risk(
    floor: Risk, proposed: Risk, expected: tuple[Risk, bool]
) -> None:
    assert final_risk(floor, proposed) == expected


# ---------------------------------------------------------------- guarantees of the module


def test_no_network_nor_processes() -> None:
    banned = {"subprocess", "socket", "os", "httpx", "urllib", "http", "asyncio", "requests"}
    for path in Path(lab.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert not banned & {name.split(".")[0] for name in names}, path.name


@pytest.mark.parametrize(
    "text",
    [
        "a" * 100_000,
        "sudo " * 20_000,
        ("sudo " * 700 + "\n") * 28,
        "a " * 50_000,
        "1." * 50_000,
        "nmap x\n" * 14_000,
    ],
)
def test_large_blocks_finish_soon(text: str) -> None:
    start = time.perf_counter()
    results = check_block(text, SCOPE)
    assert time.perf_counter() - start < 2
    assert all(r.result not in (ScopeResult.INSIDE, ScopeResult.LOCAL) for r in results)


# ---------------------------------------------------------------- what the security review found


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("whatweb 10.10.11.0/24", ScopeResult.INSIDE),
        ("whatweb 10.10.11.0/16", ScopeResult.UNCLEAR),
        ("whatweb 10.10.0.0/16", ScopeResult.OUTSIDE),
        ("tar xzf copia.tar.gz", ScopeResult.LOCAL),
        ("tar cf copia.tar notas", ScopeResult.UNCLEAR),
        ("dig +short @10.10.11.42 lab.htb", ScopeResult.INSIDE),
        ("mysql -h 10.10.11.42 -u root < consultas.sql", ScopeResult.UNCLEAR),
        ("ffuf -u http://10.10.11.42/ -H 'Host: FUZZ.lab.htb' -w l.txt", ScopeResult.INSIDE),
        ("ffuf -u http://10.10.11.42/ -H 'Host: FUZZ.otro.shop' -w l.txt", ScopeResult.OUTSIDE),
        ("curl -H 'Host: otro.shop' http://10.10.11.42/", ScopeResult.OUTSIDE),
        ("curl -H 'Host: lab.htb' http://10.10.11.42/", ScopeResult.INSIDE),
        ("ffuf -u http://10.10.11.42/ -H 'Host: FUZZ.corp.htb' -w l.txt", ScopeResult.INSIDE),
        ("smbmap -H 10.10.11.42", ScopeResult.INSIDE),
        ("smbmap -H lab.htb:445", ScopeResult.INSIDE),
        ("ldapsearch -x -H ldap://10.10.12.5", ScopeResult.OUTSIDE),
        ("dig +short", ScopeResult.UNCLEAR),
        ("nmap 10.10.11.42 # puertos", ScopeResult.UNCLEAR),
        ("sqlmap -u http://10.10.11.42/?id=1 --batch", ScopeResult.UNCLEAR),
        ("sqlmap -u 'http://10.10.11.42/?id=1' --batch", ScopeResult.INSIDE),
    ],
)
def test_reviewed_commands(command: str, expected: ScopeResult) -> None:
    assert check(command).result is expected


@pytest.mark.parametrize(
    "first",
    [
        "ssh user@$IP",
        "ssh user@10.10.11.42",
        "/bin/bash",
        "otro -x",
        "nmap --otra 10.10.11.42",
        "# it's",
    ],
)
def test_what_follows_another_shell_is_unclear(first: str) -> None:
    assert check_block(f"{first}\nnmap 10.10.11.42", SCOPE)[-1].result is ScopeResult.UNCLEAR


@pytest.mark.parametrize(
    "first", ["# Escaneo de 10.10.11.42", "ls -la", "ping -c 1 $IP", "nmap <IP>"]
)
def test_what_follows_a_comment_or_a_known_program_is_checked(first: str) -> None:
    assert check_block(f"{first}\nnmap 10.10.11.42", SCOPE)[-1].result is ScopeResult.INSIDE


def test_a_comment_is_no_command() -> None:
    assert check_block("# Escaneo de 10.10.11.42", SCOPE) == ()


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.tmp' -delete",
        "scp notas.txt user@$IP:",
        "nc $IP 80 < notas.txt",
        "curl -o x http://10.10.11.42/x && bash x",
        "redis-cli -h 10.10.11.42 FLUSHALL",
        "redis-cli -h $IP FLUSHALL",
        "smbclient //$IP/datos -c 'put notas.txt'",
        "curl -o /etc/x http://$IP/",
        "nmap --script brute $IP",
        "mysql -h 10.10.11.42 -e 'DROP DATABASE x'",
        "smbclient //10.10.11.42/datos -c 'del x'",
        "scp user@10.10.11.42:x /etc/x",
        "wpscan --url http://10.10.11.42 -U admin -P claves",
    ],
)
def test_high_risk_even_if_not_understood(command: str) -> None:
    assert check(command).risk is Risk.HIGH


def test_reading_isnt_high_risk() -> None:
    for command in ("smbclient //10.10.11.42/datos -c 'ls; get x'", "nmap <objetivo> -sV"):
        assert check(command).risk is not Risk.HIGH


def test_own_address_in_an_authorized_range_is_no_target() -> None:
    scope = LabScope(parse_targets(["10.10.14.0/24"]), (OWN,))
    for target in (f"{OWN}/32", f"{OWN}-7"):
        assert check(f"nmap {target}", scope).result is ScopeResult.OUTSIDE


def test_a_network_tool_is_never_local() -> None:
    for name, tool in NETWORK_TOOLS.items():
        if not tool.needs_host:
            continue
        for option, kind in tool.values.items():
            value = "Host: x" if kind in (Kind.DATA, Kind.MAYBE_FILE) else "1"
            result = check_block(f"{name} {option} '{value}'", SCOPE)[0].result
            assert result is not ScopeResult.LOCAL, (name, option)


@pytest.mark.parametrize("value", ["0.0.0.1", "255.255.255.255", "240.0.0.0/16", "64:ff9b::1"])
def test_reserved_targets(value: str) -> None:
    with pytest.raises(InvalidTargetError):
        parse_target(value)


@pytest.mark.parametrize(
    "value",
    ["192.0.0.200-192.0.2.1", "2001:1::-2001:1::5", "192.0.2.0/24", "172.31.255.0-172.32.0.9"],
)
def test_a_range_that_is_not_all_private_asks_for_confirmation(value: str) -> None:
    assert parse_target(value).needs_confirmation


def test_link_local_asks_for_confirmation() -> None:
    assert parse_target("169.254.169.254").needs_confirmation


def test_many_ranges_finish_soon() -> None:
    scope = LabScope(parse_targets([f"10.{n * 2}.0.0/16" for n in range(16)]))
    block = "\n".join(["nmap " + "10.0-30.*.* " * 100] * 100)
    start = time.perf_counter()
    results = check_block(block, scope)
    assert time.perf_counter() - start < 2
    assert all(r.result is not ScopeResult.INSIDE for r in results)
