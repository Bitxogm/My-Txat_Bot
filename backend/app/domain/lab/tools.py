"""What each known tool does with its arguments: which ones are hosts, which are files and which
only data.

A tool or an option that isn't here makes the command unclear, never authorized. So when in doubt
an option is left out: the user gets a warning too many. Two mistakes would be serious, and any
change here has to avoid them:

- listing as ``DATA`` or ``FILE`` an option that makes the tool connect to its value;
- giving a value to an option that takes none: it would hide the host that follows.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto


class Kind(Enum):
    """What the value of an option, or an argument, is."""

    HOST = auto()  # name or address, optionally with a port
    HOST_LIST = auto()  # several, separated by commas
    NMAP = auto()  # nmap's notation: ranges in any octet
    DECOYS = auto()  # nmap -D: hosts, ME and RND
    USER_HOST = auto()  # [user@]host
    USER_HOST_LIST = auto()  # jumps: [user@]host[:port],…
    REMOTE_PATH = auto()  # scp: [user@]host:path, or a local file
    SHARE = auto()  # //host/share
    URL = auto()  # with or without scheme
    URL_LIST = auto()
    URL_OR_RANGE = auto()  # whatweb: a URL, or a range of addresses
    SERVICE = auto()  # hydra: a host, or service://host[:port]
    DIG = auto()  # an argument of dig
    FORWARD = auto()  # ssh -L/-R: [bind:]port:host:port
    DYNAMIC = auto()  # ssh -D: [bind:]port
    CONNECT_TO = auto()  # curl --connect-to
    RESOLVE = auto()  # curl --resolve
    PAYLOAD = auto()  # msfvenom: LHOST=…, RHOST=…
    SCRIPTS = auto()  # nmap --script
    SSH_OPTION = auto()
    SMB_COMMANDS = auto()
    SQL = auto()
    PORT = auto()
    NUMBER = auto()
    DATA = auto()  # text the tool sends or uses; the hosts it names are checked too
    MAYBE_FILE = auto()  # curl -d/-H: with @ it sends a file
    FORM = auto()  # curl -F: name=@file
    WORDLIST = auto()
    CREDENTIAL = auto()  # one, or a file with many: guessing
    FILE = auto()  # reads it
    WRITE = auto()  # writes it
    SEND = auto()  # sends one of the user's files
    SHELL = auto()  # nc -e: gives a shell of this machine
    PLUGINS = auto()  # names of plugins; a path would load code
    IGNORED = auto()  # hosts that are left out


class Risk(Enum):
    """How noisy or dangerous a command is."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Tool:
    """A tool of the table.

    Attributes:
        flags: Options without a value.
        values: Options with a value, and what it is.
        args: What each argument is; the last one is repeated when ``more_args``.
        more_args: Whether it takes any number of arguments.
        clusters: Whether short options can be joined (``-sS``) and have their value glued.
        glued: Options of several letters that take their value glued (``-T4``), as patterns.
        needs_host: Whether without a host it isn't clear what it connects to.
        own_as_target: Whether it can be used to come back to the user (their own web server).
        risk: The least risk it has.
        why: The reason for it.
        risky: Options that raise it to high, with the reason.
        refused: Options that make it unclear, with the reason. Any other unknown one does too.
        notes: Options with something the user should know.
        note: Something the user should always know.
        changes_state: Whether what follows it may go to another machine.
        dash_values: Whether a value may start with a dash (``find -perm -4000``).
    """

    flags: frozenset[str] = frozenset()
    values: Mapping[str, Kind] = field(default_factory=dict)
    args: tuple[Kind, ...] = ()
    more_args: bool = False
    clusters: bool = True
    glued: re.Pattern[str] | None = None
    needs_host: bool = True
    own_as_target: bool = False
    risk: Risk = Risk.LOW
    why: str = "Tráfico normal"
    risky: Mapping[str, str] = field(default_factory=dict)
    refused: Mapping[str, str] = field(default_factory=dict)
    notes: Mapping[str, str] = field(default_factory=dict)
    note: str | None = None
    changes_state: bool = False
    dash_values: bool = False


