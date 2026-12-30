"""Check that gitleaks, with the rules in .gitleaks.toml, catches the credentials SetLedger uses.

A broken rule fails silently, as it only stops finding things. So this makes up credentials, has gitleaks look for them
in a temporary folder, and checks that it finds every one and leaves harmless values alone. They're made up afresh on
each run, so that none is ever in the repository.

It needs gitleaks, at the version in mise.toml, and only Python's standard library.
"""

import json
import secrets
import string
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = 200
"""How many of each to make up, since a rule can catch most random values and miss some."""

TOKEN_CHARACTERS = string.ascii_letters + string.digits + "-_"


def token(start: str, length: int) -> str:
    """A made-up token. One that contains "false" or ends in "null" is redrawn, as gitleaks ignores those values."""
    while True:
        value = start + "".join(secrets.choice(TOKEN_CHARACTERS) for _ in range(length - len(start)))
        if "false" not in value.lower() and not value.lower().endswith("null"):
            return value


def access_token() -> str:
    return token("BQ", 254)


def refresh_token() -> str:
    return token("AQ", 131)


# Each makes one line of a file.
CREDENTIALS: dict[str, Callable[[], str]] = {
    "access token in a token file": lambda: json.dumps({"access_token": access_token(), "token_type": "Bearer"}),
    "access token in a header": lambda: f'headers = {{"Authorization": "Bearer {access_token()}"}}',
    "access token on its own": access_token,
    "refresh token in a token file": lambda: json.dumps({"refresh_token": refresh_token(), "scope": ""}),
    "refresh token on its own": refresh_token,
    "client secret in a setting": lambda: f'SPOTIPY_CLIENT_SECRET = "{secrets.token_hex(16)}"',
    "client secret in os.environ": lambda: f'os.environ["SPOTIPY_CLIENT_SECRET"] = "{secrets.token_hex(16)}"',
    "client secret in JSON": lambda: json.dumps({"client_secret": secrets.token_hex(16)}),
    "client secret in C#": lambda: f'var clientSecret = "{secrets.token_hex(16)}";',
    "API key in a setting": lambda: f"export LASTFM_API_KEY={secrets.token_hex(16)}",
    "API key in typed Python": lambda: f'api_key: str = "{secrets.token_hex(16)}"',
    "API key in a URL": lambda: f"https://ws.audioscrobbler.com/2.0/?api_key={secrets.token_hex(16)}&format=json",
}
HARMLESS: dict[str, Callable[[], str]] = {
    "placeholder token": lambda: f'"access_token": "BQ{"x" * 252}"',
    "Spotify ID": lambda: f"spotify:track:BQ{secrets.token_hex(10)}",
    "client ID": lambda: f'SPOTIPY_CLIENT_ID = "{secrets.token_hex(16)}"',
    "placeholder API key": lambda: f'LASTFM_API_KEY = "{"0" * 32}"',
    "checksum": lambda: f"sha256:{secrets.token_hex(32)}",
}


def lines_found(folder: Path) -> dict[str, set[int]]:
    """The numbers of the lines gitleaks reports, by the name of the file they're in."""
    # 0 whether or not it finds something, so any other status is gitleaks failing.
    options = ["--exit-code", "0", "--no-banner", "--log-level", "error", "--redact"]
    report = ["--report-format", "json", "--report-path", "-"]
    command = ["gitleaks", "dir", str(folder), "--config", str(ROOT / ".gitleaks.toml"), *options, *report]
    ran = subprocess.run(command, stdout=subprocess.PIPE, encoding="utf-8", check=True)
    found: dict[str, set[int]] = {}
    for finding in json.loads(ran.stdout):
        found.setdefault(Path(finding["File"]).stem, set()).add(finding["StartLine"])
    return found


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="setledger-secret-rules-") as temporary:
        folder = Path(temporary)
        for name, make in (CREDENTIALS | HARMLESS).items():
            lines = [make() for _ in range(SAMPLES)]
            (folder / f"{name}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        found = lines_found(folder)

    counts = {name: len(found.get(name, ())) for name in CREDENTIALS | HARMLESS}
    problems = [f"caught {counts[name]} of {SAMPLES}: {name}" for name in CREDENTIALS if counts[name] < SAMPLES]
    problems += [f"flagged {counts[name]} of {SAMPLES} harmless: {name}" for name in HARMLESS if counts[name]]
    if problems:
        sys.exit("\n".join(["The rules in .gitleaks.toml are wrong:", *problems]))
    print("The rules catch every made-up credential, and nothing harmless.")


if __name__ == "__main__":
    main()
