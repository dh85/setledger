"""The DJ's login to Apple Music: the user token, saved from the last login or made by a new one in the browser.

Only Apple's MusicKit JS can log in, so SetLedger serves a page on this computer that runs it, and the page hands back the
user token. The page's address holds a secret made for that login, so only a page that SetLedger opened can hand one in.
"""

import re
import secrets
import stat
import threading
import webbrowser
from collections.abc import Generator
from contextlib import contextmanager, suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingTCPServer

import platformdirs

from setledger.apple_music.signed import SignedApi
from setledger.music_library import SourceError

# The address the page is served at, which nothing outside this computer can reach.
_LOCAL = "127.0.0.1"

# What a user token can hold. It goes into a header, where a space or a line break could change the request.
_USER_TOKEN = re.compile(rb"[!-~]{1,4096}")

# The length of a request's body, when it's a number worth reading.
_LENGTH = re.compile(r"[0-9]{1,4}")

# The secret leaves the address bar before MusicKit loads, as MusicKit tells Apple the page's address. MusicKit keeps the
# user token in the browser, and would hand back an old one without logging in, so what it keeps is removed before and
# after. Cookies are shared with every other page on 127.0.0.1, so only MusicKit's are. Logging in opens a window, which
# browsers allow only on a click.
_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>SetLedger: log in to Apple Music</title>
<style>body { font: 1.1rem system-ui, sans-serif; max-width: 32rem; margin: 4rem auto; padding: 0 1rem }</style>
<h1>SetLedger</h1>
<p id="status" role="status">Loading Apple Music…</p>
<button id="login" hidden>Log in to Apple Music</button>
<script>
  const address = location.pathname;
  history.replaceState(null, "", "/");
  const status = document.getElementById("status");
  const button = document.getElementById("login");

  function forget() {
    localStorage.clear();
    sessionStorage.clear();
    for (const cookie of document.cookie.split("; ")) {
      const name = cookie.split("=")[0];
      if (name.endsWith("media-user-token")) {
        document.cookie = name + "=; path=/; max-age=0";
        document.cookie = name + "=; path=/; max-age=0; domain=" + location.hostname;
      }
    }
  }

  function failed() {
    status.textContent = "Apple Music didn't load. Stop SetLedger with Ctrl-C and try again.";
  }

  forget();
  document.addEventListener("musickitloaded", async () => {
    try {
      await MusicKit.configure({
        developerToken: "DEVELOPER_TOKEN",
        app: { name: "SetLedger", build: "1" },
      });
    } catch {
      failed();
      return;
    }
    status.textContent = "SetLedger reads your playlists. It changes nothing in Apple Music.";
    button.hidden = false;
  });

  button.addEventListener("click", async () => {
    button.disabled = true;
    let token;
    try {
      token = await MusicKit.getInstance().authorize();
    } catch {
      // The DJ closed Apple's window or said no. They can try again.
    }
    if (!token) {
      status.textContent = "You aren't logged in yet.";
      button.disabled = false;
      return;
    }
    forget();
    button.hidden = true;
    try {
      const reply = await fetch(address, { method: "POST", body: token });
      status.textContent = reply.ok
        ? "You're logged in. You can close this page and go back to SetLedger."
        : "SetLedger didn't accept the login. Stop it with Ctrl-C and try again.";
    } catch {
      status.textContent = "SetLedger has stopped waiting. Run the command again to log in.";
    }
  });
</script>
<script src="https://js-cdn.music.apple.com/musickit/v3/musickit.js" async onerror="failed()"></script>
</html>
"""

# What a reload gets, as the page takes the secret out of its address.
_NOT_THE_PAGE = b"""<!doctype html>
<title>SetLedger</title>
<p>This isn't a login page any more. Stop SetLedger with Ctrl-C and run the command again to log in.</p>
"""


def saved_login() -> str | None:
    """The user token from the last login, or None when there's none that could be one."""
    with _keeping_it_private():
        file = _private_file()
        return _user_token(file.read_bytes()) if file.exists() else None


def forget_login(user_token: str) -> None:
    """Delete the saved login, unless another run has replaced it since with one that has its own user token."""
    with _keeping_it_private():
        if saved_login() == user_token:
            _private_file().unlink()


def new_login(api: SignedApi, patience: float) -> str:
    """The user token from a new login in the browser, which is then saved in place of any other."""
    with _keeping_it_private():
        file = _private_file()
    # MusicKit would report a refused key as a "Storefront Country Code error".
    api.check_key()
    # A new one, as the run's own can be about to expire.
    token = _logged_in(api.new_token(), patience)
    with _keeping_it_private():
        _save(file, token)
    return token


def _user_token(raw: bytes) -> str | None:
    """The user token those bytes are, or None when they can't be one."""
    return raw.decode("ascii") if _USER_TOKEN.fullmatch(raw) else None


@contextmanager
def _keeping_it_private() -> Generator[None]:
    """Report a login that can't be read, saved or kept private as a source error."""
    try:
        yield
    except OSError as error:
        # For example when root owns the cache, after a run with sudo. platformdirs' own refusals name the folder in their
        # message rather than as the error's filename.
        reason = f"{error.filename}: {error.strerror}" if error.filename else str(error)
        raise SourceError(f"could not keep the Apple Music login private: {reason}") from error


