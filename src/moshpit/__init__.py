import sys


def main() -> None:
    from moshpit.cli import main as cli_main

    sys.exit(cli_main())
