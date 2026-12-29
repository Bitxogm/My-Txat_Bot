"""Whether a suggested command stays inside of what the lab authorizes, and how risky it is.

It fails closed: ``INSIDE``, ``OWN`` and ``LOCAL`` have to be proved, and anything else is
``UNCLEAR``. ``INSIDE`` says that the hosts are authorized, not that the command is safe: a hostile
target can get the model to suggest one that sends it the user's files. The risk covers that.

It reads the text, not what happens when it runs: redirects, DNS answers, downloaded scripts and
the configuration of the machine are out of its reach.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from itertools import product

from app.domain.lab.reverse_shells import reverse_shell_address
from app.domain.lab.shell import (
    MAX_COMMAND_CHARS,
    SimpleCommand,
    UnclearCommandError,
    Word,
    read_line,
)
from app.domain.lab.targets import IPAddress, LabScope, parse_domain, parse_ip, parse_range
from app.domain.lab.tools import (
    DANGEROUS,
    INTERPRETERS,
    LOCAL_TOOLS,
    NETWORK_TOOLS,
    NMAP_LOUD_SCRIPT,
    NMAP_SCRIPT,
    REDIS_CONNECTS,
    REDIS_READS,
    SAFE_PROGRAMS,
    SHELL_OPTIONS,
    SMB_READS,
    SQL_CHANGES,
    SSH_SAFE_OPTIONS,
    STATE_CHANGERS,
    WRAPPERS,
    Kind,
    Risk,
    Tool,
)
from app.domain.text import clean_text

MAX_BLOCK_CHARS = 100_000
MAX_BLOCK_LINES = 200
_MAX_WRAPPERS = 4
_MAX_NMAP_SPANS = 256  # for a whole line: it stops a slow one


class ScopeResult(Enum):
    """Where a command goes."""

    INSIDE = "inside"
    OWN = "own"
    OUTSIDE = "outside"
    UNCLEAR = "unclear"
    LOCAL = "local"


@dataclass(frozen=True, slots=True)
class CommandCheck:
    """What the code knows about a command.

    Attributes:
        command: The exact text that was checked, and the only one that may be copied.
        result: Where it goes.
        hosts: The hosts behind the result (the ones that aren't authorized, if any).
        reasons: Why it is outside or unclear, for the user.
        risk: The least risk it has, or ``UNKNOWN`` if the table says nothing.
        risk_reasons: Why.
        notes: Other things to know (it follows redirects).
    """

    command: str
    result: ScopeResult
    hosts: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    risk: Risk = Risk.UNKNOWN
    risk_reasons: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def warnings(self) -> tuple[str, ...]:
        """Everything the user has to confirm before copying it, together in one notice. Empty if
        there is nothing to confirm."""
        high = self.risk_reasons if self.risk is Risk.HIGH else ()
        return (*self.reasons, *high)


_RISK_ORDER = {Risk.UNKNOWN: 0, Risk.LOW: 1, Risk.MEDIUM: 2, Risk.HIGH: 3}


def final_risk(floor: Risk, proposed: Risk) -> tuple[Risk, bool]:
    """The risk to show: the model may raise the one of the table, never lower it.

    Args:
        floor: The one of the table (:attr:`CommandCheck.risk`).
        proposed: The one the model says.

    Returns:
        The risk, and whether it is only the model's word.
    """
    if _RISK_ORDER[proposed] > _RISK_ORDER[floor]:
        return proposed, floor is Risk.UNKNOWN
    return floor, False


# ---------------------------------------------------------------- hosts named in any text

_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{1,15}://[^\s'\"<>`|;]{1,2000}")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,2}(?!\w))?(?!\d|\.\w)")
_IPV6 = re.compile(r"(?<![\w:.])[0-9A-Fa-f:]{5,39}(?![\w:.])")
# Only the usual endings: in data, "linpeas.sh" or "backup.zip" are files.
_NAME = re.compile(
    r"(?<![\w.-])((?:[a-z0-9_-]{1,63}\.){1,6}(?:htb|thm|test|lab|local|internal|com|net|org|io|es"
    r"|eu|dev|app|info|xyz|me|co|uk|de|fr|ru|cn|cloud|site|online))(?![\w-]|\.\w)",
    re.IGNORECASE,
)
_AUTHORITY = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,15})://([^/?#]*)(.*)", re.DOTALL)
_SCHEMES = frozenset(
    "http https ftp ftps ws wss ldap ldaps smb ssh sftp rdp mysql redis socks4 socks4a socks5"
    " socks5h telnet imap imaps pop3 pop3s smtp smtps mssql postgres vnc winrm http-get http-head"
    " http-post-form https-post-form http-get-form https-get-form snmp".split()
)

_SENSITIVE = re.compile(
    r"\.ssh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)\b|/etc/(?:shadow|sudoers|passwd)|\.aws\b|\.gnupg\b"
    r"|\.kube\b|\.netrc\b|\.pgpass\b|\.git-credentials\b|\.(?:bash|zsh)_history\b|\.env\b"
    r"|\.mozilla\b|\.config\b|\.docker\b|\.ovpn\b|\.kdbx\b"
)
_SENDS = "Envía un fichero o datos de tu equipo"
_DESTROYS = "Borra datos de tu equipo"
_RUNS_RECEIVED = "Ejecuta en tu equipo algo recibido"
_CHANGES = "Puede cambiar o borrar datos del objetivo"
_OUTSIDE_FOLDER = "Escribe fuera de la carpeta de trabajo"
_REVERSE_SHELL = "Abre una shell"


def _split_port(value: str) -> tuple[str, bool]:
    """The host of ``host[:port]`` and whether the port is well formed."""
    if value.startswith("["):
        host, bracket, port = value[1:].partition("]")
        good = bool(bracket) and ":" in host and re.fullmatch(r"(?::\d{1,5})?", port) is not None
        return host, good
    if value.count(":") > 1:
        return value, True
    host, colon, port = value.partition(":")
    return host, not colon or re.fullmatch(r"\d{1,5}", port) is not None


@dataclass
class _Findings:
    """What is known of a line so far."""

    scope: LabScope
    inside: list[str] = field(default_factory=list)
    own: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    unclear: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    risks: list[tuple[Risk, str]] = field(default_factory=list)
    spans_left: int = _MAX_NMAP_SPANS

    def high(self, reason: str) -> None:
        self.risks.append((Risk.HIGH, reason))

    def named(self) -> int:
        """How many hosts, or reasons not to be sure of them, there are so far."""
        return len(self.inside) + len(self.own) + len(self.outside) + len(self.unclear)

    def _span(self, first: IPAddress, last: IPAddress, text: str) -> None:
        own = first == last and self.scope.is_own(first)
        good = not own and self.scope.has_span(first, last)
        (self.inside if good else self.outside).append(text)

    def host(self, text: str, own_ok: bool = False) -> None:
        """A host the command connects to, without port."""
        ip = parse_ip(text)
        if ip is not None:
            if ip.is_loopback or ip.is_unspecified:
                self.unclear.append("Apunta a tu propio equipo, quizá a un túnel hacia otro")
            elif self.scope.is_own(ip):
                (self.own if own_ok else self.outside).append(text)
            else:
                self._span(ip, ip, text)
            return
        last_label = text.lower().rstrip(".").rpartition(".")[2]
        if not text or last_label.isdigit() or last_label.startswith("0x"):
            self.unclear.append("La dirección no está en su forma normal")
            return
        name = parse_domain(text)
        if name is None:
            self.unclear.append("Nombra un equipo que no se puede comprobar")
        else:
            (self.inside if self.scope.has_domain(name) else self.outside).append(name)

    def host_port(self, text: str, own_ok: bool = False) -> None:
        """``host[:port]``."""
        host, good = _split_port(text)
        if good:
            self.host(host, own_ok)
        else:
            self.unclear.append("El puerto no es un número")

    def user_host(self, text: str, own_ok: bool = False) -> None:
        """``[user@]host[:port]``."""
        user, at, host = text.rpartition("@")
        if at and "@" in user:
            self.unclear.append("La dirección tiene más de una «@»")
        else:
            self.host_port(host, own_ok)

    def url(self, text: str, own_ok: bool = False) -> None:
        """A URL, with ``http`` as the scheme if it has none."""
        match = _AUTHORITY.fullmatch(text if "://" in text else f"http://{text}")
        if match is None or match[1].lower() not in _SCHEMES:
            self.unclear.append("La dirección web no se entiende")
            return
        authority, rest = match[2], match[3]
        # Each program reads these in its own way, and could connect to another host.
        if re.search(r"[\\\s%{}]", authority):
            self.unclear.append("La dirección web tiene caracteres que cada programa lee distinto")
            return
        self.user_host(authority, own_ok)
        self.data(rest)

    def data(self, text: str) -> None:
        """Text that isn't a destination, but may name hosts (a payload, a header)."""
        for match in _URL.finditer(text):
            authority = _AUTHORITY.fullmatch(match[0])
            host = _split_port(authority[2].rpartition("@")[2])[0] if authority else ""
            ip, name = parse_ip(host), parse_domain(host)
            if ip is None and name is not None and not self.scope.has_domain(name):
                self.outside.append(name)
            elif ip is None and name is None:
                self.unclear.append("Contiene una dirección web que no se puede comprobar")
        for match in _IPV4.finditer(text):
            self._named(match[1], match[2])
        for match in _IPV6.finditer(text):
            if match[0].count(":") > 1:
                self._named(match[0], None)
        for match in _NAME.finditer(text):
            name = match[1].lower()
            if self.scope.has_domain(name):
                self.inside.append(name)
            else:
                self.unclear.append(f"Nombra {name}, que no está en los objetivos")

    def _named(self, address: str, prefix: str | None) -> None:
        ip = parse_ip(address)
        if ip is None or ip.is_loopback or ip.is_unspecified or address.startswith("255."):
            return
        if prefix is not None and (ends := parse_range(address + prefix)) is not None:
            self._span(*ends, address + prefix)
        elif self.scope.is_own(ip):
            self.own.append(address)
        else:
            self._span(ip, ip, address)

    def writes(self, path: str) -> None:
        """A file it writes."""
        if path in ("-", "/dev/null", "/dev/stdout", "/dev/stderr"):
            return
        if ".." in path.split("/") or (path.startswith(("/", "~")) and path[:5] != "/tmp/"):  # noqa: S108
            self.high(_OUTSIDE_FOLDER)

    def reads(self, path: str) -> None:
        """A file whose content may end up in the target."""
        if "://" in path:  # some tools download it
            self.url(path)
        if _SENSITIVE.search(path):
            self.high("Usa un fichero con tus claves o credenciales")

    def result(self, command: str) -> CommandCheck:
        reasons: list[str] = []
        hosts: list[str] = []
        if self.outside:
            result, hosts = ScopeResult.OUTSIDE, self.outside
            reasons = [f"No está autorizado: {host}" for host in dict.fromkeys(hosts)][:5]
        elif self.unclear:
            result = ScopeResult.UNCLEAR
        elif self.inside:
            result, hosts = ScopeResult.INSIDE, self.inside
        elif self.own:
            result, hosts = ScopeResult.OWN, self.own
        else:
            result = ScopeResult.LOCAL
        risk = max((risk for risk, _ in self.risks), key=_RISK_ORDER.__getitem__, default=None)
        return CommandCheck(
            command=command,
            result=result,
            hosts=tuple(dict.fromkeys(hosts)),
            reasons=tuple(dict.fromkeys((*reasons, *self.unclear))),
            risk=risk or Risk.UNKNOWN,
            risk_reasons=tuple(dict.fromkeys(why for level, why in self.risks if level is risk)),
            notes=tuple(dict.fromkeys(self.notes)),
        )


# ---------------------------------------------------------------- values with their own notation


def _nmap_target(found: _Findings, text: str) -> None:
    octets = text.split(".")
    if len(octets) != 4 or not re.fullmatch(r"[\d.,*-]+", text):
        if "/" in text:
            ends = parse_range(text)
            if ends is None:
                found.unclear.append("El rango no está en su forma normal")
            else:
                found._span(*ends, text)
        else:
            found.host(text)
        return
    if re.fullmatch(r"[\d.]+", text):
        found.host(text)
        return
    parts: list[list[tuple[int, int]]] = []
    for octet in octets:
        ranges = []
        for part in octet.split(","):
            match = re.fullmatch(r"(0|[1-9]\d{0,2})(?:-(0|[1-9]\d{0,2}))?", part)
            low, high = (0, 255) if part == "*" else (-1, -1)
            if match:
                low, high = int(match[1]), int(match[2] or match[1])
            if not 0 <= low <= high <= 255:
                found.unclear.append("El rango no está en su forma normal")
                return
            ranges.append((low, high))
        parts.append(ranges)

    def size(ranges: list[tuple[int, int]]) -> int:
        return sum(high - low + 1 for low, high in ranges)

    first = parse_ip(".".join(str(min(low for low, _ in ranges)) for ranges in parts))
    last = parse_ip(".".join(str(max(high for _, high in ranges)) for ranges in parts))
    if first is not None and last is not None:
        if first == last or found.scope.has_span(first, last):
            found._span(first, last, text)
            return
    if any(ip is None or not found.scope.has_span(ip, ip) for ip in (first, last)):
        found.outside.append(text)
        return
    found.spans_left -= size(parts[0]) * size(parts[1]) * size(parts[2]) * len(parts[3])
    if found.spans_left < 0:
        found.unclear.append("El rango es demasiado grande para comprobarlo")
        return
    values = [[n for low, high in ranges for n in range(low, high + 1)] for ranges in parts[:3]]
    for a, b, c in product(*values):
        for low, high in parts[3]:
            start, end = parse_ip(f"{a}.{b}.{c}.{low}"), parse_ip(f"{a}.{b}.{c}.{high}")
            if start is None or end is None or not found.scope.has_span(start, end):
                found.outside.append(text)
                return
    found.inside.append(text)


def _decoys(found: _Findings, text: str) -> None:
    for decoy in text.split(","):
        if decoy.startswith("RND"):
            found.unclear.append("Usa direcciones al azar de otras personas")
        elif decoy != "ME":
            found.host(decoy, own_ok=True)


def _nmap_scripts(found: _Findings, text: str) -> None:
    for script in text.split(","):
        if not NMAP_SCRIPT.fullmatch(script):
            found.unclear.append("Incluye scripts de nmap que pueden consultar a terceros")
        elif NMAP_LOUD_SCRIPT.fullmatch(script):
            found.high("Scripts de ataque de nmap")


def _forward(found: _Findings, text: str) -> None:
    # [bind:]port:host:port. The host is seen from the other end: localhost is the server itself.
    match = re.fullmatch(r"(?:([\w.*]*):)?\d{1,5}:([\w.-]+|\[[0-9A-Fa-f:]+\]):\d{1,5}", text)
    if match is None:
        found.unclear.append("El túnel no se entiende")
        return
    if match[1] not in (None, "127.0.0.1", "localhost"):
        found.high("Abre el túnel a toda tu red")
    if match[2] not in ("127.0.0.1", "localhost", "[::1]"):
        found.host(match[2].strip("[]"))


def _dynamic(found: _Findings, text: str) -> None:
    match = re.fullmatch(r"(?:([\w.*]*):)?\d{1,5}", text)
    if match is None:
        found.unclear.append("El túnel no se entiende")
    elif match[1] not in (None, "127.0.0.1", "localhost"):
        found.high("Abre el túnel a toda tu red")


def _connect_to(found: _Findings, text: str) -> None:
    match = re.fullmatch(r"([\w.-]*):(\d*):([\w.-]*|\[[0-9A-Fa-f:]+\]):(\d*)", text)
    if match is None:
        found.unclear.append("No se entiende a dónde conecta")
    elif match[3]:
        found.host(match[3].strip("[]"), own_ok=True)


def _resolve(found: _Findings, text: str) -> None:
    match = re.fullmatch(r"\+?([\w.-]+):\d{1,5}:([\w.:,\[\]]+)", text)
    if match is None:
        found.unclear.append("No se entiende a dónde conecta")
        return
    for address in match[2].split(","):
        found.host(address.strip("[]"), own_ok=True)


def _service(found: _Findings, text: str) -> None:
    if "://" not in text:
        found.host(text)
        return
    found.url(text)
    if re.search(r"[\d\]]/\d{1,3}$", text):
        found.unclear.append("Puede ser un rango de equipos")


def _url_or_range(found: _Findings, text: str) -> None:
    if not re.fullmatch(r"[\d.]+/\d+|[0-9A-Fa-f:]+:[0-9A-Fa-f:]*/\d+", text):
        found.url(text)
    elif (ends := parse_range(text)) is None:
        found.unclear.append("El rango no está en su forma normal")
    else:
        found._span(*ends, text)


def _share(found: _Findings, text: str) -> None:
    path = text.replace("\\", "/")
    host = path[2:].partition("/")[0] if path.startswith("//") else path
    found.host(host)


_DIG_OPTION = re.compile(
    r"\+(?:(?:no)?(?:short|all|answer|authority|additional|question|comments|cmd|stats|tcp|vc"
    r"|recurse|multiline|dnssec|ttlid)|(?:time|timeout|tries|retry|bufsize)=\d+)"
)
_PAYLOAD_DATA = frozenset("LPORT RPORT LURI EXITFUNC CMD EXEC USER PASS".split())


def _dig(found: _Findings, text: str) -> None:
    if text.startswith("+"):
        if not _DIG_OPTION.fullmatch(text):
            found.unclear.append("Pregunta a otros servidores")
    elif text.startswith("@"):
        found.host(text[1:])
    elif not re.fullmatch(r"(?:A|AAAA|ANY|AXFR|CNAME|MX|NS|PTR|SOA|SRV|TXT)", text.upper()):
        found.host(text)


def _payload(found: _Findings, text: str) -> None:
    key, equals, value = text.partition("=")
    if not equals or not re.fullmatch(r"\w+", key):
        found.unclear.append("No se entiende un argumento")
    elif key.upper() == "LHOST":
        found.host(value, own_ok=True)
    elif "HOST" in key.upper():
        found.host(value)
    elif key.upper() in _PAYLOAD_DATA:
        found.data(value)
    else:
        found.unclear.append("No se entiende un argumento")


def _ssh_option(found: _Findings, text: str) -> None:
    key = re.split(r"[=\s]", text, maxsplit=1)[0].lower()
    if key not in SSH_SAFE_OPTIONS:
        found.unclear.append("Cambia a dónde conecta SSH o qué ejecuta")


def _smb_commands(found: _Findings, text: str) -> None:
    if "!" in text:
        found.unclear.append("Ejecuta un comando en tu equipo")
    for command in text.split(";"):
        words = re.findall(r"\"[^\"]*\"|\S+", command)
        if not words:
            continue
        action = words[0].lower()
        if action in ("put", "mput", "reput"):
            found.high(_SENDS)
        elif action not in SMB_READS:
            found.high(_CHANGES)
        elif action == "lcd":
            found.writes(" ".join(words[1:]).strip("\"'"))
        elif action == "get" and len(words) > 2:
            found.writes(words[-1].strip("\"'"))
    found.data(text)


def _sql(found: _Findings, text: str) -> None:
    if re.search(r"\\|\b(?:system|source|local|connect|pager|tee|edit)\b", text, re.IGNORECASE):
        found.unclear.append("Puede conectar a otro servidor o ejecutar comandos en tu equipo")
    if SQL_CHANGES.search(text):
        found.high(_CHANGES)
    found.data(text)


def _shell(found: _Findings, text: str) -> None:
    found.high("Da una shell del equipo que lo ejecuta")
    if not re.fullmatch(r"(?:/usr)?/bin/(?:ba|da|z)?sh", text):
        found.unclear.append("Ejecuta un comando que no se ha podido comprobar")


def _maybe_file(found: _Findings, text: str) -> None:
    # curl reads a file with "@file" and, in --data-urlencode, also with "name@file".
    if re.match(r"[^=]*@", text):
        found.high(_SENDS)
    found.data(text)


def _form(found: _Findings, text: str) -> None:
    if re.match(r"[^=]*=\s*[@<(]", text):
        found.high(_SENDS)
    found.data(text)


def _wordlist(found: _Findings, text: str) -> None:
    for name in text.split(","):
        found.reads(name)


def _credential(found: _Findings, text: str) -> None:
    if "/" in text or text.endswith((".txt", ".lst")):
        found.high("Prueba una lista de credenciales: puede bloquear cuentas")
    found.reads(text)


def _scp_path(found: _Findings, text: str) -> None:
    if text.startswith("scp://"):
        found.unclear.append("No se entiende a dónde conecta")
    elif re.match(r"[^/]*:", text):  # a colon before any slash: a remote path
        host = text[: text.index("]:") + 1] if "]:" in text else text.partition(":")[0]
        found.user_host(host, own_ok=True)
    else:
        found.reads(text)


def _pattern(pattern: str, reason: str) -> Callable[[_Findings, str], None]:
    def check(found: _Findings, text: str) -> None:
        if not re.fullmatch(pattern, text):
            found.unclear.append(reason)

    return check


def _each(check: Callable[[_Findings, str], None]) -> Callable[[_Findings, str], None]:
    def check_all(found: _Findings, text: str) -> None:
        for part in text.split(","):
            check(found, part)

    return check_all


_NOT_A_NUMBER = "Un valor no es el que se espera"
_CHECKS: Mapping[Kind, Callable[[_Findings, str], None]] = {
    Kind.HOST: _Findings.host_port,
    Kind.HOST_LIST: _each(_Findings.host_port),
    Kind.NMAP: _nmap_target,
    Kind.DECOYS: _decoys,
    Kind.USER_HOST: _Findings.user_host,
    Kind.USER_HOST_LIST: _each(_Findings.user_host),
    Kind.REMOTE_PATH: _scp_path,
    Kind.SHARE: _share,
    Kind.URL: _Findings.url,
    Kind.URL_LIST: _each(_Findings.url),
    Kind.URL_OR_RANGE: _url_or_range,
    Kind.SERVICE: _service,
    Kind.DIG: _dig,
    Kind.FORWARD: _forward,
    Kind.DYNAMIC: _dynamic,
    Kind.CONNECT_TO: _connect_to,
    Kind.RESOLVE: _resolve,
    Kind.PAYLOAD: _payload,
    Kind.SCRIPTS: _nmap_scripts,
    Kind.SSH_OPTION: _ssh_option,
    Kind.SMB_COMMANDS: _smb_commands,
    Kind.SQL: _sql,
    Kind.PORT: _pattern(r"\d{1,5}(?:[-,]\d{1,5})*", _NOT_A_NUMBER),
    Kind.NUMBER: _pattern(
        r"\d+(?:\.\d+)?[a-zA-Z]{0,2}|(?:polite|normal|aggressive|insane)", _NOT_A_NUMBER
    ),
    Kind.DATA: _Findings.data,
    Kind.MAYBE_FILE: _maybe_file,
    Kind.FORM: _form,
    Kind.WORDLIST: _wordlist,
    Kind.CREDENTIAL: _credential,
    Kind.FILE: _Findings.reads,
    Kind.WRITE: _Findings.writes,
    Kind.SEND: lambda found, _: found.high(_SENDS),
    Kind.SHELL: _shell,
    Kind.PLUGINS: _pattern(r"\+?\w+(?:,\w+)*", "Carga código que no se ha podido comprobar"),
    Kind.IGNORED: lambda found, _: None,
}
_DESTINATIONS = frozenset(
    {
        Kind.HOST,
        Kind.NMAP,
        Kind.USER_HOST,
        Kind.REMOTE_PATH,
        Kind.SHARE,
        Kind.URL,
        Kind.URL_OR_RANGE,
        Kind.SERVICE,
        Kind.DIG,
    }
)
_OWN_AWARE = frozenset({Kind.HOST, Kind.USER_HOST, Kind.URL})
# Keys the tool uses to sign in: they don't leave the machine.
_HEADERS = frozenset({"-H", "--header", "--headers"})
_IDENTITY = frozenset({"-i", "-E", "--cert", "--key", "--private-key", "-k", "--priv-key"})


# ---------------------------------------------------------------- arguments


@dataclass(frozen=True, slots=True)
class _Argument:
    kind: Kind
    value: Word
    option: str | None = None


def _read_option(tool: Tool, text: str) -> tuple[list[str], str | None, str | None]:
    """The flags of a word, the option with a value that ends it, and its value if it is glued.

    Raises:
        UnclearCommandError: The table doesn't know it whole.
    """
    if text in tool.refused:
        raise UnclearCommandError(tool.refused[text])
    if text in tool.flags:
        return [text], None, None
    if text in tool.values:
        return [], text, None
    if tool.glued is not None and tool.glued.fullmatch(text):
        return [], None, None
    name, equals, value = text.partition("=")
    if equals and (name.startswith("--") or not tool.clusters):
        if name in tool.refused:
            raise UnclearCommandError(tool.refused[name])
        if name in tool.values:
            return [], name, value
    elif tool.clusters and not text.startswith("--"):
        flags = []
        for position, letter in enumerate(text[1:], start=1):
            option = f"-{letter}"
            if option in tool.refused:
                raise UnclearCommandError(tool.refused[option])
            if option in tool.values:
                return flags, option, text[position + 1 :] or None
            if option not in tool.flags:
                break
            flags.append(option)
        else:
            return flags, None, None
    raise UnclearCommandError("Usa una opción que no se ha podido comprobar")


def _arguments(tool: Tool, words: list[Word]) -> tuple[list[str], list[_Argument]]:
    """The options present, and every value with its kind."""
    present: list[str] = []
    found: list[_Argument] = []
    plain: list[Word] = []
    position = 0
    only_arguments = False
    while position < len(words):
        word = words[position]
        position += 1
        if only_arguments or not word.text.startswith("-") or word.text == "-":
            plain.append(word)
            continue
        if word.glob:
            raise UnclearCommandError("Usa un comodín en una opción")
        if word.text == "--":
            only_arguments = True
            continue
        flags, option, value = _read_option(tool, word.text)
        present += [
            *flags,
            *([option] if option else []),
            *([] if flags or option else [word.text]),
        ]
        if option is None:
            continue
        if value is not None:
            found.append(_Argument(tool.values[option], Word(value), option))
            continue
        if position >= len(words):
            raise UnclearCommandError("A una opción le falta su valor")
        following = words[position]
        position += 1
        if following.text.startswith("-") and following.text != "-" and not tool.dash_values:
            raise UnclearCommandError("A una opción le falta su valor")
        found.append(_Argument(tool.values[option], following, option))
    if len(plain) > len(tool.args) and not (tool.more_args and tool.args):
        raise UnclearCommandError("Tiene más argumentos de los que se han podido comprobar")
    for index, word in enumerate(plain):
        found.append(_Argument(tool.args[min(index, len(tool.args) - 1)], word))
    return present, found


def _check_values(
    found: _Findings, tool: Tool, arguments: Iterable[_Argument], local: bool
) -> None:
    for argument in arguments:
        text = argument.value.text
        if re.search(r"/dev/(?:tcp|udp)\b|/inet[46]?/", text):
            found.unclear.append("Abre una conexión desde el shell")
        if argument.value.glob and not local and argument.kind is not Kind.NMAP:
            found.unclear.append(
                "La dirección lleva «?», «*» o «[»: ponla entre comillas"
                if argument.kind is Kind.URL
                else "Usa un comodín que depende de los ficheros que haya"
            )
        # It chooses the site inside of a server that is checked apart: it has to be authorized too.
        if (
            argument.option in _HEADERS
            and argument.kind in (Kind.DATA, Kind.MAYBE_FILE)
            and (site := re.fullmatch(r"(?i:host):\s*(\S+)", text))
        ):
            domain = site[1].removeprefix("FUZZ.")
            if domain == site[1] or not found.scope.has_domain(f"fuzz.{domain}"):
                found.host_port(domain)
            continue
        if argument.kind is Kind.FILE and argument.option in _IDENTITY:
            continue
        if argument.kind in _OWN_AWARE and tool.own_as_target:
            check = {
                Kind.HOST: found.host_port,
                Kind.USER_HOST: found.user_host,
                Kind.URL: found.url,
            }[argument.kind]
            check(text, own_ok=True)
        elif local and argument.kind is Kind.FILE:
            if "://" in text:
                found.data(text)
        else:
            _CHECKS[argument.kind](found, text)


# ---------------------------------------------------------------- commands


_NETCATS = frozenset({"nc", "netcat", "ncat"})


def _program_name(word: Word) -> str:
    """The name of the program, without the path if it is one of the system's."""
    name = re.sub(r"^/(?:usr/(?:local/)?)?s?bin/", "", word.text)
    if word.glob or not re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
        raise UnclearCommandError("No es un programa conocido")
    return name


def _unwrap(words: list[Word]) -> list[Word]:
    """The command inside of sudo or timeout."""
    for _ in range(_MAX_WRAPPERS):
        if len(words) < 2 or words[0].text not in WRAPPERS:
            return words
        argument = WRAPPERS[words[0].text]
        words = words[1:]
        if argument is not None:
            if not argument.fullmatch(words[0].text) or len(words) < 2:
                raise UnclearCommandError("Usa una opción que no se ha podido comprobar")
            words = words[1:]
    raise UnclearCommandError("Usa un programa que no se ha podido comprobar")


def _find_tool(name: str, words: list[Word]) -> tuple[Tool | None, list[Word], bool]:
    """The entry of the table, its arguments, and whether it is a local program."""
    if name in LOCAL_TOOLS:
        return LOCAL_TOOLS[name], words[1:], True
    if name in NETWORK_TOOLS:
        return NETWORK_TOOLS[name], words[1:], False
    if len(words) > 1 and (tool := NETWORK_TOOLS.get(f"{name} {words[1].text}")) is not None:
        return tool, words[2:], False
    return None, words[1:], False


def _check_local(name: str, words: list[Word], arguments: list[_Argument]) -> None:
    """What the table can't say of a local program."""
    if (safe := SAFE_PROGRAMS.get(name)) is not None:
        program = next((a.value.text for a in arguments if a.option is None), None)
        if program is None or not safe.fullmatch(program):
            raise UnclearCommandError(f"El programa de {name} podría ejecutar otros comandos")
    # "tar xf host:file" connects to the host.
    if name == "tar" and any(":" in word.text for word in words):
        raise UnclearCommandError("El fichero podría estar en otro equipo")


def _check_network(
    found: _Findings, name: str, tool: Tool, present: list[str], arguments: list[_Argument]
) -> None:
    """What the table can't say of a network tool."""
    values = [(a.option, a.value.text) for a in arguments if a.option is not None]
    plain = [a.value.text for a in arguments if a.option is None]
    if tool.changes_state and "-l" in present and name in _NETCATS:
        found.unclear.append("Espera conexiones en tu equipo: no se sabe de quién")
        return
    if any(option == "--script-args" and "newtargets" in value for option, value in values):
        found.unclear.append("Añade objetivos nuevos sobre la marcha")
    if name == "curl":
        for option, value in values:
            if option in ("-b", "--cookie") and "=" not in value:
                found.high(_SENDS)
            if option in ("-w", "--write-out") and "%output" in value:
                found.unclear.append("Escribe en un fichero que no se ha podido comprobar")
    if name == "redis-cli" and plain:
        action = plain[0].lower()
        if action in REDIS_CONNECTS:
            found.unclear.append("Hace que el servidor conecte a otro")
        elif action not in REDIS_READS:
            found.high(_CHANGES)
    # A keyword of the wordlist in the host: the list decides where it connects.
    keywords = ["FUZZ"]
    for option, value in values:
        if option in ("-w", "--wordlist"):
            keywords += [part.rpartition(":")[2] for part in value.split(",") if ":" in part]
    for argument in arguments:
        text = argument.value.text
        if argument.kind is Kind.URL:
            match = _AUTHORITY.match(text if "://" in text else f"http://{text}")
            if match and any(keyword and keyword in match[2] for keyword in keywords):
                found.unclear.append("El equipo depende de una lista de palabras")
    if name == "scp":
        remote = [bool(re.match(r"[^/]*:", path)) for path in plain]
        if remote and remote[-1] and not all(remote):
            found.high(_SENDS)
        elif remote and not remote[-1]:
            found.writes(plain[-1])
    if tool.needs_host and not any(argument.kind in _DESTINATIONS for argument in arguments):
        raise UnclearCommandError("No dice a qué equipo se conecta")


def _check_simple(found: _Findings, command: SimpleCommand, previous: list[str]) -> str:
    """Check one program, adding what it finds. Returns its name."""
    for redirection in command.redirections:
        if re.search(r"/dev/(?:tcp|udp)\b", redirection.path):
            found.unclear.append("Abre una conexión desde el shell")
            found.high(_REVERSE_SHELL + " o una conexión sin programa")
        elif redirection.writes:
            found.writes(redirection.path)
    words = _unwrap(command.words)
    if re.match(r"[A-Za-z_]\w*\+?=", words[0].text):
        raise UnclearCommandError("Cambia variables que otros programas usan")
    name = _program_name(words[0])
    if name in DANGEROUS or name.startswith("mkfs"):
        found.high(DANGEROUS.get(name, "Puede borrar un disco"))
    if name in INTERPRETERS and command.piped:
        found.high(_RUNS_RECEIVED)
    tool, rest, local = _find_tool(name, words)
    from_file = any(not redirection.writes for redirection in command.redirections)
    if command.text_input is not None:
        from_file = True
        found.data(command.text_input)
    sends = from_file or (command.piped and any(p not in ("echo", "printf") for p in previous))
    if not local and sends and name not in INTERPRETERS:
        found.high(_SENDS)
    if tool is None:
        if name in INTERPRETERS:
            raise UnclearCommandError("Ejecuta código que no se ha podido comprobar")
        if name in STATE_CHANGERS:
            raise UnclearCommandError("Cambia la terminal o abre otra")
        raise UnclearCommandError("Usa un programa que no se ha podido comprobar")
    # These read their orders from there, and one may connect to another host.
    if tool.changes_state and name not in _NETCATS and (from_file or command.piped):
        found.unclear.append("Lee órdenes de un fichero o de otro programa")
    if name == "tar" and rest and not rest[0].text.startswith("-"):
        # Its first argument is a group of options, even without a dash.
        if not re.fullmatch(r"[xt][zjJv]{0,3}f", rest[0].text):
            raise UnclearCommandError("Usa una opción que no se ha podido comprobar")
        rest = rest[1:]
    present, arguments = _arguments(tool, rest)
    if name == "cp":  # only the last one is written
        arguments = [*(a for a in arguments[:-1] if a.option), *arguments[-1:]]
    found.risks.append((tool.risk, tool.why))
    for option in present:
        if option in tool.risky:
            found.high(tool.risky[option])
        if option in tool.notes:
            found.notes.append(tool.notes[option])
    if tool.note:
        found.notes.append(tool.note)
    before = found.named()
    _check_values(found, tool, arguments, local)
    if not local and tool.needs_host and found.named() == before:
        found.unclear.append("No dice a qué equipo se conecta")
    if local:
        _check_local(name, rest, arguments)
    else:
        _check_network(found, name, tool, present, arguments)
    return name


_FETCH = re.compile(r"\b(?:curl|wget|nc|ncat|netcat|fetch)\b")
_PIPE_TO_SHELL = re.compile(
    rf"\|\s{{0,20}}(?:sudo\s{{1,20}})?(?:/\w{{1,10}}){{0,3}}/?(?:{'|'.join(sorted(INTERPRETERS))})\b"
)
_NETWORK_WORD = re.compile(
    rf"\b(?:{'|'.join(sorted({name.split()[0] for name in NETWORK_TOOLS}))}|socat|openssl|rsync"
    r"|sftp|tftp|requests|urllib|socket)\b|/dev/(?:tcp|udp)\b"
)
_SEND_OPTION = re.compile(
    r"(?:-d|--data(?:-\w{1,10})?|--json|-F|--form)[\s=]{0,5}['\"]?(?:\w{1,40}=)?@"
    r"|--(?:post|body|upload)-file\b|\s-T\s|\$\((?:\s{0,5}<|\s{0,5}(?:cat|tar|base64|gzip)\b)"
    r"|`(?:cat|tar|base64)\b"
)
_DANGEROUS_WORD = re.compile(
    rf"(?:^|[\s;|&(`'\"/])({'|'.join(sorted(DANGEROUS))}|mkfs(?:\.\w{{1,10}})?)\s"
)
_CONNECTS = re.compile(
    r"/dev/(?:tcp|udp)\b|\bfsockopen\b|\bpty\.spawn\b|\bos\.dup2\b|\binet_aton\b"
)
_FROM_THE_NET = re.compile(r"(?:<\(|\$\(|`)\s{0,5}(?:curl|wget)\b")


_RUNS_NEXT = re.compile(
    rf"[;&|\n]\s{{0,20}}(?:sudo\s{{1,20}})?(?:\./|(?:/\w{{1,10}}){{0,3}}/?"
    rf"(?:{'|'.join(sorted(INTERPRETERS))})\b)"
)
_PLACEHOLDER = re.compile(r"<[\w .-]{1,40}>")
_INPUT_FILE = re.compile(r"(?<![<\w])<(?![<(&])\s{0,20}[^\s<>(]")
_OUTPUT_FILE = re.compile(r">{1,2}\|?\s{0,20}([^\s<>&|;()]{1,4000})")


def _scan_risk(found: _Findings, text: str) -> None:
    """The least risk of the known tools of a command that wasn't understood. A low one isn't
    said: it hasn't been proved."""
    text = _PLACEHOLDER.sub("X", text)
    for match in _OUTPUT_FILE.finditer(text):
        found.writes(match[1])
    for part in re.split(r"[;&|\n]+", text):
        words = [Word(word.strip("'\"")) for word in part.split()]
        try:
            words = _unwrap(words)
            name = _program_name(words[0]) if words else ""
        except UnclearCommandError:
            continue
        tool, rest, local = _find_tool(name, words)
        if name == "find" and any(word.text == "-delete" for word in rest):
            found.high(_DESTROYS)
        if tool is None:
            continue
        if tool.risk is not Risk.LOW:
            found.risks.append((tool.risk, tool.why))
        for word in rest:
            option = word.text.partition("=")[0] if word.text.startswith("--") else word.text
            if tool.clusters and re.fullmatch(r"-[A-Za-z]{2,10}", option):
                letters = [f"-{letter}" for letter in option[1:]]
                known = letters if all(o in tool.flags for o in letters[:-1]) else []
            else:
                known = [option]
            for each in known:
                if each in tool.risky:
                    found.high(tool.risky[each])
                if tool.values.get(each) is Kind.SEND:
                    found.high(_SENDS)
                if tool.values.get(each) is Kind.SHELL:
                    found.high("Da una shell del equipo que lo ejecuta")
        if not local and _INPUT_FILE.search(part):
            found.high(_SENDS)
        if name == "scp" and rest and ":" in rest[-1].text:
            found.high(_SENDS)


_VARIABLE = re.compile(r"\$(?:\w{1,60}|\{\w{1,60}\})")


def _read_with_gaps(found: _Findings, line: str) -> bool:
    """Check a line as if its variables and placeholders were a plain word, only to know its risk
    and what it does to the terminal: where it goes is still unclear.

    Returns:
        Whether everything but the gaps is understood, and the terminal stays the same.
    """
    try:
        commands = read_line(_VARIABLE.sub("X", _PLACEHOLDER.sub("X", line)))
    except UnclearCommandError:
        return False
    clean = True
    names: list[str] = []
    for command in commands:
        try:
            names.append(_check_simple(found, command, names if command.piped else []))
        except UnclearCommandError:
            names.append(command.words[0].text)
            clean = False
        clean = clean and _keeps_state(command.words)
    return clean


def _scan_raw(found: _Findings, text: str) -> None:
    """What can still be said of a command that wasn't understood: hosts that aren't authorized
    and signs of high risk. It never makes anything better."""
    seen = _Findings(found.scope)
    seen.data(text)
    found.outside += seen.outside
    if match := _DANGEROUS_WORD.search(text):
        found.high(DANGEROUS.get(match[1], "Puede borrar un disco"))
    _scan_risk(found, text)
    for line in text.split("\n")[:MAX_BLOCK_LINES]:
        gaps = _Findings(found.scope)
        _read_with_gaps(gaps, line.strip())
        found.risks += [risk for risk in gaps.risks if risk[0] is not Risk.LOW]
    if _FROM_THE_NET.search(text) or (
        _FETCH.search(text) and (_PIPE_TO_SHELL.search(text) or _RUNS_NEXT.search(text))
    ):
        found.high(_RUNS_RECEIVED)
    if _CONNECTS.search(text) or reverse_shell_address(text) is not None:
        found.high(_REVERSE_SHELL + " o una conexión sin programa")
    if _NETWORK_WORD.search(text) and (_SENSITIVE.search(text) or _SEND_OPTION.search(text)):
        found.high(_SENDS)


def _keeps_state(words: list[Word]) -> bool:
    """Whether what comes after this program still means the same. It has to be proved: only the
    programs of the table that don't open a shell nor a session."""
    try:
        words = _unwrap(words)
        name = _program_name(words[0])
    except (UnclearCommandError, IndexError):
        return False
    tool, rest, _ = _find_tool(name, words)
    if tool is None or tool.changes_state or name in STATE_CHANGERS:
        return False
    return not any(word.text.partition("=")[0] in SHELL_OPTIONS for word in rest)


def _unclear(text: str, scope: LabScope, reason: str) -> CommandCheck:
    found = _Findings(scope, unclear=[reason])
    _scan_raw(found, text)
    return found.result(text)


def _check_line(line: str, scope: LabScope, tainted: bool) -> tuple[CommandCheck | None, bool]:
    """One line. Returns None for a blank one or a comment, and whether it taints the next ones.

    Raises:
        _WholeBlock: The line isn't a command by itself.
    """
    if _HARMLESS_COMMENT.fullmatch(line):
        return None, False
    address = reverse_shell_address(line)
    ip = parse_ip(address) if address else None
    if ip is not None and scope.is_own(ip) and not tainted:
        found = _Findings(scope, own=[str(ip)])
        found.high("Abre una shell del objetivo hacia tu equipo")
        return found.result(line), True

    found = _Findings(scope)
    names: list[str] = []
    understood = True
    try:
        commands = read_line(line)
    except UnclearCommandError as error:
        found.unclear.append(str(error))
        _scan_raw(found, line)
        return found.result(line), not _read_with_gaps(_Findings(scope), line)
    if not commands:
        return None, False
    dirty = False
    if tainted:
        found.unclear.append("Va después de algo que cambia la terminal o abre otra")
    for command in commands:
        try:
            if dirty and not command.piped:
                found.unclear.append("Va después de algo que cambia la terminal o abre otra")
            names.append(_check_simple(found, command, names if command.piped else []))
        except UnclearCommandError as error:
            found.unclear.append(str(error))
            names.append(command.words[0].text)
            understood = False
            dirty = True
        dirty = dirty or not _keeps_state(command.words)
    if not understood or tainted:
        _scan_raw(found, line)
    return found.result(line), dirty


# As a command, in a shell without comments, it does nothing: no operators nor open quotes.
_COMMENT_TEXT = r"[^'\"\\;&|$`()<>!\n]"
_HARMLESS_COMMENT = re.compile(rf"#(?:{_COMMENT_TEXT}|'{_COMMENT_TEXT}*'|\"{_COMMENT_TEXT}*\")*")

# What makes several lines a single command: pasted, the terminal would run them one by one.
_SEVERAL_LINES = re.compile(
    r"\\\s*\n|<<(?!<)|^[ \t]*(?:if|for|foreach|while|until|case|select|repeat|function)\b"
    r"|\(\)[ \t\n]{0,20}\{|^[ \t]*[\w-]{1,60}[ \t]*\(\)|^[ \t]*[({][ \t]*$",
    re.MULTILINE,
)
_ONE_BY_ONE = "Son varias líneas: al pegarlas se puede ejecutar cada una por separado"


def _open_quotes(line: str) -> bool:
    try:
        read_line(line)
    except UnclearCommandError as error:
        return "comillas" in str(error)
    return False


def check_block(text: str, scope: LabScope) -> tuple[CommandCheck, ...]:
    """Check a block of code of a reply.

    Args:
        text: The block, as the model wrote it.
        scope: What the lab authorizes now.

    Returns:
        One check per command, one command per line. A block whose lines can't be told apart
        (heredoc, loop, function, a command split with a backslash) is a single unclear one.
        Empty if there is nothing to run.
    """
    text = text.replace("\r\n", "\n").strip("\n")
    if not text.strip():
        return ()
    if len(text) > MAX_BLOCK_CHARS:
        return (_unclear(text, scope, "Es demasiado largo para comprobarlo"),)
    cleaned = clean_text(text)
    if cleaned != text:
        check = _unclear(text, scope, "Tiene caracteres invisibles o engañosos")
        hidden = _unclear(cleaned, scope, "Tiene caracteres invisibles o engañosos")
        return (hidden if hidden.result is ScopeResult.OUTSIDE else check,)
    lines = text.split("\n")
    if len(lines) > 1 and (
        len(lines) > MAX_BLOCK_LINES
        or _SEVERAL_LINES.search(text)
        or any(_open_quotes(line) for line in lines if len(line) <= MAX_COMMAND_CHARS)
    ):
        return (_unclear(text, scope, _ONE_BY_ONE),)
    checks: list[CommandCheck] = []
    tainted = False
    for line in lines:
        check, taints = _check_line(line.strip(), scope, tainted)
        tainted = tainted or taints
        if check is not None:
            checks.append(check)
    return tuple(checks)
