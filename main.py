"""Compatibility shim for the NEEMAN Rich interactive home.

The implementation lives in :mod:`neeman.applications.rich_cli`; the unified
application CLI lives in :mod:`neeman.applications.cli`. ``python main.py`` and
the installed ``neeman`` command keep working through ``cli()`` while older
imports of Rich UI helpers from this module remain available.
"""

from __future__ import annotations

from neeman.applications import rich_cli as _rich_cli


async def main():
    """Backward-compatible async entry that runs the Rich interactive home."""
    return await _rich_cli.main_async()


def cli() -> int:
    """Forward to the unified application CLI; no arguments open Rich home."""
    from neeman.applications.cli import main as application_main

    return application_main()


def __getattr__(name: str):
    return getattr(_rich_cli, name)


if __name__ == "__main__":
    raise SystemExit(cli())
