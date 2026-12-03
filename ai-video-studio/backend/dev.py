"""Compatibility entry point for the shared launcher in development mode."""

from .launcher import main


if __name__ == "__main__":
    raise SystemExit(main(["--dev"]))
