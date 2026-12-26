"""Print a Spotify playlist as a track list of now-playing lines."""

import argparse
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="spotify-playlist")
    parser.add_argument("playlist")
    parser.parse_args(argv)
