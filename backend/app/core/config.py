"""Settings from the environment and backend/.env (pydantic-settings), including the PROVIDER_*
families (ADR-019).
"""

import ipaddress
import re
import unicodedata
from collections.abc import Collection
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, model_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# Provider names go into environment variable names (PROVIDER_<NAME>_...): letters and digits.
PROVIDER_NAME = re.compile(r"^[a-z0-9]{1,20}$")
RESERVED_PROVIDER_NAMES = frozenset({"ollama"})
DEFAULT_PROVIDER_CONTEXT_TOKENS = 6000
_PROVIDER_PREFIX = "provider_"

# RAG sources (ADR-027): RAG_SOURCES=hacktricks and RAG_SOURCE_<NAME>_PATH/_VISIBILITY/_URL,
# plus the optional _FORMAT and _LABEL (ADR-029).
_RAG_SOURCE_PREFIX = "rag_source_"
LEXICAL_INDEX_FILE = "lexical.sqlite3"
# Apart from the public one: opened only for local models, rebuilt from scratch (ADR-029).
LOCAL_LEXICAL_INDEX_FILE = "lexical-local.sqlite3"
# Built-in source names: the corrections live in the database, never in a folder.
RESERVED_RAG_SOURCE_NAMES = frozenset({"corrections"})
RagVisibility = Literal["public", "private", "local"]
# One loader per format (adapters/rag/files.py).
RagFormat = Literal["markdown", "gtfobins", "man"]
MAX_RAG_LABEL_CHARS = 40


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _bool(value: str, key: str) -> bool:
    lowered = value.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("", "0", "false", "no", "off"):
        return False
    raise ValueError(f"{key.upper()} debe ser true o false")


_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def is_ollama_cloud_model(model: str) -> bool:
    """Whether an Ollama model id is one of its cloud models (``gpt-oss:120b-cloud``,
    ``x:cloud``, ``x-cloud``), which Ollama runs on ollama.com instead of on this machine."""
    name, _, tag = model.strip().lower().partition(":")
    return tag == "cloud" or tag.endswith("-cloud") or name.endswith("-cloud")


