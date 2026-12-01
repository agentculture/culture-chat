"""Run a node as service units: the units, the release layout and the plan runner.

Standard library only. Nothing here talks to the chat protocol; it writes unit files,
builds a release directory and calls ``systemctl --user`` when told to (see ``docs/service.md``).
"""
