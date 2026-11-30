"""Command-line entry point for jlcpcb-corrections."""

import click

from jlcpcb_corrections import __version__


@click.command()
@click.version_option(__version__, prog_name="jlcpcb-corrections")
def main() -> None:
    """Set KiKit's JLCPCB_CORRECTION fields from jlcfootprint's placement verdicts."""
