"""The usual reverse shells, recognised whole.

They use what the scope check can't follow (``/dev/tcp``, ``bash -c``, code of another language),
so each one is a closed template: any variation doesn't match and stays unclear. Only the address
and the port are free, so there is nowhere to hide another host.
"""

import re

_IP = r"(?P<ip>[0-9A-Fa-f.:]{3,39})"
_PORT = r"(?P<port>\d{1,5})"
_SH = r"(?:/usr/bin/|/bin/)?(?:ba|da|z)?sh"
_BASH = rf"{_SH} -i ?>& ?/dev/tcp/{_IP}/{_PORT} 0>&1(?: 2>&1)?"
_DUP = r"os\.dup2\(s\.fileno\(\), ?[012]\); ?"

_TEMPLATES = tuple(
    re.compile(template)
    for template in (
        _BASH,
        rf"(?:/usr/bin/|/bin/)?bash -c (?P<quote>['\"]){_BASH}(?P=quote)",
        rf"rm (?:-f )?/tmp/(?P<pipe>\w{{1,20}}) ?; ?mkfifo /tmp/(?P=pipe) ?; ?cat /tmp/(?P=pipe)"
        rf" ?\| ?{_SH}(?: -i)? 2>&1 ?\| ?(?:nc|ncat|netcat) (?:-n )?{_IP} {_PORT}"
        r" ?> ?/tmp/(?P=pipe)",
        r"python[23]? -c '(?:import (?:socket|os|pty|subprocess)(?:, ?(?:socket|os|pty|subprocess))"
        r"{0,3}; ?){1,3}s ?= ?socket\.socket\((?:socket\.AF_INET, ?socket\.SOCK_STREAM)?\); ?"
        rf"s\.connect\(\(\"{_IP}\", ?{_PORT}\)\); ?(?:{_DUP}){{3}}"
        rf"(?:import pty; ?)?(?:pty\.spawn\(\"{_SH}\"\)"
        rf"|(?:p ?= ?)?subprocess\.call\(\[\"{_SH}\", ?\"-i\"\]\));?'",
        rf"php -r '\$(?P<sock>\w{{1,10}}) ?= ?fsockopen\(\"{_IP}\", ?{_PORT}\); ?"
        rf"(?:exec|shell_exec|system|passthru)\(\"{_SH}(?: -i)? <&3 >&3 2>&3\"\);'",
        rf"perl -e 'use Socket; ?\$i ?= ?\"{_IP}\"; ?\$p ?= ?{_PORT}; ?"
        r"socket\(S, ?PF_INET, ?SOCK_STREAM, ?getprotobyname\(\"tcp\"\)\); ?"
        r"if\(connect\(S, ?sockaddr_in\(\$p, ?inet_aton\(\$i\)\)\)\) ?\{ ?"
        r"open\(STDIN, ?\">&S\"\); ?open\(STDOUT, ?\">&S\"\); ?open\(STDERR, ?\">&S\"\); ?"
        rf"exec\(\"{_SH} -i\"\); ?\}};?'",
    )
)


def reverse_shell_address(line: str) -> str | None:
    """The address a line opens a shell to, if the whole line is one of the known ones.

    Args:
        line: One line.

    Returns:
        The address as written, or None. It may not be a valid one.
    """
    if len(line) > 1000:
        return None
    line = " ".join(line.split())
    for template in _TEMPLATES:
        if match := template.fullmatch(line):
            return match["ip"]
    return None
