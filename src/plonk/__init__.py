import argparse
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(prog="plonk", description="Terminal Usenet newsreader that learns what you read")
    parser.add_argument("--config", type=Path, help="config file (default: ~/.config/plonk/config.toml)")
    args = parser.parse_args()

    from .app import PlonkApp
    from .config import ConfigError, config_dir, data_dir, load_settings
    from .killfile import KillfileError
    from .store import Store

    try:
        settings = load_settings(args.config or config_dir() / "config.toml")
        data_dir().mkdir(parents=True, exist_ok=True)
        db = Store(data_dir() / "plonk.db")
        app = PlonkApp(settings, db, config_dir() / "killfile")
    except (ConfigError, KillfileError) as error:
        sys.exit(str(error))
    try:
        app.run()
    finally:
        db.close()
