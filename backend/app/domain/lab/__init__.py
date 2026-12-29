"""Scope and risk of the commands suggested in a lab (ADR-031, docs/specs/lab-assistant.md).

Pure functions: no network, no DNS, no subprocesses. They read the text of a command, they never
run it. The commands and hosts are the user's data: never log them.
"""
