"""Settings from config.toml, and where plonk keeps its files."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

EXAMPLE = """\
[server]
host = "news.gmane.io"      # mailing lists as newsgroups, no account needed
port = 119                  # default: 563 with TLS, 119 without. TLS on 119 uses STARTTLS
# tls = true
# username = "you"
# password = "secret"       # or set PLONK_PASSWORD

[summary]
# model = "claude-opus-5-5"
"""


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ServerSettings:
    host: str
    port: int = 563
    tls: bool = True
    username: str | None = None
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Settings:
    server: ServerSettings
    summary_model: str = "claude-opus-5-5"
    fetch_limit: int = 500


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "plonk"


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "plonk"


def _typed(table: dict, key: str, kind: type, default):
    value = table.get(key, default)
    if value is not default and type(value) is not kind:
        raise ConfigError(f"{key} must be a {kind.__name__}, not {value!r}")
    return value


def load_settings(path: Path) -> Settings:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"No config yet. Create {path} with your news server, for example:\n\n{EXAMPLE}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: {error}") from None

    server = data.get("server", {})
    host = _typed(server, "host", str, None)
    if not host:
        raise ConfigError(f"{path}: [server] needs a host")
    tls = _typed(server, "tls", bool, True)
    username = _typed(server, "username", str, None)
    password = os.environ.get("PLONK_PASSWORD") or _typed(server, "password", str, None)
    if username and not password:
        raise ConfigError(f"{path}: username is set, so password (or PLONK_PASSWORD) is needed too")
    return Settings(
        server=ServerSettings(
            host=host,
            port=_typed(server, "port", int, 563 if tls else 119),
            tls=tls,
            username=username,
            password=password,
        ),
        summary_model=_typed(data.get("summary", {}), "model", str, Settings.summary_model),
        fetch_limit=_typed(data, "fetch_limit", int, Settings.fetch_limit),
    )
