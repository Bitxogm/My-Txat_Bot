"""Exact data of a conversation (IPs, ports, versions, CVE, paths, URLs, commands), copied by code
(ADR-030, docs/specs/history-summary.md).

A small model changes digits when it summarises, so these never go through it. Every datum keeps
its origin: what the user said, what came pasted (a log can carry whatever an attacker wants) or
what the assistant wrote. Pasted data never replaces what the user said.

Pure functions over untrusted text of up to 100,000 characters: every regular expression is
bounded and takes linear time. The values are the user's conversation: never log them.
"""

import ipaddress
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from app.domain.chat import ChatMessage
from app.domain.rag_query import CODE_BLOCK, STOPWORDS
from app.domain.text import clean_text

LiteralKind = Literal["ip", "port", "version", "cve", "path", "url", "command"]
Origin = Literal["user", "pasted", "assistant"]

MAX_LITERALS = 40
MAX_LITERALS_CHARS = 1500
MAX_VALUE_CHARS = 200

# A user message with this many lines outside its code blocks may be a paste.
_PASTED_MIN_LINES = 3
_LONG_LINE = 400
# Starts of a log or terminal line, even alone in a message: timestamp, prompt, address, tag.
_OUTPUT_LINE = re.compile(
    r"\s*(?:\[|[$#]\s|[<>]|\d{1,5}/(?:tcp|udp)\s|\d{4}-\d\d-\d\d|\d\d:\d\d:\d\d|[A-Z][a-z]{2}\s+\d{1,2}\s\d\d:"
    r"|\d{1,3}(?:\.\d{1,3}){3}\s+-|[\w.-]{1,32}@[\w.-]{1,64}[:\s]|[└┌{]|\d{1,2}/[A-Z][a-z]{2}/\d{4}"
    r"|[\w./-]{1,64}\[\d{1,10}\]:|[a-z]{2,8}\d{1,3}:\s|[\w.-]{1,32}=)"
)

_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,2}|:\d{1,5})?(?![\w]|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])[0-9A-Fa-f:]{5,39}(?:/\d{1,3})?(?![\w:.])")
_PORTS = re.compile(
    r"\b(?:puertos?|ports?)(?:\s{1,3}(?:es|el|los|son|is|are)){0,2}\s{0,3}[:=]?\s{0,3}"
    r"(\d{1,5}(?:\s{0,2}(?:,|/|y|and|e)\s{0,2}\d{1,5}){0,20})\b",
    re.IGNORECASE,
)
_PORT_PROTO = re.compile(r"(?<![\w./:-])(\d{1,5})/(?:tcp|udp)\b", re.IGNORECASE)
_VERSION = re.compile(
    r"(?<![\w.])(?:([A-Za-z][\w+-]{1,30})[ /])?(v?\d{1,4}(?:\.\d{1,5}){1,3}"
    r"(?:[a-z]\d{0,3})?(?:-[A-Za-z0-9]{1,20})?)(?![\w]|\.\d)"
)
_CVE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE)
_URL = re.compile(r"\b(?:https?|ftp|smb|ssh|ldaps?|rdp|mysql|redis)://[^\s<>\"'`)\]]+", re.I)
_UNIX_PATH = re.compile(r"(?<![\w/<.~:\\-])(?:~|\.{1,2})?/[\w.@%+=~/-]+")
_WINDOWS_PATH = re.compile(r"(?<![\w\\])(?:[A-Za-z]:\\|\\\\)[^\s\"'`<>|*?]+")
_INLINE_CODE = re.compile(r"`([^`\n]{3,400})`")

_CHANGE = re.compile(
    r"\b(?:ahora|nuev[oa]|cambi(?:o|ó|ado|é)|reinici(?:o|ó|ado|é)|actualizad[oa])\b", re.IGNORECASE
)
# In a line with one of these the address may be the user's own machine or the old one.
_NOT_THE_TARGET = re.compile(
    r"\b(?:no|escuch\w{1,6}|dns|gateway|proxy|mi|mis|m[ií][ao]|propi[ao]|my|mine|kali|atacante|lhost|lport|tun\d|vpn"
    r"|antes|anterior|era|viej[oa]|ya no)\b",
    re.IGNORECASE,
)

