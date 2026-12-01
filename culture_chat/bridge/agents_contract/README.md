# Vendored culture-agents control API schemas (4.0)

These files are copies, byte for byte, of the JSON Schemas that the run bridge
(`culture_chat/bridge/`) validates against. culture-chat does not depend on
culture-agents as a package, so the bridge carries the schemas it uses.

- Source: [agentculture/culture-agents](https://github.com/agentculture/culture-agents),
  directory `contract/`, commit `4ba1948` (control API version 4.0, not
  released when copied; a replayed submit carries no `run_token`).
- Files: `common.json`, `control-action.json`, `event.json`, `run.json`,
  `error.json`, `version.json`, and `capabilities.json` (which
  `control-action.json` and `error.json` reference). No other file is copied.
- They stay the 4.0 schemas on purpose, pinned to the commit above. The bridge
  serves a core of major version 4 with minor 4.0 or newer and validates every
  answer strictly against these files; a newer minor needs no new copy, because
  the bridge sends 4.0 on every request and the contract makes a new response
  field a major change.
- Never edit them here. To move to a newer contract, copy the files again from
  the new commit, update the commit above and `SOURCE_COMMIT` in
  `culture_chat/bridge/contract.py`, and run the tests.
- `tests/test_bridge_contract.py` fails when a file here differs from the
  culture-agents checkout named by `CULTURE_CHAT_AGENTS_CONTRACT`, and says it
  was skipped when that variable is not set. Against a checkout of a newer minor
  of major 4 a file may differ in its `description` text only (for example
  `version.json` names the version its core reports); any other difference fails.
- They are validated with culture-chat's own standard-library validator
  (`culture_chat/protocol/schema_subset.py`), never with `jsonschema`.
