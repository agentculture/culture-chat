"""Socket and state locations, and the node name from server.yaml."""

from __future__ import annotations

from pathlib import Path

from culture_chat.paths import read_node_name, socket_path, state_dir


def test_socket_prefers_override_then_runtime_dir_then_state_home() -> None:
    assert socket_path({"CULTURE_CHAT_SOCKET": "/x/s.sock"}) == Path("/x/s.sock")
    runtime = {"XDG_RUNTIME_DIR": "/run/user/1000", "HOME": "/home/u"}
    assert socket_path(runtime) == Path("/run/user/1000/culture-chat/node.sock")
    state = {"XDG_STATE_HOME": "/home/u/st", "HOME": "/home/u"}
    assert socket_path(state) == Path("/home/u/st/culture-chat/node.sock")
    plain = {"HOME": "/home/u"}
    assert socket_path(plain) == Path("/home/u/.local/state/culture-chat/node.sock")


def test_default_locations_are_never_under_tmp() -> None:
    for env in ({"HOME": "/home/u"}, {"HOME": "/home/u", "XDG_STATE_HOME": "relative"}):
        assert not str(socket_path(env)).startswith("/tmp")
        assert not str(state_dir(env)).startswith("/tmp")
    assert state_dir({"HOME": "/home/u"}) == Path("/home/u/.local/state/culture-chat")


def test_node_name_comes_from_server_yaml(tmp_path: Path) -> None:
    yaml = tmp_path / "server.yaml"
    yaml.write_text("server:\n  name: thor\n  host: 127.0.0.1\nlinks: []\n")
    assert read_node_name({"CULTURE_SERVER_YAML": str(yaml)}) == "thor"
    yaml.write_text("server:\n  name: Not-Valid\n")
    assert read_node_name({"CULTURE_SERVER_YAML": str(yaml)}) is None
    assert read_node_name({"CULTURE_SERVER_YAML": str(tmp_path / "missing")}) is None
    home = tmp_path / "home"
    (home / ".culture").mkdir(parents=True)
    (home / ".culture" / "server.yaml").write_text("server:\n  name: 'juno'\n")
    assert read_node_name({"HOME": str(home)}) == "juno"