# "user@host:~$ ", "└─$ ", "$ ", "PS C:\\> ", "root@host:~# ". A bare "# " is a comment.
_PROMPT = re.compile(
    r"\s*(?:[\w.-]{1,32}@[\w.-]{1,64}[^\s$#]{0,80}\s?[$#]|[└╰][─\s]{0,4}[$#]|\$"
    r"|PS [^>\n]{0,80}>)\s+"
)
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w{0,40}=\S*")
_FLAG = re.compile(r"\s--?[A-Za-z]")
_WORD = re.compile(r"[a-z][\w.+-]{1,40}")
_COMMANDS = frozenset(
    """
    apt apt-get arp-scan awk base64 bash bloodhound burpsuite cat cd certipy certutil chisel chmod
    chown cp crackmapexec crontab curl cut dig dirb dirsearch dnsenum dnsrecon docker echo
    enum4linux enum4linux-ng evil-winrm export exiftool feroxbuster ffuf file find fcrackzip ftp gcc
    getcap git gobuster go gpg grep hashcat head hydra icacls id ifconfig impacket-secretsdump ip
    ipconfig java john kerbrute kubectl ldapsearch less linpeas.sh ln ls masscan medusa mkdir
    mount msfconsole msfvenom mv mysql mysqldump nano nc ncat net netcat netdiscover netexec
    netstat nikto nmap node npm nslookup nxc openssl passwd perl php ping pip pip3 pipx powershell
    proxychains proxychains4 ps psql pwsh python python2 python3 rdesktop redis-cli reg responder
    rlwrap rm rpcclient rsync ruby runas rustscan scp screen searchsploit sed service sh showmount
    smbclient smbmap snmpwalk socat sort sqlite3 sqlmap ss ssh ssh2john ssh-keygen steghide strace
    strings su sudo systemctl tail tar tcpdump tee telnet tmux touch tshark uname unzip vi vim
    wafw00f wfuzz wget whatweb whoami whois wine wpscan xfreerdp xxd zip zip2john zsh
    """.split()
)


@dataclass(frozen=True, slots=True)
class LiteralFact:
    """One exact datum of the conversation.

    Attributes:
        kind: What it is.
        value: The text exactly as it was written (after :func:`clean_text`).
        origin: Who wrote it. When several did, ``user`` wins over ``pasted`` and ``pasted``
            over ``assistant``: the assistant repeating a log doesn't make it more reliable.
        latest: The last address or port the user gave while saying that it changed. Only when
            the line leaves no doubt: marking the wrong one would point a command at it.
    """

    kind: LiteralKind
    value: str
    origin: Origin
    latest: bool = False


@dataclass(frozen=True, slots=True)
class Literals:
    """The data kept from some messages, in the order they first appeared, and how many more
    there were."""

    facts: tuple[LiteralFact, ...] = ()
    omitted: int = 0


@dataclass(slots=True)
class _Seen:
    origin: Origin
    first: int
    last: int
    messages: set[int]


_TRUST: dict[Origin, int] = {"user": 2, "pasted": 1, "assistant": 0}


def _is_pasted(lines: list[str]) -> bool:
    """Whether the lines of a user message, code blocks aside, may not be their own words. In
    doubt they aren't: a log's first line can look like a request."""
    return len(lines) >= _PASTED_MIN_LINES or any(
        len(line) > _LONG_LINE or _OUTPUT_LINE.match(line) for line in lines
    )


def _code_lines(block: str) -> list[str]:
    """Lines of a fenced block without its fences, joining those continued with a backslash."""
    body = block[3:]
    if body.endswith(("```", "~~~")):
        body = body[:-3]
    if "\n" in body:
        body = body.split("\n", 1)[1]  # the language
    lines: list[str] = []
    joined: list[str] = []
    for line in body.split("\n"):
        stripped = line.strip()
        if stripped.endswith("\\") and not stripped.endswith("\\\\"):
            joined.append(stripped[:-1].strip())
            continue
        lines.append(" ".join([*joined, stripped]) if joined else line)
        joined = []
    return lines


