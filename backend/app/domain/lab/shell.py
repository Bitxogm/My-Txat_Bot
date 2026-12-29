"""Reads a shell line into its simple commands, or says why it can't be sure of what it does.

It isn't a shell: it accepts the small part of the syntax that bash and zsh read the same way, and
fails closed with everything else (variables, substitutions, braces, heredocs, loops…).
"""

import re
from dataclasses import dataclass, field

MAX_COMMAND_CHARS = 4000


class UnclearCommandError(ValueError):
    """The command can't be read for sure. The message is the reason, for the user."""


@dataclass(frozen=True, slots=True)
class Word:
    """A word, already without quotes.

    Attributes:
        text: What the program receives.
        glob: Whether the shell may replace it with the names of some files.
    """

    text: str
    glob: bool = False


@dataclass(frozen=True, slots=True)
class Redirection:
    """A redirection to or from a file (``2>&1`` and the like are left out)."""

    writes: bool
    path: str


@dataclass(slots=True)
class SimpleCommand:
    """One program with its arguments.

    Attributes:
        words: The program and its arguments.
        redirections: Its files.
        text_input: The ``<<<`` string it reads, if any.
        piped: Whether it reads what the previous command writes.
    """

    words: list[Word] = field(default_factory=list)
    redirections: list[Redirection] = field(default_factory=list)
    text_input: str | None = None
    piped: bool = False


_KEYWORDS = frozenset(
    "if then else elif fi for foreach while until do done case esac select repeat function time"
    " coproc end always nocorrect noglob [[ ]] { } !".split()
)
# A comment by itself is only left out when it would do nothing in a shell that doesn't accept them
# (zsh by default): plain words, without operators. After a command they would be its arguments.
_COMMENT = re.compile(r"#(?:[^\W_]|[ \t,:()¿?¡\-/%+#']|\.(?=\s|$))*")
_OPERATORS = ("&&", "||", "|&", ";", "|", "&")
_DESCRIPTOR = re.compile(r"(?:&(?:\d|-))(?=[\s;|&<>]|$)")