def _private_file() -> Path:
    """Where the user token is saved, in a folder that's the DJ's alone, as is any token already there.

    On Windows the chmods only clear the read-only flag: the folder is already the user's own there.
    """
    # platformdirs refuses a folder that any user can write to.
    folder = platformdirs.user_cache_path("setledger", ensure_exists=True)
    folder.chmod(0o700)
    file = folder / "apple-music-token"
    # Someone who could write to the folder before it was made private could have left a link there. A hard link is the
    # token itself as well, so it's made private before it's refused: a symbolic one isn't.
    with suppress(FileNotFoundError):
        entry = file.lstat()
        symbolic = stat.S_ISLNK(entry.st_mode)
        if not symbolic:
            file.chmod(0o600)
        if symbolic or entry.st_nlink > 1:
            raise SourceError(f"could not keep the Apple Music login private: {file} is a link to another file")
    return file


def _save(file: Path, token: str) -> None:
    """Save the token, in a file that's private from the start and takes the old one's place only once it's whole."""
    new = file.with_suffix(".new")
    new.unlink(missing_ok=True)
    new.touch(0o600)
    new.write_bytes(token.encode())
    new.replace(file)


def _logged_in(developer_token: str, patience: float) -> str:
    """The user token from a new login in the browser. The page is served only until this returns or raises."""
    try:
        server = _LoginServer(_PAGE.replace("DEVELOPER_TOKEN", developer_token).encode())
    except OSError as error:
        raise SourceError(f"could not serve the Apple Music login page on {_LOCAL}: {error.strerror}") from error
    with server, server.serving():
        # Some browser commands return only when the browser is closed, so the wait doesn't depend on this one.
        threading.Thread(target=server.open_page, daemon=True).start()
        finished = server.finished.wait(patience)
    if server.user_token is not None:
        return server.user_token
    if finished:
        raise SourceError(
            "couldn't open a browser to log in to Apple Music: "
            "set BROWSER to the command that opens yours, and try again"
        )
    raise SourceError("the Apple Music login wasn't finished in time: run the command again to log in")


class _LoginServer(ThreadingTCPServer):
    """Serves the page for one login. Each connection has its own thread, as browsers open spare ones and send nothing."""

    daemon_threads = True

    # How long each wait for a connection lasts, in seconds, and so how long it can take to stop serving.
    timeout = 0.05

    def __init__(self, page: bytes) -> None:
        super().__init__((_LOCAL, 0), _LoginRequest)
        self.page = page
        self.host = f"{_LOCAL}:{self.server_address[1]}"
        self.origin = f"http://{self.host}"
        self.path = f"/{secrets.token_urlsafe()}"
        self.user_token: str | None = None
        self.finished = threading.Event()
        """Set once there's a user token, or once there can't be one because no browser opened."""

    @contextmanager
    def serving(self) -> Generator[None]:
        """Answer requests in another thread, for as long as the block runs."""
        stopped = threading.Event()

        def serve() -> None:
            while not stopped.is_set():
                self.handle_request()

        thread = threading.Thread(target=serve)
        try:
            # Started in here so that Ctrl-C always stops it: SetLedger couldn't end while it ran.
            thread.start()
            yield
        finally:
            stopped.set()
            # It can't be waited for when Ctrl-C came before it started.
            with suppress(RuntimeError):
                thread.join()

    def open_page(self) -> None:
        # A BROWSER setting it can't make sense of raises one of many errors. Any means that no browser opened.
        with suppress(Exception):
            if webbrowser.open(f"{self.origin}{self.path}"):
                return
        self.finished.set()

    def handle_error(self, request: object, client_address: object) -> None:
        """Say nothing when a connection fails: the default prints a traceback, and the DJ can just try again."""


class _LoginRequest(BaseHTTPRequestHandler):
    # Only a _LoginServer makes one of these.
    server: _LoginServer  # ty: ignore[incompatible-mutable-override]

    timeout = 10

    def do_GET(self) -> None:
        if self._is_for_this_login():
            self._reply(HTTPStatus.OK, self.server.page)
        else:
            self._reply(HTTPStatus.FORBIDDEN, _NOT_THE_PAGE)

    def do_POST(self) -> None:
        # Browsers always say which page is posting, and a page can't change that.
        if not self._is_for_this_login() or self.headers["Origin"] != self.server.origin:
            self._reply(HTTPStatus.FORBIDDEN)
            return
        length = _LENGTH.fullmatch(str(self.headers["Content-Length"]))
        token = _user_token(self.rfile.read(int(length[0]))) if length else None
        if token is None:
            self._reply(HTTPStatus.BAD_REQUEST)
            return
        # Kept before the reply, as the browser can close once it has that. SetLedger can stop once the login is finished.
        self.server.user_token = token
        try:
            self._reply(HTTPStatus.NO_CONTENT)
        finally:
            self.server.finished.set()

    def _is_for_this_login(self) -> bool:
        """Whether it has the login's secret, and names the address being served rather than another that leads here."""
        secret = secrets.compare_digest(self.path.encode(), self.server.path.encode())
        return secret and self.headers["Host"] == self.server.host

    def _reply(self, status: HTTPStatus, page: bytes = b"") -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *_: object, **__: object) -> None:
        """Log nothing: the default prints each request's path, which holds the secret."""