def _command(line: str, origin: Origin) -> str | None:
    """The command of a line of code without its prompt and comment, or None if it doesn't look
    like one (output, prose, a comment). In pasted text a flag isn't enough: it needs a known
    command or a prompt."""
    if len(line) > 4 * MAX_VALUE_CHARS:
        return None
    prompt = _PROMPT.match(line)
    text = (line[prompt.end() :] if prompt else line).strip()
    if text.startswith("#"):
        return None
    comment = re.search(r"\s#", text)
    if comment:
        if '"' in text or "'" in text:
            return None  # it may be part of a string: neither keep the comment nor cut it wrong
        text = text[: comment.start()].rstrip()
    words = text.split()
    while words and _ASSIGNMENT.fullmatch(words[0]):
        words = words[1:]
    if not words:
        return None
    if sum(1 for word in words if word.lower() in STOPWORDS) >= 2:
        return None  # a sentence
    name = words[0]
    known = name in _COMMANDS or name.startswith(("./", "~/")) or (name[0] == "/" and len(name) > 2)
    if origin == "pasted":
        known = known or prompt is not None
    elif _WORD.fullmatch(name) and _FLAG.search(text):
        known = True
    if not known:
        return None
    return text


def _valid_port(value: str) -> bool:
    return 0 < int(value) <= 65535


def _addresses(text: str) -> Iterator[re.Match[str]]:
    for match in _IPV4.finditer(text):
        try:
            ipaddress.IPv4Address(match.group(1))
        except ValueError:
            continue
        suffix = match.group(2) or ""
        if suffix.startswith("/") and int(suffix[1:]) > 32:
            continue
        yield match
    for match in _IPV6.finditer(text):
        value = match.group(0)
        if value.count(":") < 2 or not any(c.isdigit() for c in value):
            continue
        try:
            ipaddress.IPv6Interface(value)
        except ValueError:
            continue
        yield match


def _trim(value: str) -> str:
    return value.rstrip(".,:;!?")


def _in_text(text: str) -> Iterator[tuple[int, LiteralKind, str]]:
    """Position, kind and value of the data in a text, commands aside. A value too long to be
    kept whole is still given: a cut one would no longer be exact."""
    masked = list(text)

    def mask(match: re.Match[str]) -> None:
        masked[match.start() : match.end()] = " " * (match.end() - match.start())

    addresses = list(_addresses(text))
    for match in addresses:
        yield match.start(), "ip", match.group(0)
    for match in _URL.finditer(text):
        yield match.start(), "url", _trim(match.group(0))
        mask(match)
    for match in _CVE.finditer(text):
        yield match.start(), "cve", match.group(0)
        mask(match)
    for match in addresses:
        mask(match)
    rest = "".join(masked)
    for match in _WINDOWS_PATH.finditer(rest):
        yield match.start(), "path", _trim(match.group(0))
        mask(match)
    rest = "".join(masked)
    for match in _UNIX_PATH.finditer(rest):
        value = _trim(match.group(0))
        if len(value) > 2 and any(c.isalpha() for c in value):
            yield match.start(), "path", value
            mask(match)
    rest = "".join(masked)
    for match in _PORTS.finditer(rest):
        for number in re.finditer(r"\d+", match.group(1)):
            if _valid_port(number.group(0)):
                yield match.start(1) + number.start(), "port", number.group(0)
    for match in _PORT_PROTO.finditer(rest):
        if _valid_port(match.group(1)):
            yield match.start(), "port", match.group(0)
    for match in _VERSION.finditer(rest):
        name, number = match.group(1), match.group(2)
        named = name is not None and name.lower() not in STOPWORDS
        if named:
            yield match.start(), "version", match.group(0)
        elif number.startswith("v") or number.count(".") >= 2:
            yield match.start(2), "version", number