class _Reader:
    def __init__(self, line: str) -> None:
        self.line = line
        self.pos = 0
        self.commands: list[SimpleCommand] = [SimpleCommand()]
        self.text: list[str] = []
        self.in_word = False
        self.quoted = False
        self.glob = False
        self.pending: str | None = None  # the redirection that waits for its file

    def fail(self, reason: str) -> UnclearCommandError:
        return UnclearCommandError(reason)

    def end_word(self) -> None:
        if not self.in_word:
            return
        word = Word("".join(self.text), self.glob)
        current = self.commands[-1]
        if self.pending is None:
            if not current.words and not self.quoted and word.text in _KEYWORDS:
                raise self.fail("Es una estructura del shell, no un comando simple")
            current.words.append(word)
        elif self.pending == "<<<":
            current.text_input = word.text
        else:
            if word.glob:
                raise self.fail("Redirige a un fichero que depende de los que haya")
            current.redirections.append(Redirection(self.pending != "<", word.text))
        self.pending = None
        self.text, self.in_word, self.quoted, self.glob = [], False, False, False

    def end_command(self, operator: str) -> None:
        self.end_word()
        if self.pending is not None or not self.commands[-1].words:
            raise self.fail("Le falta una parte")
        self.commands.append(SimpleCommand(piped=operator in ("|", "|&")))

    def single_quotes(self) -> None:
        end = self.line.find("'", self.pos + 1)
        if end < 0:
            raise self.fail("Tiene unas comillas sin cerrar")
        self.text.append(self.line[self.pos + 1 : end])
        self.pos = end + 1
        self.in_word = self.quoted = True

    def double_quotes(self) -> None:
        self.pos += 1
        self.in_word = self.quoted = True
        while self.pos < len(self.line):
            char = self.line[self.pos]
            if char == '"':
                self.pos += 1
                return
            if char in "$`":
                raise self.fail("Usa una variable o el resultado de otro comando")
            if char == "!":
                raise self.fail("Usa «!», que el shell puede cambiar por otro comando")
            if char == "\\" and self.line[self.pos + 1 : self.pos + 2] in ("$", "`", '"', "\\"):
                self.pos += 1
                char = self.line[self.pos]
            self.text.append(char)
            self.pos += 1
        raise self.fail("Tiene unas comillas sin cerrar")

    def redirection(self) -> None:
        rest = self.line[self.pos :]
        if re.match(r"<[^\s<>&|;]{1,40}>", rest):
            raise self.fail("Tiene un hueco por rellenar")
        both = rest.startswith("&>")
        # "2>": the number belongs to the redirection only if it is a whole word.
        if self.in_word and not both:
            if not self.quoted and re.fullmatch(r"\d", "".join(self.text)):
                self.text, self.in_word, self.glob = [], False, False
            else:
                self.end_word()
        else:
            self.end_word()
        if self.pending is not None:
            raise self.fail("Tiene una redirección a medias")
        if rest.startswith("<<<"):
            operator = "<<<"
        elif rest.startswith("<<"):
            raise self.fail("Lleva un heredoc: al pegarlo se puede ejecutar cada línea")
        else:
            operator = next(
                o for o in ("&>>", "&>", ">>", ">|", "<>", ">", "<") if rest.startswith(o)
            )
        if operator == "<>":
            raise self.fail("Usa una redirección poco habitual")
        self.pos += len(operator)
        if operator in (">", "<") and (m := _DESCRIPTOR.match(self.line, self.pos)):
            self.pos = m.end()
            return
        if self.line[self.pos : self.pos + 1] in ("&", "(", ">", "<", "|"):
            raise self.fail("Usa una redirección poco habitual")
        self.pending = operator

    def read(self) -> list[SimpleCommand]:
        line = self.line
        while self.pos < len(line):
            char = line[self.pos]
            if char in " \t":
                self.end_word()
                self.pos += 1
            elif char == "'":
                self.single_quotes()
            elif char == '"':
                self.double_quotes()
            elif char == "\\":
                if self.pos + 1 >= len(line) or line[self.pos + 1] == "\n":
                    raise self.fail(
                        "Está partido en varias líneas: al pegarlo se puede ejecutar cada una"
                    )
                self.text.append(line[self.pos + 1])
                self.in_word = self.quoted = True
                self.pos += 2
            elif char in "$`":
                raise self.fail("Usa una variable o el resultado de otro comando")
            elif char in "{}":
                raise self.fail("Usa llaves, que el shell puede convertir en varios argumentos")
            elif char in "()":
                raise self.fail("Usa paréntesis, que ejecutan otros comandos")
            elif char == "!":
                raise self.fail("Usa «!», que el shell puede cambiar por otro comando")
            elif char == "#" and not self.in_word:
                if any(command.words for command in self.commands):
                    raise self.fail(
                        "Lleva un comentario detrás, que zsh puede leer como más argumentos"
                    )
                if not _COMMENT.fullmatch(line, self.pos):
                    raise self.fail("Tiene un comentario que el shell podría ejecutar")
                break
            elif char in "<>" or line.startswith("&>", self.pos):
                self.redirection()
            elif operator := next((o for o in _OPERATORS if line.startswith(o, self.pos)), None):
                self.end_command(operator)
                self.pos += len(operator)
            elif (
                char == "~" and not self.in_word and not re.match(r"~(?=/|\s|$)", line[self.pos :])
            ):
                raise self.fail("Usa la carpeta de otro usuario")
            elif char == "=" and not self.in_word:
                raise self.fail("Empieza una palabra por «=», que zsh interpreta")
            elif char == "^" or not char.isascii() or not char.isprintable():
                raise self.fail("Tiene caracteres que cada shell lee de una manera")
            else:
                if char in "*?[":
                    if not self.in_word:
                        raise self.fail("Un comodín inicial puede convertirse en una opción")
                    self.glob = True
                self.text.append(char)
                self.in_word = True
                self.pos += 1
        self.end_word()
        if self.pending is not None:
            raise self.fail("Tiene una redirección a medias")
        if not self.commands[-1].words:
            # "nmap … &" and "nmap … ;" end well; a pipe to nothing doesn't.
            if len(self.commands) > 1 and re.search(r"(?<![;&|])[;&]\s*$", line):
                self.commands.pop()
            elif len(self.commands) > 1 or self.commands[-1].redirections:
                raise self.fail("Le falta una parte")
        return [command for command in self.commands if command.words]


def read_line(line: str) -> list[SimpleCommand]:
    """The simple commands of a line, in order. Empty for a blank line or a comment.

    Args:
        line: One line, as it would be pasted in a terminal.

    Returns:
        Its commands.

    Raises:
        UnclearCommandError: The shell could do something else than what the text shows.
    """
    if len(line) > MAX_COMMAND_CHARS:
        raise UnclearCommandError("Es demasiado largo para comprobarlo")
    return _Reader(line).read()
