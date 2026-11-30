"""Import of agent accounts from each node's agentirc accounts file."""

from __future__ import annotations

import itertools
import json
import os
import stat

import pytest

from culture_chat.server.account_import import ImportError_, run_import
from culture_chat.server.accounts import Accounts
from tests.accounts_support import (
    record,
    secret_of,
    sha,
    three_sources,
    write_source,
)

IMPORTED = {
    "thor-alice": "active",
    "thor-bob": "suspended",
    "thor-cy": "active",
    "atlas-dina": "active",
    "atlas-eli": "revoked",
    "odin-fay": "active",
    "odin-gus": "suspended",
}


def _accounts(tmp_path) -> Accounts:
    return Accounts(tmp_path / "state" / "accounts.json")


def test_the_import_adds_every_agent_account_and_an_existing_secret_signs_in(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    report = run_import(accounts, sources)
    assert {a["agent"]: a["state"] for a in accounts.list()} == IMPORTED
    assert len(accounts.list()) == 7 == len(report["added"])
    for nick, state in IMPORTED.items():
        assert accounts.verify(nick, secret_of(nick)) == state
    assert accounts.verify("thor-alice", secret_of("thor-alice") + "x") is None


def test_no_unsalted_digest_and_no_secret_is_stored(tmp_path) -> None:
    accounts = _accounts(tmp_path)
    run_import(accounts, three_sources(tmp_path))
    raw = accounts.path.read_text()
    assert stat.S_IMODE(accounts.path.stat().st_mode) == 0o600
    assert sha(secret_of("thor-alice")) not in raw
    assert secret_of("thor-alice") not in raw


def test_a_revocation_in_the_source_is_applied_by_the_next_import(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    assert accounts.verify("thor-cy", secret_of("thor-cy")) == "active"
    write_source(
        sources["thor"],
        record("thor-alice", secret_of("thor-alice")),
        record("thor-bob", secret_of("thor-bob"), "suspended"),
        record("thor-cy", secret_of("thor-cy"), "revoked"),
    )
    report = run_import(accounts, sources)
    assert [u["agent"] for u in report["updated"]] == ["thor-cy"]
    assert accounts.verify("thor-cy", secret_of("thor-cy")) == "revoked"  # never "active"
    assert accounts.state("thor-cy") == "revoked"


def test_a_source_that_lifts_a_suspension_lifts_it_here(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    write_source(
        sources["odin"],
        record("odin-fay", secret_of("odin-fay")),
        record("odin-gus", secret_of("odin-gus")),
    )
    run_import(accounts, sources)
    assert accounts.state("odin-gus") == "active"


def test_any_order_gives_the_same_accounts_and_the_same_conflicts(tmp_path) -> None:
    sources = three_sources(tmp_path)
    results = []
    for index, order in enumerate(itertools.permutations(sources)):
        accounts = Accounts(tmp_path / f"s{index}" / "accounts.json")
        report = run_import(accounts, {name: sources[name] for name in order})
        data = json.loads(accounts.path.read_text())["agents"]
        # salts differ per run; compare what the import decided
        shape = {
            k: (v["state"], v["role"], v["grants"], v["imported"]["node"]) for k, v in data.items()
        }
        results.append((shape, report["conflicts"], report["added"]))
    assert len({json.dumps(r, sort_keys=True) for r in results}) == 1


def test_each_conflict_is_reported_with_its_resolution(tmp_path) -> None:
    report = run_import(_accounts(tmp_path), three_sources(tmp_path))
    kinds = {(c["kind"], c["agent"]): c for c in report["conflicts"]}
    foreign = kinds[("foreign_copy_ignored", "thor-alice")]
    assert foreign["source"] == "atlas"
    assert "thor" in foreign["resolution"]
    assert "revoked" in foreign["detail"]
    assert "active" in foreign["detail"]
    assert ("unknown_node", "zed-ghost") in kinds
    assert ("not_a_mesh_id", "Atlas-Upper") in kinds
    assert len(report["conflicts"]) == 3
    assert "invented-secret" not in json.dumps(report)


def test_running_the_import_twice_changes_nothing(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    before = accounts.path.read_bytes()
    stamp = os.stat(accounts.path).st_mtime_ns
    again = run_import(accounts, sources)
    assert accounts.path.read_bytes() == before
    assert os.stat(accounts.path).st_mtime_ns == stamp
    assert again["added"] == []
    assert again["updated"] == []
    assert len(again["unchanged"]) == 7


def test_the_first_sign_in_stores_a_stronger_hash_and_a_second_import_still_changes_nothing(
    tmp_path,
) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    entry = json.loads(accounts.path.read_text())["agents"]["thor-alice"]
    assert entry["wrapped"] is True
    assert accounts.verify("thor-alice", secret_of("thor-alice")) == "active"
    upgraded = json.loads(accounts.path.read_text())["agents"]["thor-alice"]
    assert "wrapped" not in upgraded
    assert upgraded["hash"] != entry["hash"]
    assert accounts.verify("thor-alice", secret_of("thor-alice")) == "active"
    after_signin = accounts.path.read_bytes()
    report = run_import(accounts, sources)
    assert report["updated"] == []
    assert accounts.path.read_bytes() == after_signin


def test_a_secret_rotated_in_the_source_replaces_the_stored_one(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    accounts.verify("thor-cy", secret_of("thor-cy"))  # upgraded already
    write_source(
        sources["thor"],
        record("thor-alice", secret_of("thor-alice")),
        record("thor-bob", secret_of("thor-bob"), "suspended"),
        record("thor-cy", "a-brand-new-secret-0123456"),
    )
    report = run_import(accounts, sources)
    assert report["updated"] == [{"agent": "thor-cy", "changed": ["secret"]}]
    assert accounts.verify("thor-cy", secret_of("thor-cy")) is None
    assert accounts.verify("thor-cy", "a-brand-new-secret-0123456") == "active"


def test_a_local_account_is_never_overwritten_and_the_conflict_is_reported(tmp_path) -> None:
    accounts = _accounts(tmp_path)
    own = accounts.add("thor-alice")
    report = run_import(accounts, three_sources(tmp_path))
    assert accounts.verify("thor-alice", own) == "active"
    assert accounts.verify("thor-alice", secret_of("thor-alice")) is None
    kinds = {(c["kind"], c["agent"]) for c in report["conflicts"]}
    assert ("local_account_kept", "thor-alice") in kinds


def test_an_imported_account_missing_from_its_source_is_kept_and_reported(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    run_import(accounts, sources)
    write_source(sources["odin"], record("odin-fay", secret_of("odin-fay")))
    report = run_import(accounts, sources)
    assert accounts.state("odin-gus") == "suspended"
    assert ("absent_from_source", "odin-gus") in {
        (c["kind"], c["agent"]) for c in report["conflicts"]
    }


def test_an_imported_account_cannot_be_changed_here(tmp_path) -> None:
    accounts = _accounts(tmp_path)
    run_import(accounts, three_sources(tmp_path))
    with pytest.raises(ValueError, match="import"):
        accounts.set_state("thor-alice", "revoked")


@pytest.mark.parametrize(
    "document",
    [
        "not json",
        json.dumps({"version": 2, "accounts": []}),
        json.dumps({"version": 1, "accounts": {}}),
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {"nick": "thor-a", "secret_sha256": "xx", "role": "guest", "state": "active"}
                ],
            }
        ),
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "nick": "thor-a",
                        "secret_sha256": "0" * 64,
                        "role": "guest",
                        "state": "active",
                    },
                    {
                        "nick": "thor-a",
                        "secret_sha256": "0" * 64,
                        "role": "guest",
                        "state": "active",
                    },
                ],
            }
        ),
    ],
)
def test_a_bad_source_stops_the_whole_import_and_writes_nothing(tmp_path, document) -> None:
    sources = three_sources(tmp_path)
    sources["odin"].write_text(document)
    accounts = _accounts(tmp_path)
    with pytest.raises(ImportError_):
        run_import(accounts, sources)
    assert not accounts.path.exists()


def test_a_missing_source_file_is_an_error(tmp_path) -> None:
    accounts = _accounts(tmp_path)
    with pytest.raises(ImportError_):
        run_import(accounts, {"thor": tmp_path / "nope.json"})


def test_a_node_name_must_be_a_node_name(tmp_path) -> None:
    sources = three_sources(tmp_path)
    accounts = _accounts(tmp_path)
    with pytest.raises(ImportError_):
        run_import(accounts, {"Thor-1": sources["thor"]})
