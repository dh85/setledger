# Spotify Playlist

A command-line app that prints a Spotify playlist as a track list of now-playing lines, in TextMeshPro rich text.

## Setup

You need [uv](https://docs.astral.sh/uv/). If you use [mise](https://mise.jdx.dev/), this installs the right versions of uv and Python, along with the GitHub CLI:

```sh
mise install
```

## Usage

```sh
uv run spotify-playlist <playlist>
```

`<playlist>` is a playlist URL, a `spotify:playlist:` URI or a bare ID. Printing the track list is tracked in [#2](https://github.com/dh85/spotify-playlist-python/issues/2).

## Development

```sh
uv run pytest --cov          # tests, 100% line and branch coverage
uv run python scripts/mutants.py   # mutation tests, before opening a PR
```
