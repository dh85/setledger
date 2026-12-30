"""Check that SetLedger works as an installed package, not only from its source.

It builds the wheel, installs it into a new virtual environment with the locked dependencies, and runs the installed
commands. Asking the installed MCP server a question makes a new archive, which must be at the source's newest migration:
a wheel missing one can't tell, and would work until something needed it.

Everything is in a temporary folder. The real archive, settings and token cache are never opened. uv downloads any
dependency it hasn't cached, which is why this isn't a test in tests/.
"""

import asyncio
import contextlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Generator
from pathlib import Path

from alembic.script import ScriptDirectory
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 60
"""The most seconds an installed command may take, or the MCP server to start and answer."""


class SmokeError(Exception):
    """The installed package did something wrong."""


@contextlib.contextmanager
def step(name: str) -> Generator[None]:
    """One step of the check. If it fails, the script ends by saying which one it was."""
    print(f"{name}...", flush=True)
    try:
        yield
    except SmokeError as error:
        sys.exit(f"Smoke test failed: {name}: {error}")
    except Exception as error:
        traceback.print_exc()
        raise SystemExit(f"Smoke test failed: {name}") from error


def uv(*arguments: str | Path) -> None:
    subprocess.run(["uv", *arguments], cwd=ROOT, check=True)


def build_wheel(folder: Path) -> Path:
    uv("build", "--quiet", "--out-dir", folder)
    [wheel] = folder.glob("*.whl")
    return wheel


def install(wheel: Path, folder: Path) -> Path:
    """Install the wheel into a new virtual environment in the folder, and return where that is."""
    requirements = folder / "requirements.txt"
    environment = folder / "environment"
    uv("export", "--quiet", "--locked", "--no-dev", "--no-emit-project", "--output-file", requirements)
    # This Python itself, as asking uv for a version can find another one, such as an old beta.
    uv("venv", "--quiet", "--python", sys.executable, environment)
    uv("pip", "install", "--quiet", "--python", environment, "--requirements", requirements)
    uv("pip", "install", "--quiet", "--python", environment, "--no-deps", wheel)
    return environment


def program(environment: Path, name: str) -> Path:
    """A program installed in the virtual environment."""
    return environment / "Scripts" / f"{name}.exe" if sys.platform == "win32" else environment / "bin" / name


def isolated_variables(home: Path) -> dict[str, str]:
    """This process's environment variables, with every folder SetLedger uses moved into the given one, and no colour."""
    # PYTHONPATH could have the installed commands import something that isn't installed.
    variables = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    # On Windows, platformdirs asks the shell for these folders and ignores LOCALAPPDATA; only its override counts.
    for name in (
        "HOME",
        "USERPROFILE",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "LOCALAPPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
    ):
        variables[name] = str(home)
    # Python colours --help even into a pipe when FORCE_COLOR is set. This takes priority over it.
    variables["PYTHON_COLORS"] = "0"
    return variables


def output_of(*command: str | Path, home: Path) -> str:
    """What a command of the installed package prints. What it says on standard error is shown."""
    ran = subprocess.run(
        command,
        cwd=home,
        env=isolated_variables(home),
        stdout=subprocess.PIPE,
        encoding="utf-8",
        timeout=TIMEOUT,
        check=True,
    )
    return ran.stdout


def archive_path(python: Path, home: Path) -> Path:
    """Where the installed package keeps its archive, once every folder it uses is known to be inside the given one."""
    script = (
        "import platformdirs as p; "
        "print(p.user_data_path('setledger'), p.user_config_path('setledger'), p.user_cache_path('setledger'), sep='\\n')"
    )
    folders = [Path(line) for line in output_of(python, "-c", script, home=home).splitlines()]
    for folder in folders:
        if not folder.is_relative_to(home):
            raise SmokeError(f"SetLedger would use {folder}, outside the temporary folder")
    return folders[0] / "archive.db"


def check_help(command: Path, usage: str, home: Path) -> None:
    printed = output_of(command, "--help", home=home)
    if not printed.startswith(f"usage: {usage} "):
        raise SmokeError(f"expected the usage of {usage}, not {printed!r}")


async def ask_for_sets(command: Path, home: Path) -> None:
    """Start the installed MCP server, as Claude does, and ask it for the sets in an archive that doesn't exist yet."""
    server = StdioServerParameters(command=str(command), args=["mcp"], env=isolated_variables(home), cwd=home)
    async with asyncio.timeout(TIMEOUT), Client(server) as client:
        tools = [tool.name for tool in (await client.list_tools()).tools]
        result = await client.call_tool("list_sets", {})
    # Checked only now, as the client would wrap an error raised inside it in an exception group.
    if "list_sets" not in tools:
        raise SmokeError(f"the server has no list_sets, only {tools}")
    if result.is_error or result.structured_content != {"sets": [], "total": 0}:
        raise SmokeError(f"expected list_sets to find no sets, not {result}")


def check_revision(archive: Path) -> None:
    """Check that the archive was made, at the newest migration in the source."""
    if not archive.is_file():
        raise SmokeError(f"the server made no archive at {archive}")
    with contextlib.closing(sqlite3.connect(archive)) as connection:
        found = connection.execute("SELECT version_num FROM alembic_version").fetchall()
    newest = ScriptDirectory(ROOT / "src" / "setledger" / "migrations").get_current_head()
    if found != [(newest,)]:
        raise SmokeError(f"the archive is at {found}, but the source's newest migration is {newest}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="setledger-smoke-") as temporary:
        # Resolved, as macOS's temporary folder is a link.
        folder = Path(temporary).resolve()
        home = folder / "home"
        home.mkdir()
        with step("Building the wheel"):
            wheel = build_wheel(folder / "dist")
        with step("Installing it into a new virtual environment"):
            environment = install(wheel, folder)
        with step("Checking that it keeps to the temporary folder"):
            archive = archive_path(program(environment, "python"), home)
        with step("Running setledger --help"):
            check_help(program(environment, "setledger"), "setledger", home)
        with step("Running spotify-playlist --help"):
            check_help(program(environment, "spotify-playlist"), "setledger now-playing", home)
        with step("Asking the MCP server for sets"):
            asyncio.run(ask_for_sets(program(environment, "setledger"), home))
        with step("Checking the new archive's migrations"):
            check_revision(archive)
    print("The installed package works.")


if __name__ == "__main__":
    main()