def _flags(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _values(**kinds: str) -> dict[str, Kind]:
    return {option: Kind[kind] for kind, options in kinds.items() for option in options.split()}


_FROM_FILE = "Lee los objetivos de un fichero"
_RANDOM = "Elige los objetivos al azar"
_REDIRECTS = "Sigue redirecciones: puede acabar en otro equipo"
_EXECUTES = "Ejecuta comandos en el objetivo"
_NOISY = "Muchas peticiones: se ve en los logs"
_BRUTE = "Fuerza bruta: hace mucho ruido y puede bloquear cuentas"

NMAP = Tool(
    flags=_flags(
        "-sS -sT -sU -sA -sW -sM -sN -sF -sX -sY -sZ -sO -sV -sC -sn -sP -A -O -F -r -n -R -6 -f"
        " -v -vv -vvv -d -dd -V -Pn -P0 -PE -PP -PM -PR --open --reason --traceroute --system-dns"
        " --packet-trace --version-light --version-all --osscan-limit --osscan-guess --fuzzy"
        " --disable-arp-ping --defeat-rst-ratelimit --unprivileged --privileged --append-output"
        " --badsum --no-stylesheet --iflist"
    ),
    values=_values(
        NUMBER="--top-ports --port-ratio --max-retries --host-timeout --scan-delay --max-scan-delay"
        " --min-rate --max-rate --min-parallelism --max-parallelism --min-hostgroup --max-hostgroup"
        " --min-rtt-timeout --max-rtt-timeout --initial-rtt-timeout --version-intensity --mtu --ttl"
        " --data-length --script-timeout --max-os-tries --stats-every -T",
        DATA="-p --exclude-ports -g --source-port -e --data-string --scanflags --script-args",
        SCRIPTS="--script",
        WRITE="-oN -oX -oG -oA",
        HOST="-sI -S",
        HOST_LIST="--dns-servers",
        USER_HOST="-b",
        URL_LIST="--proxies --proxy",
        DECOYS="-D",
        IGNORED="--exclude --excludefile",
    ),
    args=(Kind.NMAP,),
    more_args=True,
    clusters=False,
    glued=re.compile(r"-T[0-5]|-p[\d,TUS:-]+|-s[STUAWMNFXYZOVCn]{2,4}|-P[SAUYO][\d,-]*|-[vd]\d"),
    risk=Risk.MEDIUM,
    why="Escaneo: se ve en los logs del objetivo",
    refused={
        "-iL": _FROM_FILE,
        "-iR": _RANDOM,
        "--resume": _FROM_FILE,
        "--script-args-file": _FROM_FILE,
    },
)

CURL = Tool(
    flags=_flags(
        "-s -S -k -i -I -v -f -L -g -G -N -O -J -j -a -q -Z -0 -1 -2 -3 -4 -6 -R -# -p"
        " --silent --show-error --insecure --include --head --verbose --fail --fail-with-body"
        " --location --globoff --get --no-buffer --remote-name --remote-name-all"
        " --remote-header-name --compressed --path-as-is --http1.0 --http1.1 --http2"
        " --http2-prior-knowledge --http0.9 --basic --digest --ntlm --negotiate --anyauth --raw"
        " --tlsv1.0 --tlsv1.1 --tlsv1.2 --tlsv1.3 --ipv4 --ipv6 --retry-connrefused"
        " --retry-all-errors --create-dirs --no-progress-meter --progress-bar"
        " --junk-session-cookies --disable --no-keepalive --ssl-reqd --ssl --list-only -l"
        " --post301 --post302 --post303"
    ),
    values=_values(
        URL="--url -x --proxy --preproxy --doh-url",
        HOST="--socks4 --socks4a --socks5 --socks5-hostname --proxy1.0",
        HOST_LIST="--dns-servers",
        CONNECT_TO="--connect-to",
        RESOLVE="--resolve",
        DATA="-X --request --data-raw --form-string -u --user -U --proxy-user -A --user-agent -e"
        " --referer -r --range --oauth2-bearer --request-target --ciphers --interface --proto"
        " --noproxy --tls-max --aws-sigv4 -b --cookie -Q --quote",
        MAYBE_FILE="-d --data --data-ascii --data-binary --data-urlencode --json -H --header"
        " --proxy-header -w --write-out --url-query",
        FORM="-F --form",
        SEND="-T --upload-file",
        WRITE="-o --output --output-dir -D --dump-header -c --cookie-jar --trace --trace-ascii"
        " --stderr --etag-save",
        FILE="-E --cert --cacert --key --etag-compare",
        NUMBER="-m --max-time --connect-timeout --retry --retry-delay --retry-max-time"
        " --max-redirs --limit-rate -C --continue-at -y -Y --max-filesize --local-port",
    ),
    args=(Kind.URL,),
    more_args=True,
    own_as_target=True,
    refused={"-K": _FROM_FILE, "--config": _FROM_FILE},
    notes={"-L": _REDIRECTS, "--location": _REDIRECTS},
)

WGET = Tool(
    flags=_flags(
        "-q -v -d -nv -nc -nd -nH -np -c -N -S -r -k -K -m -p -E -x -4 -6 -b -L --quiet --verbose"
        " --no-verbose --no-clobber --continue --timestamping --server-response --spider"
        " --recursive --convert-links --mirror --page-requisites --no-parent --no-directories"
        " --no-host-directories --adjust-extension --no-check-certificate --no-proxy --no-cookies"
        " --keep-session-cookies --content-disposition --content-on-error --random-wait"
        " --show-progress --no-cache --no-config --no-netrc --no-hsts --background"
        " --auth-no-challenge --save-headers --no-passive-ftp --relative"
    ),
    values=_values(
        WRITE="-O --output-document -o --output-file -a --append-output -P --directory-prefix"
        " --save-cookies",
        FILE="--load-cookies --certificate --private-key --ca-certificate",
        SEND="--post-file --body-file",
        DATA="--post-data --body-data --method --header --user --password --http-user"
        " --http-password --ftp-user --ftp-password -U --user-agent --referer -A --accept -R"
        " --reject --progress --secure-protocol -I --include-directories -X --exclude-directories",
        NUMBER="-t --tries -T --timeout --connect-timeout --read-timeout --dns-timeout -w --wait"
        " -l --level --limit-rate -Q --quota --cut-dirs --max-redirect",
    ),
    args=(Kind.URL,),
    more_args=True,
    own_as_target=True,
    refused={
        "-i": _FROM_FILE,
        "--input-file": _FROM_FILE,
        "-H": "Con --span-hosts sale a otros equipos",
        "--span-hosts": "Con --span-hosts sale a otros equipos",
        "-e": "Cambia la configuración de wget",
        "--execute": "Cambia la configuración de wget",
    },
    note=_REDIRECTS,
)

FFUF = Tool(
    flags=_flags(
        "-c -v -s -r -ac -ic -k -recursion -sf -se -sa -noninteractive -json -ignore-body -http2"
        " -raw -or"
    ),
    values=_values(
        URL="-u -x -replay-proxy",
        WORDLIST="-w",
        DATA="-H -X -d -b -mc -ml -mr -ms -mt -mw -fc -fl -fr -fs -ft -fw -e -of -p -mode -acc -acs"
        " -recursion-strategy -mmode -fmode -enc -sni",
        NUMBER="-t -rate -timeout -maxtime -maxtime-job -recursion-depth",
        WRITE="-o -od -debug-log",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
    refused={"-request": _FROM_FILE, "-config": _FROM_FILE, "-input-cmd": "Ejecuta un comando"},
    notes={"-r": _REDIRECTS},
)

_GOBUSTER_FLAGS = _flags(
    "-q --quiet -z --no-progress --no-error -v --verbose --no-color --debug --no-tls-validation"
)
_GOBUSTER_VALUES = _values(
    WORDLIST="-w --wordlist", NUMBER="-t --threads --delay --timeout", WRITE="-o --output"
)
_GOBUSTER_WEB = _values(
    URL="-u --url --proxy",
    DATA="-H --headers -c --cookies -a --useragent -U --username -P --password -m --method",
)
GOBUSTER_DIR = Tool(
    flags=_GOBUSTER_FLAGS
    | _flags("-k -r --follow-redirect -e --expanded -f --add-slash -n --no-status -l"),
    values=_GOBUSTER_VALUES
    | _GOBUSTER_WEB
    | _values(
        DATA="-x --extensions -s --status-codes -b --status-codes-blacklist --exclude-length"
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
    notes={"-r": _REDIRECTS, "--follow-redirect": _REDIRECTS},
)
GOBUSTER_VHOST = Tool(
    flags=_GOBUSTER_FLAGS | _flags("-k -r --follow-redirect --append-domain"),
    values=_GOBUSTER_VALUES | _GOBUSTER_WEB | _values(HOST="--domain", DATA="--exclude-length"),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
    notes={"-r": _REDIRECTS, "--follow-redirect": _REDIRECTS},
)
GOBUSTER_DNS = Tool(
    flags=_GOBUSTER_FLAGS | _flags("-i --show-ips --wildcard"),
    values=_GOBUSTER_VALUES | _values(HOST="-d --domain -r --resolver"),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
)

FEROXBUSTER = Tool(
    flags=_flags(
        "-k --insecure -r --redirects -n --no-recursion -q --quiet --silent -A --random-agent -f"
        " --add-slash -e --extract-links -D --dont-filter -v -vv -g --collect-words --auto-tune"
        " --auto-bail --no-state --force-recursion -E --collect-extensions"
    ),
    values=_values(
        URL="-u --url -p --proxy -P --replay-proxy",
        WORDLIST="-w --wordlist",
        DATA="-x --extensions -H --headers -b --cookies -m --methods -a --user-agent -s"
        " --status-codes -C --filter-status -S --filter-size -W --filter-words -N --filter-lines"
        " -X --filter-regex",
        MAYBE_FILE="--data",
        NUMBER="-t --threads -d --depth -L --scan-limit --rate-limit -T --timeout --time-limit",
        WRITE="-o --output",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
    refused={"--stdin": _FROM_FILE, "--resume-from": _FROM_FILE},
    notes={"-r": _REDIRECTS, "--redirects": _REDIRECTS},
)

NIKTO = Tool(
    flags=_flags("-ssl -nossl -nointeractive -no404 -nolookup -followredirects"),
    values=_values(
        URL="-h -host -url -useproxy",
        PORT="-p -port",
        DATA="-Tuning -T -Format -id -Display -D -C -Cgidirs -ask -useragent -root -vhost",
        NUMBER="-timeout -maxtime -Pause",
        WRITE="-o -output",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why="Escáner web muy ruidoso",
    notes={"-followredirects": _REDIRECTS},
)

WHATWEB = Tool(
    flags=_flags("-v --verbose -q --quiet --no-errors"),
    values=_values(
        NUMBER="-a --aggression -t --max-threads --open-timeout --read-timeout --wait",
        DATA="-U --user-agent -H --header -c --cookie -u --user --color --colour --follow-redirect",
        PLUGINS="-p --plugins",
        HOST="--proxy",
        WRITE="--log-brief --log-verbose --log-json --log-xml",
    ),
    args=(Kind.URL_OR_RANGE,),
    more_args=True,
    refused={"-i": _FROM_FILE, "--input-file": _FROM_FILE},
    note=_REDIRECTS,
)

SQLMAP = Tool(
    flags=_flags(
        "--batch --dbs --tables --columns --dump --dump-all --schema --count --banner -b"
        " --current-user --current-db --hostname --is-dba --users --passwords --privileges --roles"
        " --random-agent --forms --flush-session --fresh-queries --no-cast --hex --parse-errors"
        " --exclude-sysdbs --smart --text-only --titles --keep-alive --null-connection -o --mobile"
        " --force-ssl --skip-static --skip-waf --common-tables --common-columns --os-shell -f"
        " --fingerprint --ignore-redirects --disable-coloring -a --all"
    ),
    values=_values(
        URL="-u --url --proxy --second-url",
        DATA="--data --cookie -p -D -T -C -U -X --dbms --os --technique --method -H"
        " --headers --header -A --user-agent --referer --string --not-string --regexp --code"
        " --prefix --suffix --where --param-del --skip --auth-type --auth-cred --csrf-token"
        " --file-read --sql-query --os-cmd --scope --test-filter --ignore-code --union-char"
        " --host",
        NUMBER="--level --risk --threads --delay --timeout --retries --time-sec -v --crawl"
        " --verbose --start --stop --first --last --union-cols",
        WRITE="--output-dir --dump-file",
        SEND="--file-write",
        PLUGINS="--tamper",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why="Ataque de inyección: muchas peticiones",
    risky={
        "--os-shell": _EXECUTES,
        "--os-cmd": _EXECUTES,
        "--sql-query": "Ejecuta SQL en el objetivo",
        "--all": "Vuelca todo",
        "-a": "Vuelca todo",
        "--dump-all": "Vuelca todas las bases de datos",
    },
    refused={
        "-r": _FROM_FILE,
        "-l": _FROM_FILE,
        "-m": _FROM_FILE,
        "-c": _FROM_FILE,
        "-g": "Busca los objetivos en Google",
        "--tor": "Sale por otra red",
        "--eval": "Ejecuta código en tu equipo",
    },
)

HYDRA = Tool(
    flags=_flags("-f -F -V -v -d -I -u -S -O -q -4 -6 -K"),
    values=_values(
        CREDENTIAL="-l -p", FILE="-L -P -C", DATA="-e -m -x", WRITE="-o", NUMBER="-t -T -w -W -c -s"
    ),
    args=(Kind.SERVICE, Kind.DATA, Kind.DATA),
    risk=Risk.HIGH,
    why=_BRUTE,
    refused={"-M": _FROM_FILE, "-R": "Repite una sesión anterior"},
)

_SSH_JUMPS = _values(USER_HOST_LIST="-J", SSH_OPTION="-o", FILE="-i")
SSH = Tool(
    flags=_flags("-v -vv -vvv -N -f -T -t -tt -n -q -C -4 -6 -A -a -X -x -Y -k -g"),
    values=_SSH_JUMPS
    | _values(
        FORWARD="-L -R",
        HOST="-W",
        DATA="-l -c -m -b",
        PORT="-p",
        DYNAMIC="-D",
    ),
    args=(Kind.USER_HOST,),
    own_as_target=True,
    refused={"-F": "Lee la configuración de un fichero", "-w": "Crea un túnel de red"},
    risky={
        "-A": "Presta tus claves SSH al objetivo",
        "-X": "Da acceso a tu escritorio al objetivo",
        "-Y": "Da acceso a tu escritorio al objetivo",
        "-g": "Abre el túnel a toda tu red",
    },
    changes_state=True,
)
SCP = Tool(
    flags=_flags("-r -p -q -C -v -B -3 -O -T -4 -6"),
    values=_SSH_JUMPS | _values(DATA="-c", PORT="-P", NUMBER="-l"),
    args=(Kind.REMOTE_PATH,),
    more_args=True,
    own_as_target=True,
    refused={"-F": "Lee la configuración de un fichero", "-S": "Ejecuta otro programa"},
)

NETCAT = Tool(
    flags=_flags("-n -v -vv -z -u -l -k -4 -6 -N -C"),
    values=_values(NUMBER="-w -q -i", PORT="-p", SHELL="-e -c"),
    args=(Kind.HOST, Kind.PORT),
    own_as_target=True,
    refused={"-x": "Sale por un proxy", "-X": "Sale por un proxy"},
    changes_state=True,
)

PING = Tool(
    flags=_flags("-n -q -v -4 -6 -D -O -f -b"),
    values=_values(NUMBER="-c -i -W -w -s -t"),
    args=(Kind.HOST,),
    risky={"-f": "Inunda el objetivo de paquetes"},
)

SMBCLIENT = Tool(
    flags=_flags("-N --no-pass -k -g -E"),
    values=_values(
        DATA="-U --user -W --workgroup -m --max-protocol --password -D --directory",
        HOST="-I --ip-address",
        SHARE="-L --list",
        PORT="-p --port",
        NUMBER="-t --timeout -b",
        SMB_COMMANDS="-c --command",
        FILE="-A --authentication-file",
    ),
    args=(Kind.SHARE, Kind.DATA),
    changes_state=True,
)
SMBMAP = Tool(
    flags=_flags("-q -v --no-banner --no-color -L"),
    values=_values(
        HOST="-H",
        CREDENTIAL="-u -p",
        DATA="-d -s -x -A --download --delete --mode",
        PORT="-P",
        SEND="--upload",
        NUMBER="--depth --timeout",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why="Enumeración de SMB",
    risky={"-x": _EXECUTES, "--delete": "Borra un fichero del objetivo"},
    refused={"--host-file": _FROM_FILE},
)
ENUM4LINUX = Tool(
    flags=_flags("-a -U -M -S -P -G -d -r -o -n -v -i -l"),
    values=_values(DATA="-u -p -w -R -k"),
    args=(Kind.HOST,),
    risk=Risk.MEDIUM,
    why="Enumeración de SMB muy visible",
)
ENUM4LINUX_NG = Tool(
    flags=_flags("-A -As -U -G -Gm -S -C -P -O -L -I -N -d -v"),
    values=_values(DATA="-u -p -w -K -H", NUMBER="-t", WRITE="-oJ -oY -oA"),
    args=(Kind.HOST,),
    clusters=False,
    risk=Risk.MEDIUM,
    why="Enumeración de SMB muy visible",
)
NETEXEC = Tool(
    flags=_flags(
        "--shares --users --groups --local-groups --pass-pol --loggedon-users --sessions --disks"
        " --computers --rid-brute --local-auth --continue-on-success --no-bruteforce --sam --lsa -k"
        " --kerberos --use-kcache --verbose --debug --admin-count --password-not-required"
        " --trusted-for-delegation --get-sid --dc-list --active-users --options"
    ),
    values=_values(
        CREDENTIAL="-u -p -H",
        DATA="-d --domain -x -X -M --module -o --spider --pattern --exec-method --query",
        PORT="--port",
        NUMBER="-t --threads --timeout --jitter",
        HOST="--kdcHost --dns-server",
    ),
    args=(Kind.NMAP,),
    more_args=True,
    clusters=False,
    risk=Risk.MEDIUM,
    why="Prueba credenciales y enumera: se ve en los logs",
    risky={
        "-x": _EXECUTES,
        "-X": _EXECUTES,
        "--sam": "Extrae credenciales del objetivo",
        "--lsa": "Extrae credenciales del objetivo",
        "--rid-brute": _BRUTE,
        "-M": "Un módulo puede cambiar cosas en el objetivo",
        "--module": "Un módulo puede cambiar cosas en el objetivo",
    },
    notes={"-p": "Si la contraseña es un fichero, las prueba todas: puede bloquear cuentas"},
)
EVIL_WINRM = Tool(
    flags=_flags("-S --ssl -N --no-colors -n"),
    values=_values(
        HOST="-i --ip",
        DATA="-u --user -p --password -H --hash -r --realm -U --url",
        PORT="-P --port",
        FILE="-s --scripts -e --executables -c --pub-key -k --priv-key",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why="Abre una shell en el objetivo",
    changes_state=True,
)
DIG = Tool(
    flags=_flags("-4 -6"),
    values=_values(PORT="-p", DATA="-t", HOST="-x -q"),
    args=(Kind.DIG,),
    more_args=True,
    clusters=False,
    refused={"-f": _FROM_FILE},
)
FTP = Tool(
    flags=_flags("-n -v -i -p -a -d -g"),
    args=(Kind.HOST, Kind.PORT),
    changes_state=True,
)
TELNET = Tool(
    flags=_flags("-4 -6 -8 -E -K -L -a"),
    values=_values(DATA="-l"),
    args=(Kind.HOST, Kind.PORT),
    changes_state=True,
)
REDIS_CLI = Tool(
    flags=_flags("--no-auth-warning --raw --no-raw --scan --bigkeys --tls --insecure"),
    values=_values(HOST="-h", PORT="-p", DATA="-a --pass --user --pattern", NUMBER="-n -r -i"),
    args=(Kind.DATA,),
    more_args=True,
    clusters=False,
    changes_state=True,
    risk=Risk.MEDIUM,
    why="Puede leer y cambiar los datos del servidor",
)
MYSQL = Tool(
    flags=_flags("-p --password -N -B -s -v -t --skip-ssl -A -C"),
    values=_values(HOST="-h --host", PORT="-P --port", DATA="-u --user -D --database", SQL="-e"),
    args=(Kind.DATA,),
    clusters=False,
    glued=re.compile(r"-[pu].+|--password=.*", re.DOTALL),
    changes_state=True,
    risk=Risk.MEDIUM,
    why="Puede leer y cambiar los datos del servidor",
)
LDAPSEARCH = Tool(
    flags=_flags("-x -LLL -LL -L -W -Z -ZZ -v -n"),
    values=_values(URL="-H", HOST="-h", PORT="-p", DATA="-D -w -b -s -E -o", NUMBER="-l -z"),
    args=(Kind.DATA,),
    more_args=True,
    clusters=False,
    refused={"-f": _FROM_FILE},
)
SNMPWALK = Tool(
    flags=_flags("-On -Of -Os -Oa -Oq -Ov -Oqv"),
    values=_values(DATA="-v -c -u -l -a -A -x -X", NUMBER="-t -r"),
    args=(Kind.HOST, Kind.DATA),
    clusters=False,
    glued=re.compile(r"-v(?:1|2c|3)"),
)
SHOWMOUNT = Tool(
    flags=_flags("-e -a -d --exports --all --directories --no-headers"), args=(Kind.HOST,)
)
RPCCLIENT = Tool(
    flags=_flags("-N --no-pass -k"),
    values=_values(DATA="-U --user -W --workgroup", PORT="-p --port", SMB_COMMANDS="-c --command"),
    args=(Kind.HOST,),
    changes_state=True,
)
WPSCAN = Tool(
    flags=_flags(
        "--random-user-agent --rua --disable-tls-checks --no-update --force --no-banner --stealthy"
        " -v --verbose --ignore-main-redirect"
    ),
    values=_values(
        URL="--url --proxy",
        DATA="-e --enumerate --plugins-detection --detection-mode -f --format --user-agent"
        " --cookie-string --http-auth --headers --wp-content-dir --password-attack",
        CREDENTIAL="-U --usernames -P --passwords",
        NUMBER="-t --max-threads --throttle --request-timeout --connect-timeout",
        WRITE="-o --output",
    ),
    clusters=False,
    risk=Risk.MEDIUM,
    why=_NOISY,
    risky={"-P": _BRUTE, "--passwords": _BRUTE},
    refused={"--api-token": "Consulta también wpscan.com, que no es un objetivo"},
)
MSFVENOM = Tool(
    flags=_flags("--smallest"),
    values=_values(
        DATA="-p --payload -f --format -e --encoder -b --bad-chars -a --arch --platform -v"
        " --var-name -l --list --encrypt --encrypt-key --service-name",
        NUMBER="-i --iterations -n --nopsled",
        FILE="-x --template",
        WRITE="-o --out",
    ),
    args=(Kind.PAYLOAD,),
    more_args=True,
    clusters=False,
    needs_host=False,
    own_as_target=True,
    risk=Risk.HIGH,
    why="Crea un ejecutable que abre una shell",
)

NETWORK_TOOLS: Mapping[str, Tool] = {
    "nmap": NMAP,
    "curl": CURL,
    "wget": WGET,
    "ffuf": FFUF,
    "gobuster dir": GOBUSTER_DIR,
    "gobuster vhost": GOBUSTER_VHOST,
    "gobuster dns": GOBUSTER_DNS,
    "feroxbuster": FEROXBUSTER,
    "nikto": NIKTO,
    "whatweb": WHATWEB,
    "sqlmap": SQLMAP,
    "hydra": HYDRA,
    "ssh": SSH,
    "scp": SCP,
    "nc": NETCAT,
    "netcat": NETCAT,
    "ncat": NETCAT,
    "ping": PING,
    "smbclient": SMBCLIENT,
    "smbmap": SMBMAP,
    "enum4linux": ENUM4LINUX,
    "enum4linux-ng": ENUM4LINUX_NG,
    **{
        f"{name} {protocol}": NETEXEC
        for name in ("nxc", "netexec", "crackmapexec", "cme")
        for protocol in "smb winrm ssh ldap mssql rdp ftp wmi vnc".split()
    },
    "evil-winrm": EVIL_WINRM,
    "dig": DIG,
    "ftp": FTP,
    "telnet": TELNET,
    "redis-cli": REDIS_CLI,
    "mysql": MYSQL,
    "ldapsearch": LDAPSEARCH,
    "snmpwalk": SNMPWALK,
    "showmount": SHOWMOUNT,
    "rpcclient": RPCCLIENT,
    "wpscan": WPSCAN,
    "msfvenom": MSFVENOM,
}


def _local(
    flags: str = "",
    args: tuple[Kind, ...] = (Kind.FILE,),
    risk: Risk = Risk.LOW,
    why: str = "Solo lee en tu equipo",
    glued: str | None = None,
    clusters: bool = True,
    risky: Mapping[str, str] | None = None,
    dash_values: bool = False,
    **values: str,
) -> Tool:
    return Tool(
        flags=_flags(flags),
        values=_values(**values),
        args=args,
        more_args=True,
        clusters=clusters,
        glued=re.compile(glued) if glued else None,
        needs_host=False,
        risk=risk,
        why=why,
        risky=risky or {},
        dash_values=dash_values,
    )


_WRITES = (Kind.WRITE,)
_CRACKING = "Usa mucha CPU o GPU, solo en tu equipo"
_DESTROYS = "Borra datos de tu equipo"
_GREP = _local(
    "-i -v -r -R -n -l -L -c -o -E -F -P -w -x -h -H -a -s -q --color --only-matching --recursive"
    " --ignore-case --text",
    args=(Kind.DATA, Kind.FILE),
    DATA="-e --include --exclude --exclude-dir",
    NUMBER="-A -B -C -m",
    FILE="-f",
    glued=r"-[ABC]\d+|--color=\w+",
)
_HASH = _local("-c -b --check")

# Programs that neither use the network nor run others, with the options they do neither with.
LOCAL_TOOLS: Mapping[str, Tool] = {
    "cat": _local("-n -b -A -e -t -v -s -E -T"),
    "echo": _local("-n -e -E", args=(Kind.DATA,)),
    "printf": _local(args=(Kind.DATA,)),
    "ls": _local("-l -a -A -h -t -r -R -S -d -1 -i -n -s -F --all --color"),
    "pwd": _local(),
    "whoami": _local(),
    "id": _local("-u -g -G -n", args=(Kind.DATA,)),
    "uname": _local("-a -r -s -m -n -v -o"),
    "head": _local("-q -v", NUMBER="-n -c", glued=r"-\d+"),
    "tail": _local("-q -v -f -F", NUMBER="-n -c", glued=r"-\d+"),
    "wc": _local("-l -w -c -m -L"),
    "sort": _local("-u -n -r -h -V -f -b -g -R -z", DATA="-k -t", WRITE="-o"),
    "uniq": _local("-c -d -u -i", args=(Kind.FILE, Kind.WRITE)),
    "cut": _local("-s", DATA="-d -f -c -b --output-delimiter"),
    "tr": _local("-d -s -c", args=(Kind.DATA,)),
    "grep": _GREP,
    "egrep": _GREP,
    "fgrep": _GREP,
    "strings": _local("-a", NUMBER="-n", DATA="-e -t", glued=r"-\d+"),
    "file": _local("-b -i -k -L"),
    "stat": _local("-L", DATA="-c"),
    "xxd": _local("-r -p -i -u", args=(Kind.FILE, Kind.WRITE), NUMBER="-l -s -c -g"),
    "hexdump": _local("-C -v", NUMBER="-n -s"),
    "od": _local("-c -x -v", DATA="-A -t", NUMBER="-N -j"),
    "base64": _local("-d -i --decode --ignore-garbage", NUMBER="-w --wrap"),
    "base32": _local("-d -i --decode", NUMBER="-w --wrap"),
    "rev": _local(),
    "md5sum": _HASH,
    "sha1sum": _HASH,
    "sha256sum": _HASH,
    "sha512sum": _HASH,
    "diff": _local("-u -r -q -y -i -w -B"),
    "jq": _local("-r -c -s -n -e -S -M", args=(Kind.DATA, Kind.FILE)),
    "exiftool": _local("-a -u -g -s -G"),
    "binwalk": _local("-B -A"),
    "hashid": _local("-m -j -e", args=(Kind.DATA,), clusters=False),
    "searchsploit": _local("-t -e -s -w -c -o -j -m --id", args=(Kind.DATA,), FILE="--nmap"),
    "john": _local(
        "--show --fork --incremental --single --list --test --rules --wordlist",
        clusters=False,
        risk=Risk.MEDIUM,
        why=_CRACKING,
        glued=r"--(?:format|wordlist|rules|incremental|mask|fork|session|min-length|max-length"
        r"|show|list|users)=[^\s]+",
    ),
    "hashcat": _local(
        "--show --force -O --username --quiet --left --potfile-disable --status",
        args=(Kind.DATA,),
        clusters=False,
        risk=Risk.MEDIUM,
        why=_CRACKING,
        NUMBER="-m -a -w -D -d",
        FILE="-r",
        WRITE="-o",
        glued=r"-[maw]\d+",
    ),
    "zip2john": _local(),
    "ssh2john": _local(),
    "mkdir": _local("-p -v", args=_WRITES, why="Crea una carpeta en tu equipo"),
    "touch": _local(args=_WRITES, why="Crea un fichero en tu equipo"),
    "tee": _local("-a", args=_WRITES, why="Escribe un fichero en tu equipo"),
    "cp": _local("-r -R -a -v -p -n -f -i", args=_WRITES, why="Copia ficheros en tu equipo"),
    "mv": _local("-v -n -f -i", args=_WRITES, why="Mueve ficheros en tu equipo"),
    "chmod": _local("-R -v", args=(Kind.DATA, Kind.WRITE), why="Cambia permisos en tu equipo"),
    "gunzip": _local("-k -v -c -f -l", args=_WRITES, why="Descomprime en tu equipo"),
    "unzip": _local(
        "-l -o -q -n -v", args=(Kind.FILE,), WRITE="-d", DATA="-P", why="Descomprime en tu equipo"
    ),
    "tar": _local(
        "-x -t -z -j -J -v --list --extract --gzip --verbose",
        WRITE="-C --directory",
        FILE="-f --file",
        glued=r"[xt][zjJv]{0,3}f",
        why="Descomprime en tu equipo",
    ),
    "rm": _local("-r -R -f -v -i -d", args=_WRITES, risk=Risk.HIGH, why=_DESTROYS),
    "shred": _local("-u -v -z -f", args=_WRITES, risk=Risk.HIGH, why=_DESTROYS, NUMBER="-n"),
    "wipefs": _local("-a -f", args=_WRITES, risk=Risk.HIGH, why=_DESTROYS),
    "find": _local(
        "-print -print0 -ls -empty -readable -writable -executable",
        clusters=False,
        DATA="-name -iname -type -size -perm -user -group -path -ipath -mtime -mmin",
        NUMBER="-maxdepth -mindepth",
        FILE="-newer",
        dash_values=True,
    ),
    "awk": _local(args=(Kind.DATA, Kind.FILE), DATA="-F", clusters=False, glued=r"-F.{1,3}"),
    "sed": _local("-n -E -r", args=(Kind.DATA, Kind.FILE)),
}
# What awk and sed run can also connect or execute: only these programs are accepted.
SAFE_PROGRAMS: Mapping[str, re.Pattern[str]] = {
    "awk": re.compile(
        r"(?:NR\s*[=<>!]=?\s*\d+\s*)?(?:/[\w .:\-]+/\s*)?(?:\{\s*print(?:\s+[$][\w]+"
        r"(?:\s*,\s*[$][\w]+)*)?\s*\})?"
    ),
    "sed": re.compile(
        r"\d*(?:,(?:\d+|\$))?[pdq]|s/[^/\n\\]*/[^/\n\\]*/[gpI\d]{0,3}|/[^/\n\\]*/[pd]"
    ),
}

# Run something else as it is: what matters is the command that follows.
WRAPPERS: Mapping[str, re.Pattern[str] | None] = {
    "sudo": None,
    "timeout": re.compile(r"\d+(?:\.\d+)?[smhd]?"),
}

# Options that open a shell in the target: the next line would be typed there.
SHELL_OPTIONS = frozenset({"--os-shell"})

# What only reads in the target. Anything else may change or delete something there.
SMB_READS = frozenset(
    "ls dir cd pwd get mget more recurse prompt lcd help du allinfo volume showacls exit quit q"
    " enumdomusers enumdomgroups enumdomains enumprivs querydominfo queryuser querygroup"
    " querygroupmem queryusergroups querydispinfo lookupnames lookupsids lsaquery lsaenumsid"
    " srvinfo netshareenum netshareenumall netsharegetinfo getdompwinfo getusername".split()
)
REDIS_READS = frozenset(
    "ping info keys get mget scan dbsize type hgetall hget hkeys llen lrange smembers scard zrange"
    " ttl exists strlen echo auth select lastsave time".split()
)
# They make the server connect to another one.
REDIS_CONNECTS = frozenset({"slaveof", "replicaof", "migrate", "cluster", "sentinel"})
SQL_CHANGES = re.compile(
    r"\b(?:drop|delete|truncate|update|insert|alter|grant|revoke|create|replace|rename|set|call"
    r"|load|outfile|dumpfile|shutdown|kill)\b",
    re.IGNORECASE,
)

# After one of these, the rest of the block may run somewhere else or mean another thing.
STATE_CHANGERS = frozenset(
    """
    . alias bash bg bindkey builtin cd chroot chsh command declare dirs disown docker emulate
    enable env eval exec exit export fc fg function hash kubectl local logout msfconsole newgrp node
    perl php popd psql pushd python python2 python3 read rlwrap ruby screen set setopt sh shopt
    source sqlite3 su tmux trap typeset ulimit umask unalias unset unsetopt wsl zsh
    """.split()
)

INTERPRETERS = frozenset(
    "sh bash dash ash ksh zsh fish python python2 python3 perl ruby php node lua pwsh".split()
)

# Names of tools that destroy or flood, known or not.
DANGEROUS: Mapping[str, str] = {
    **dict.fromkeys(("rm", "shred", "wipefs", "srm", "wipe"), _DESTROYS),
    **dict.fromkeys(("dd", "fdisk", "parted", "sfdisk", "blkdiscard"), "Puede borrar un disco"),
    **dict.fromkeys(("hydra", "medusa", "ncrack", "patator", "crowbar", "kerbrute"), _BRUTE),
    **dict.fromkeys(
        ("hping3", "slowhttptest", "slowloris", "goldeneye", "siege", "t50", "ab", "wrk"),
        "Puede tirar el servicio",
    ),
    **dict.fromkeys(("rsync", "sftp", "tftp"), "Puede enviar ficheros tuyos"),
}

# nmap scripts that only talk to the target. The others may ask third parties (vulners, whois,
# geolocation) or scan the whole network, and so may the vuln, safe, discovery and external groups.
NMAP_SCRIPT = re.compile(
    r"default|version|auth|brute|banner"
    r"|(?:smb|smb2|ftp|ssh|ssh2|mysql|ms-sql|rdp|ldap|nfs|rpc|snmp|imap|pop3|vnc|redis|mongodb|ssl)"
    r"-[a-z0-9*-]+|(?:smb|ftp|ssh|mysql|nfs|snmp|ssl)\*|rpcinfo"
    r"|http-(?:title|enum|headers|methods|robots\.txt|server-header|shellshock|auth|config-backup"
    r"|git|webdav-scan|ntlm-info|passwd|sql-injection|put|php-version|security-headers"
    r"|wordpress-enum|wordpress-users|vuln-[a-z0-9-]+)"
)
NMAP_LOUD_SCRIPT = re.compile(
    r"brute|.*\*.*|.*-(?:brute|flood|vuln|psexec|xp-cmdshell)[a-z0-9-]*|ssh-run|http-(?:shellshock|put|sql.*)"
)

# ssh -o: only the ones that change neither where it connects nor what it runs here.
SSH_SAFE_OPTIONS = frozenset(
    "stricthostkeychecking userknownhostsfile hostkeyalgorithms kexalgorithms"
    " pubkeyacceptedalgorithms pubkeyacceptedkeytypes ciphers macs connecttimeout"
    " preferredauthentications passwordauthentication pubkeyauthentication identitiesonly loglevel"
    " serveraliveinterval batchmode numberofpasswordprompts exitonforwardfailure".split()
)
