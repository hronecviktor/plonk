import pytest

from plonk.config import EXAMPLE, ConfigError, load_settings


def load(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return load_settings(path)


def test_example_works(tmp_path):
    settings = load(tmp_path, EXAMPLE)
    assert (settings.server.host, settings.server.port, settings.server.tls) == ("news.gmane.io", 119, True)


def test_port_follows_tls(tmp_path):
    assert load(tmp_path, '[server]\nhost = "x"\ntls = false').server.port == 119


def test_password_from_environment_stays_out_of_repr(tmp_path, monkeypatch):
    monkeypatch.setenv("PLONK_PASSWORD", "hunter2")
    server = load(tmp_path, '[server]\nhost = "x"\nusername = "me"').server
    assert server.password == "hunter2"
    assert "hunter2" not in repr(server)


@pytest.mark.parametrize(
    "text", ["", "[server", '[server]\nhost = "x"\nport = "563"', '[server]\nhost = "x"\nusername = "me"']
)
def test_bad_config(tmp_path, monkeypatch, text):
    monkeypatch.delenv("PLONK_PASSWORD", raising=False)
    with pytest.raises(ConfigError):
        load(tmp_path, text)


def test_missing_config_shows_an_example(tmp_path):
    with pytest.raises(ConfigError, match="news.gmane.io"):
        load_settings(tmp_path / "none.toml")