def _split_code(text: str) -> tuple[list[str], list[str], str]:
    """The text before and after the code, its code blocks, and the text between them.

    Between the first fence and the last one, nothing is taken for the user's words: a log
    wrapped in fences can have others inside, and what follows them would look outside.
    """
    blocks = list(CODE_BLOCK.finditer(text))
    if not blocks:
        return [text], [], ""
    start = blocks[0].start()
    end = max(blocks[-1].end(), text.rfind("```") + 3, text.rfind("~~~") + 3)
    between = CODE_BLOCK.sub("\n", text[start:end])
    return [text[:start], text[end:]], [block.group(0) for block in blocks], between


def _in_line(
    line: str, origin: Origin, whole_line: bool = False
) -> Iterator[tuple[LiteralKind, str, Origin, bool]]:
    """The data of a line, in order, and its commands: the line itself in a code block, or its
    inline code."""
    found = sorted(_in_text(line), key=lambda item: item[0])
    changes = (
        origin == "user"
        and _CHANGE.search(line) is not None
        and _NOT_THE_TARGET.search(line) is None
    )
    count = Counter(kind for _, kind, _ in found)
    for _, kind, value in found:
        # With two addresses there is no telling which is the new one.
        alone = kind in ("ip", "port") and count[kind] == 1
        yield kind, value, origin, changes and alone
    if whole_line:
        if command := _command(line, origin):
            yield "command", command, origin, False
        return
    for code in _INLINE_CODE.finditer(line):
        command = _command(code.group(1), origin)
        if command and " " in command:
            yield "command", command, origin, False


def _in_message(message: ChatMessage) -> Iterator[tuple[LiteralKind, str, Origin, bool]]:
    """The data of a message: kind, value, origin and whether the user said that it changed."""
    outside, blocks, between = _split_code(clean_text(message.content))
    lines = [line for text in outside for line in text.split("\n") if line.strip()]
    said: Origin = "assistant"
    pasted: Origin = "assistant"
    if message.role == "user":
        said = "pasted" if _is_pasted(lines) else "user"
        pasted = "pasted"

    for line in lines:
        yield from _in_line(line, said)
    for line in between.split("\n"):
        yield from _in_line(line, pasted)
    for block in blocks:
        for line in _code_lines(block):
            yield from _in_line(line, pasted, whole_line=True)


def extract_literals(messages: Sequence[ChatMessage]) -> Literals:
    """The exact data of some messages, within MAX_LITERALS and MAX_LITERALS_CHARS.

    When they don't all fit, the latest address goes first, then the user's own, then those in
    more messages, then the most recent. A value over MAX_VALUE_CHARS is left out whole, never cut.

    Args:
        messages: The original messages, in order.

    Returns:
        The data and how many were left out.
    """
    seen: dict[tuple[LiteralKind, str], _Seen] = {}
    latest: dict[LiteralKind, str] = {}
    position = 0
    for index, message in enumerate(messages):
        for kind, value, origin, changes in _in_message(message):
            position += 1
            entry = seen.setdefault((kind, value), _Seen(origin, position, position, set()))
            entry.last = position
            entry.messages.add(index)
            if _TRUST[origin] > _TRUST[entry.origin]:
                entry.origin = origin
            if changes:
                latest[kind] = value
            elif origin == "user" and latest.get(kind) != value:
                latest.pop(kind, None)  # they talk about another one: no longer sure

    ranked = sorted(
        seen.items(),
        key=lambda item: (
            latest.get(item[0][0]) != item[0][1],
            item[1].origin != "user",
            -len(item[1].messages),
            -item[1].last,
        ),
    )
    kept: list[tuple[int, LiteralFact]] = []
    chars = 0
    for (kind, value), entry in ranked:
        too_long = len(value) > MAX_VALUE_CHARS or chars + len(value) > MAX_LITERALS_CHARS
        if too_long or len(kept) == MAX_LITERALS:
            continue
        chars += len(value)
        fact = LiteralFact(kind, value, entry.origin, latest=latest.get(kind) == value)
        kept.append((entry.first, fact))
    kept.sort(key=lambda item: item[0])
    return Literals(tuple(fact for _, fact in kept), len(seen) - len(kept))


