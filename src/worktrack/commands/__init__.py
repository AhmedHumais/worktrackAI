"""Command modules, one per feature area. Each module defines `register(add)`, where
`add(name, fn, help)` returns an argparse subparser, and may define
`now_sections(st, rows, t) -> [(title, json_key, items, text_lines)]` to add sections to `wk now`.
cli.py keeps the phase-1 commands; new commands live here so parallel work touches disjoint files."""
import importlib

NAMES = ["pool", "research", "scoring", "portfolio", "views", "importer", "archive", "links", "registry", "context",
         "mcp", "hooks", "sync", "proofs", "branches", "brief", "digest", "mirror"]


def modules():
    return [importlib.import_module(f"{__name__}.{n}") for n in NAMES]