def _is_private_host(host: str) -> bool:
    """Loopback, private (RFC 1918), Tailscale (100.64.0.0/10, *.ts.net) or a single-label
    name such as host.docker.internal or localhost: never a public internet host.

    A single-label name is trusted because the operator writes it (`ollama` in the Compose); a
    resolv.conf ``search`` domain could still map it elsewhere (docs/security.md).
    """
    host = host.lower().rstrip(".")
    if host in ("localhost", "host.docker.internal") or host.endswith((".ts.net", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # single-label LAN name
    return address.is_loopback or address.is_private or address in _TAILSCALE


def _checked_url(name: str, url: str, has_key: bool, local: bool) -> str:
    parts = urlsplit(url)
    variable = f"PROVIDER_{name.upper()}_BASE_URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{variable} debe ser una URL http(s) con host")
    if parts.username or parts.password:
        raise ValueError(f"{variable} no puede llevar usuario ni contraseña; usa _API_KEY")
    private = _is_private_host(parts.hostname)
    if local and not private:
        # _LOCAL hides the "leaves your network" warnings: only for servers that don't leave it.
        raise ValueError(
            f"PROVIDER_{name.upper()}_LOCAL=true solo para servidores en esta máquina, la LAN o"
            f" Tailscale; {variable} apunta a un host público"
        )
    if has_key and parts.scheme == "http" and not private:
        raise ValueError(f"{variable} usa http con clave hacia un host público: usa https")
    return url


class ProviderConfig(BaseModel):
    """One OpenAI-compatible provider (ADR-019): Groq, OpenRouter, LM Studio, llama.cpp..."""

    model_config = ConfigDict(frozen=True)

    name: str
    base_url: str
    api_key: SecretStr = SecretStr("")
    # Allowlist of model ids; empty = every chat model the provider lists.
    models: list[str] = Field(default_factory=list)
    # Model ids that accept images (the OpenAI-style /models list doesn't say).
    vision_models: list[str] = Field(default_factory=list)
    # Budget to fit the history into (ADR-018). For a local server it must match the window the
    # model was loaded with; for Groq's free tier it must stay under its tokens-per-minute limit.
    context_tokens: int = Field(default=DEFAULT_PROVIDER_CONTEXT_TOKENS, ge=1024, le=1_000_000)
    # True when the server runs on this machine (LM Studio, llama.cpp): nothing leaves it, so the
    # app treats its models as local (no "leaves your network" warnings).
    local: bool = False
    # Sent as "reasoning_effort" when set. "none" turns reasoning off on servers that support it
    # (LM Studio with Qwen3.x), like OLLAMA_THINK=false for Ollama: otherwise these models spend
    # minutes and the length budget thinking (in reasoning_content) before the first word.
    # Values depend on the server and model (Groq's gpt-oss: low/medium/high, no "none").
    reasoning_effort: str = Field(default="", pattern=r"^[a-z]{0,16}$")
    # Variable to point at when the key is rejected.
    key_variable: str = ""


class RagSourceConfig(BaseModel):
    """One folder indexed for the RAG (ADR-027, ADR-029), declared in RAG_SOURCE_<NAME>_*.

    The path is only checked lexically here; adapters/rag/files.py resolves it and refuses
    anything outside RAG_SOURCES_DIR when reading.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    path: str
    # Local by default: a forgotten variable never sends the source to a cloud model, whatever
    # the user's switch says.
    visibility: RagVisibility = "local"
    # Public URL template with {path} (relative path without .md, README -> index); "" = none.
    url_template: str = ""
    format: RagFormat = "markdown"
    # What the user sees in "Fuentes"; the model always gets the name.
    label: str = ""


def _checked_label(variable: str, label: str) -> str:
    # No control or format characters (bidi overrides, zero width): it could pass for another name.
    if len(label) > MAX_RAG_LABEL_CHARS or any(
        unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") for c in label
    ):
        raise ValueError(
            f"{variable} admite {MAX_RAG_LABEL_CHARS} caracteres como mucho, sin caracteres de"
            " control"
        )
    return label


def _checked_visibility(variable: str, value: str) -> RagVisibility:
    if value in ("", "local"):
        return "local"
    if value == "public":
        return "public"
    if value == "private":
        return "private"
    raise ValueError(f"{variable} debe ser public, private o local")


def _checked_format(variable: str, value: str) -> RagFormat:
    if value in ("", "markdown"):
        return "markdown"
    if value == "gtfobins":
        return "gtfobins"
    if value == "man":
        return "man"
    raise ValueError(f"{variable} debe ser markdown, gtfobins o man")


def _checked_url_template(variable: str, template: str) -> str:
    parts = urlsplit(template.replace("{path}", "x"))
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError(f"{variable} debe ser una URL https con host")
    if template.count("{path}") != 1:
        raise ValueError(f"{variable} debe llevar {{path}} una vez")
    return template


class _ProviderVariables(PydanticBaseSettingsSource):
    """Collects every PROVIDER_<NAME>_<FIELD> and RAG_SOURCE_<NAME>_<FIELD> variable
    (environment over .env file), which can't be declared as fixed fields because the names are
    chosen by the user."""

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        env: PydanticBaseSettingsSource,
        dotenv: PydanticBaseSettingsSource,
    ) -> None:
        super().__init__(settings_cls)
        self._env = env
        self._dotenv = dotenv

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        providers: dict[str, str] = {}
        rag_sources: dict[str, str] = {}
        for source in (self._dotenv, self._env):  # later wins: the environment
            if isinstance(source, EnvSettingsSource | DotEnvSettingsSource):
                for key, value in source.env_vars.items():
                    if value is None:
                        continue
                    if key.lower().startswith(_PROVIDER_PREFIX):
                        providers[key.lower()] = value
                    elif key.lower().startswith(_RAG_SOURCE_PREFIX):
                        rag_sources[key.lower()] = value
        return {"provider_variables": providers, "rag_source_variables": rag_sources}


class Settings(BaseSettings):
    """All configuration of the backend. Read it through get_settings(); never os.environ
    directly.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    ollama_base_url: str = "http://localhost:11434"
    ollama_timeout_seconds: float = Field(default=2.0, gt=0)
    ollama_chat_read_timeout_seconds: float = Field(default=300.0, gt=0)
    ollama_think: bool = False
    # Sent as keep_alive with every chat request: how long Ollama keeps the model loaded after
    # answering. Its default (5m) unloads it between questions, and reloading a 9-35B model on
    # an 8 GB GPU takes over a minute. Ollama durations: "30m", "1h", "0" (unload now), "-1".
    ollama_keep_alive: str = Field(default="30m", pattern=r"^-?\d+(ms|s|m|h)?$")
    # Context window (tokens) for local models when the personality doesn't set num_ctx. Ollama's
    # own default (4096) fills up in two or three turns with an image or long answers.
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    # Summarise the old messages that no longer fit instead of dropping them (ADR-030). Only with
    # local models.
    history_summary: bool = True
    default_model: str = ""

    # OpenAI-compatible providers (ADR-019): PROVIDERS=groq,lmstudio and, for each one,
    # PROVIDER_<NAME>_BASE_URL, _API_KEY, _MODELS, _VISION_MODELS, _CONTEXT_TOKENS, _LOCAL.
    providers: str = ""
    provider_variables: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    provider_timeout_seconds: float = Field(default=10.0, gt=0)

    # DEPRECATED (ADR-019): the single cloud slot. Used only when PROVIDERS is empty and
    # CLOUD_API_KEY is set; it becomes one provider named CLOUD_NAME (groq).
    cloud_name: str = Field(default="groq", pattern=r"^[a-z0-9-]{1,20}$")
    cloud_base_url: str = "https://api.groq.com/openai/v1"
    cloud_api_key: SecretStr = SecretStr("")
    # Comma-separated allowlist of model ids; empty = every chat model the provider lists.
    cloud_models: str = ""
    cloud_timeout_seconds: float = Field(default=10.0, gt=0)
    # Groq's free tier allows ~8000 tokens per minute: one request can't use more.
    cloud_context_tokens: int = Field(
        default=DEFAULT_PROVIDER_CONTEXT_TOKENS, ge=1024, le=1_000_000
    )
    # Comma-separated cloud model ids that accept images (the OpenAI-style /models list doesn't
    # say). Defaults: Groq's vision models.
    cloud_vision_models: str = (
        "meta-llama/llama-4-scout-17b-16e-instruct,meta-llama/llama-4-maverick-17b-128e-instruct"
    )

    database_url: str = "sqlite:///./data/txatbot.db"

    # Without "Recordarme" the cookie goes when the browser is closed, and the session after this.
    session_ttl_hours: int = Field(default=72, gt=0)
    # With it, both last this long.
    session_remember_days: int = Field(default=30, gt=0)
    # Only set to true when the app is served over HTTPS; browsers drop Secure cookies on HTTP.
    cookie_secure: bool = False
    # Failed attempts per account; the whole server allows ten times as many.
    login_max_failures: int = Field(default=5, gt=0)
    login_window_seconds: int = Field(default=300, gt=0)

    cors_origins: str = "http://localhost:5173"
    # Extra names the app is opened with. IP addresses and names of a home network always work.
    allowed_hosts: str = ""

    # RAG (ADR-027, docs/specs/rag.md). Sources are folders of markdown inside rag_sources_dir.
    rag_sources: str = ""
    rag_source_variables: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    rag_sources_dir: str = "./data/rag/sources"
    # ChromaDB's folder (ADR-027): inside data/, so it is in the backups.
    rag_index_dir: str = "./data/rag/chroma"
    rag_embed_model: str = "embeddinggemma:300m"
    # Cosine similarity a fragment needs to be sent (ADR-027: relevant >= 0.37, off-topic <= 0.23
    # with embeddinggemma). Tuned with the eval battery (Phase 4.3).
    rag_min_score: float = Field(default=0.30, ge=0, le=1)
    rag_max_tokens: int = Field(default=2000, ge=0, le=16000)
    rag_top_k: int = Field(default=4, ge=1, le=20)
    # Lexical half of the hybrid search (ADR-028): false goes back to semantic only, to compare.
    rag_lexical: bool = True
    # Share of pasted content (logs, code) above which a message gets no fragments (ADR-028,
    # docs/specs/rag-hybrid.md); 1.0 turns the floor off.
    rag_pasted_max_ratio: float = Field(default=0.70, ge=0, le=1)
    # Similarity that lets a fragment through the anchor filter without any anchor, and how far
    # below the best one a fragment may be. Calibrated with the battery (docs/evals.md, 4.3).
    rag_strong_score: float = Field(default=0.55, ge=0, le=1)
    rag_score_margin: float = Field(default=0.10, ge=0, le=1)
    # Newest corrections searched by exact text, in memory on each message (ADR-028); the older
    # ones only by meaning. 0 turns that lexical half off.
    rag_corrections_lexical_max: int = Field(default=500, ge=0, le=2000)

    upload_max_mb: int = Field(default=20, gt=0)
    # Total of each user: anyone in the network can sign up, and the disk is common.
    upload_user_quota_mb: int = Field(default=2048, gt=0)
    # Where uploaded files are stored (a Docker volume in production: ./data -> /app/data).
    upload_dir: str = "./data/uploads"

    @property
    def upload_max_bytes(self) -> int:
        """UPLOAD_MAX_MB in bytes."""
        return self.upload_max_mb * 1024 * 1024

    @property
    def allowed_host_list(self) -> list[str]:
        """ALLOWED_HOSTS as a list in lowercase, without blanks."""
        return [host.strip().lower() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def upload_user_quota_bytes(self) -> int:
        """UPLOAD_USER_QUOTA_MB in bytes."""
        return self.upload_user_quota_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        """CORS_ORIGINS as a list, without blanks."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    _providers: list[ProviderConfig] = PrivateAttr(default_factory=list)
    _rag_sources: list[RagSourceConfig] = PrivateAttr(default_factory=list)
    _config_warnings: list[str] = PrivateAttr(default_factory=list)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Add the PROVIDER_<NAME>_* source, which plain fields can't express."""
        # Right after the init kwargs, so a PROVIDER_VARIABLES variable can't replace the set.
        return (
            init_settings,
            _ProviderVariables(settings_cls, env_settings, dotenv_settings),
            env_settings,
            dotenv_settings,
            file_secret_settings,
        )

    @model_validator(mode="after")
    def _build_providers(self) -> "Settings":
        names = _csv(self.providers.lower())
        if names:
            self._providers = [self._provider(name) for name in names]
            seen = [p.name for p in self._providers]
            duplicated = sorted({n for n in seen if seen.count(n) > 1})
            if duplicated:
                raise ValueError(f"Proveedor repetido en PROVIDERS: {', '.join(duplicated)}")
            if self.cloud_api_key.get_secret_value():
                self._config_warnings.append(
                    "CLOUD_* is ignored because PROVIDERS is set (ADR-019)"
                )
        elif self.cloud_api_key.get_secret_value():
            self._providers = [
                ProviderConfig(
                    name=self.cloud_name,
                    base_url=self.cloud_base_url,
                    api_key=self.cloud_api_key,
                    models=_csv(self.cloud_models),
                    vision_models=_csv(self.cloud_vision_models),
                    context_tokens=self.cloud_context_tokens,
                    key_variable="CLOUD_API_KEY",
                )
            ]
            self._config_warnings.append(
                "CLOUD_* variables are deprecated: use PROVIDERS and PROVIDER_<NAME>_* (ADR-019)"
            )
        # The keys now live in ProviderConfig.api_key (SecretStr): drop the plain-text copies.
        object.__setattr__(self, "provider_variables", {})
        return self

    @model_validator(mode="after")
    def _build_rag_sources(self) -> "Settings":
        # A broken RAG source must not stop the app (the chat works without RAG): it is left
        # out and the reason logged at startup, like the other config warnings.
        names = _csv(self.rag_sources.lower())
        if names and not self._is_inside_data(self.rag_sources_dir):
            self._config_warnings.append(
                "RAG disabled: RAG_SOURCES_DIR must be a folder inside the database's folder"
                " (data/), or the source paths would not be confined"
            )
            names = []
        seen: set[str] = set()
        for name in names:
            try:
                if name in seen:
                    raise ValueError("está repetida en RAG_SOURCES")
                seen.add(name)
                self._rag_sources.append(self._rag_source(name))
            except ValueError as exc:
                self._config_warnings.append(f"RAG source {name!r} disabled: {exc}")
        object.__setattr__(self, "rag_source_variables", {})
        return self

    def _is_inside_data(self, folder: str) -> bool:
        database = self.database_url.removeprefix("sqlite:///")
        if not database or database == ":memory:":
            return False
        data_dir = Path(database).parent.resolve()
        resolved = Path(folder).resolve()
        return resolved != data_dir and resolved.is_relative_to(data_dir)

    @property
    def rag_index_dir_is_valid(self) -> bool:
        """Whether RAG_INDEX_DIR is a folder inside the database's folder (data/), so the
        index lands in the backups and never in the code or the system folders."""
        return self._is_inside_data(self.rag_index_dir)

    @property
    def rag_lexical_path(self) -> Path | None:
        """The lexical index (FTS5, ADR-028): ``lexical.sqlite3`` next to RAG_INDEX_DIR, never
        inside Chroma's folder. None unless both are inside the database's folder (data/)."""
        return self._beside_the_index(LEXICAL_INDEX_FILE)

    @property
    def rag_local_lexical_path(self) -> Path | None:
        """The lexical index of the ``local`` sources (ADR-029), next to the public one."""
        return self._beside_the_index(LOCAL_LEXICAL_INDEX_FILE)

    def _beside_the_index(self, file: str) -> Path | None:
        path = Path(self.rag_index_dir).parent / file
        if not self.rag_index_dir_is_valid or not self._is_inside_data(str(path)):
            return None
        return path

    def _rag_source(self, name: str) -> RagSourceConfig:
        if not PROVIDER_NAME.fullmatch(name) or name in RESERVED_RAG_SOURCE_NAMES:
            raise ValueError("nombre no válido (letras minúsculas y números, no 'corrections')")
        prefix = f"{_RAG_SOURCE_PREFIX}{name}_"
        upper = f"RAG_SOURCE_{name.upper()}_"

        def var(field: str) -> str:
            return self.rag_source_variables.get(prefix + field, "").strip()

        path = var("path")
        if not path:
            raise ValueError(f"falta {upper}PATH")
        visibility = _checked_visibility(upper + "VISIBILITY", var("visibility").lower())
        template = var("url")
        if template and visibility == "local":
            # A link would take the path of a local file to another site.
            self._config_warnings.append(f"{upper}URL is ignored: a local source has no links")
            template = ""
        return RagSourceConfig(
            name=name,
            path=path,
            visibility=visibility,
            url_template=_checked_url_template(upper + "URL", template) if template else "",
            format=_checked_format(upper + "FORMAT", var("format").lower()),
            label=_checked_label(upper + "LABEL", var("label")) or name,
        )

    def _provider(self, name: str) -> ProviderConfig:
        if not PROVIDER_NAME.fullmatch(name) or name in RESERVED_PROVIDER_NAMES:
            raise ValueError(
                f"Nombre de proveedor no válido: {name!r} (solo letras minúsculas y números,"
                " y distinto de 'ollama')"
            )
        prefix = f"{_PROVIDER_PREFIX}{name}_"

        def var(field: str) -> str:
            return self.provider_variables.get(prefix + field, "").strip()

        base_url = var("base_url")
        if not base_url:
            raise ValueError(f"Falta PROVIDER_{name.upper()}_BASE_URL")
        local = _bool(var("local"), prefix + "local")
        api_key = var("api_key")
        context = var("context_tokens")
        return ProviderConfig(
            name=name,
            base_url=_checked_url(name, base_url, bool(api_key), local),
            api_key=SecretStr(api_key),
            models=_csv(var("models")),
            vision_models=_csv(var("vision_models")),
            context_tokens=int(context) if context else DEFAULT_PROVIDER_CONTEXT_TOKENS,
            local=local,
            reasoning_effort=var("reasoning_effort").lower(),
            key_variable=f"PROVIDER_{name.upper()}_API_KEY",
        )

    @property
    def provider_list(self) -> list[ProviderConfig]:
        """Configured OpenAI-compatible providers (the legacy CLOUD_* slot included)."""
        return list(self._providers)

    @property
    def rag_source_list(self) -> list[RagSourceConfig]:
        """Valid RAG folder sources from RAG_SOURCES (the broken ones are in config_warnings)."""
        return list(self._rag_sources)

    def with_rag_sources(self, names: Collection[str]) -> "Settings":
        """A copy that only knows the RAG folder sources in ``names``."""
        copy = self.model_copy()
        copy._rag_sources = [s for s in self._rag_sources if s.name in names]
        return copy

    def with_shared_rag_sources(self) -> "Settings":
        """A copy without the personal sources (writeups...): what anybody but the owner of the
        installation searches, since anyone in the network can sign up (ADR-032)."""
        return self.with_rag_sources(
            {s.name for s in self._rag_sources if s.visibility == "public"}
        )

    @property
    def rag_source_names(self) -> frozenset[str]:
        """Every name in RAG_SOURCES, also the ones left out for a mistake."""
        return frozenset(_csv(self.rag_sources.lower()))

    @property
    def rag_sources_by_name(self) -> dict[str, RagSourceConfig]:
        """The valid RAG folder sources by name (their label and links, in "Fuentes")."""
        return {s.name: s for s in self._rag_sources}

    @property
    def config_warnings(self) -> list[str]:
        """Problems worth logging at startup (deprecated variables...)."""
        return list(self._config_warnings)

    def provider_for(self, model: str) -> ProviderConfig | None:
        """The provider a "<name>/<model id>" belongs to; None for Ollama models."""
        prefix, sep, _ = model.partition("/")
        if not sep:
            return None
        return next((p for p in self._providers if p.name == prefix), None)

    def is_local_model(self, model: str) -> bool:
        """Whether a model runs on our own machines, failing closed (docs/specs/rag-sources.md).

        A provider model is local only with its ``_LOCAL=true``. Anything else goes to Ollama
        (the same rule as ``RoutingLLMProvider``), which is local only if ``OLLAMA_BASE_URL``
        points at a private host (loopback, LAN, Tailscale) and the tag isn't one of Ollama's
        cloud models (``…-cloud`` / ``…:cloud``, run on ollama.com through the local server).
        Decides what may leave: the memory, private RAG sources and their replies.

        Args:
            model: The model id, as the chat and the battery use it.

        Returns:
            True only if nothing sent to it leaves the user's own machines.
        """
        provider = self.provider_for(model)
        return provider.local if provider is not None else self.is_local_ollama_model(model)

    def is_local_ollama_model(self, model: str) -> bool:
        """``is_local_model`` for what always goes to Ollama, whatever its name (embeddings).

        Args:
            model: The model id in Ollama.

        Returns:
            True only if ``OLLAMA_BASE_URL`` is private and the tag isn't a cloud one.
        """
        host = urlsplit(self.ollama_base_url).hostname
        if not host or not _is_private_host(host):
            return False
        return not is_ollama_cloud_model(model)

    @property
    def is_production(self) -> bool:
        """Whether APP_ENV is production (no API docs)."""
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    """The settings, read once and cached for the process."""
    return Settings()