def only_last_change(groups: Sequence[Literals]) -> list[Literals]:
    """The groups with ``latest`` only where no later one has another address (or port) from the
    user: an older summary's "most recent" one stops being it.

    Args:
        groups: The data of consecutive parts of a conversation, oldest first.

    Returns:
        The same groups, in the same order.
    """
    later: dict[LiteralKind, set[str]] = {}
    result: list[Literals] = []
    for group in reversed(groups):
        facts = tuple(
            replace(fact, latest=False)
            if fact.latest and later.get(fact.kind, set()) - {fact.value}
            else fact
            for fact in group.facts
        )
        for fact in group.facts:
            if fact.origin == "user":
                later.setdefault(fact.kind, set()).add(fact.value)
        result.append(replace(group, facts=facts))
    result.reverse()
    return result


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_EDGES = "\"'`*_()[]{}«»“”,;:!?."


_DOMAIN = re.compile(r"(?<![\w/.-])[\w-]{1,63}(?:\.[\w-]{1,63}){1,6}")
_PROSE_FLAG = re.compile(r"(?<!\S)--?[A-Za-z][\w-]{0,40}")


def _appears(value: str, source: str) -> bool:
    """Whether the value is in the source as a whole: 10.10.11.4 isn't in 10.10.11.42, nor 2021
    in CVE-2021-41773."""
    whole = rf"(?<![\w.])(?<!\w-){re.escape(value)}(?!\w|[.-]\w)"
    return re.search(whole, source) is not None


def _checked_values(sentence: str) -> set[str]:
    """What a sentence says that must be in the originals, in parts, because prose may join them
    differently ("10.10.11.42:8443", "Apache/2.4.49", "8443/tcp")."""
    values: set[str] = set()
    left = list(sentence)
    for position, kind, value in _in_text(sentence):
        # By position: port 80 is also inside 8080.
        left[position : position + len(value)] = " " * len(value)
        if kind == "ip" and value.count(":") == 1:
            values.update(value.split(":"))
        elif kind == "port":
            values.add(value.split("/")[0])
        elif kind == "version":
            values.update(re.split(r"[ /]", value))
        else:
            values.add(value)
    values |= {code.group(1).strip() for code in _INLINE_CODE.finditer(sentence)}
    rest = "".join(left)
    values |= {flag.group(0) for flag in _PROSE_FLAG.finditer(rest)}
    values |= {domain.group(0) for domain in _DOMAIN.finditer(rest)}
    for word in rest.split():
        word = word.strip(_EDGES)
        # A lone digit is a count ("2 puertos"), not a datum.
        if len(word) > 1 and any(c.isdigit() for c in word):
            values.add(word)
    return values


def keep_supported_prose(prose: str, messages: Sequence[ChatMessage], max_chars: int) -> str:
    """The model's prose without the sentences that carry a datum the messages don't have.

    It covers what has a recognisable form: numbers of two or more digits, addresses, versions,
    paths, URLs, domains, options and inline code. An invented name or password looks like any
    other word and stays.

    Args:
        prose: What the model wrote.
        messages: The original messages it summarises.
        max_chars: Length limit; whole sentences are dropped from the end.

    Returns:
        The prose left; empty if nothing is.
    """
    source = "\n".join(clean_text(m.content) for m in messages).casefold()
    known: dict[str, bool] = {}

    def supported(value: str) -> bool:
        value = value.casefold()
        if value not in known:
            number = value[1:] if re.match(r"v\d", value) else value
            known[value] = _appears(number, source) or _appears(f"v{number}", source)
        return known[value]

    lines: list[str] = []
    size = 0
    for line in clean_text(prose[: 4 * max_chars]).split("\n"):
        kept: list[str] = []
        for sentence in _SENTENCE_END.split(line.strip()):
            if not any(c.isalnum() for c in sentence):
                continue
            if not all(supported(value) for value in _checked_values(sentence)):
                continue
            if size + len(sentence) + 1 > max_chars:
                return "\n".join([*lines, " ".join(kept)] if kept else lines)
            kept.append(sentence)
            size += len(sentence) + 1
        if kept:
            lines.append(" ".join(kept))
    return "\n".join(lines)
