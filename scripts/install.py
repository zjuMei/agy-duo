"""Install and check the local AGY Duo plugin and the companion Codex skill."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import selectors
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
DATA = Path.home() / ".local/share/agy-duo"
RECEIPT = DATA / "installation.json"
VERSION = json.loads((SOURCE / "plugin.json").read_text())["version"]
# Exact hash of the ten original 1.5.0 files before ownership receipts existed.
LEGACY = "fcbb6e46a945dad12ac3285c7208d6343231657655679f25931817f17250ac3e"
ORIGINAL = (
    "README.md", "plugin.json", "mcp_config.json", "scripts/codex_bridge.py",
    "scripts/mcp_server.py", "skills/duo/SKILL.md", "skills/duo/references/fallback.md",
    "skills/duo-check/SKILL.md", "codex-skills/duo/SKILL.md", "codex-skills/duo/agents/openai.yaml",
)
SKILL_ICONS = {
    "codex-skills/duo/assets/icon-128.png": "assets/icon-128.png",
    "codex-skills/duo/assets/icon-512.png": "assets/icon-512.png",
}
FILES = ORIGINAL + (
    "README.en.md", "docs/DETAILS.md", "LICENSE", "runtime.json",
    "assets/icon.svg", "assets/icon-128.png", *SKILL_ICONS,
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def absolute(raw):
    path = Path(raw).expanduser()
    if not path.is_absolute() or ".." in path.parts or any(c in str(path) for c in "\r\n`"):
        raise ValueError(f"Expected an absolute path without .., line breaks or backticks: {path}")
    return path


def location(name, previous, fallback):
    return absolute(os.getenv(name) or previous or fallback)


def private(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError(f"Expected a private directory owned by this user (0700): {path}")


def read(path):
    if path.is_symlink():
        raise ValueError(f"Refusing symbolic link: {path}")
    return path.read_bytes() if path.exists() else None


OBSOLETE_FILES = (
    "SECURITY.md",
    "README.zh-CN.md", "codex-skills/duo/assets/icon.svg", "codex-skills/duo/assets/icon-32.png",
)


def targets(plugin, skill, managed):
    result = {}
    for name in FILES + tuple(key for key in OBSOLETE_FILES if key in managed):
        src = Path(name)
        if src.parts[0] == "codex-skills":
            dest = skill / src.relative_to("codex-skills/duo")
        else:
            dest = plugin / src
        root = skill if src.parts[0] == "codex-skills" else plugin
        for parent in dest.parents:
            if parent.is_symlink():
                raise ValueError(f"Linked installation directory: {parent}")
            if parent == root:
                break
        result[name] = dest
    return result


def render(plugin, config):
    bodies = {}
    command = shlex.join([config["python"], "-I", "-B", str(plugin / "scripts/codex_bridge.py")])
    for name in FILES:
        if name == "runtime.json":
            bodies[name] = encode(config)
            continue
        body = (SOURCE / SKILL_ICONS.get(name, name)).read_bytes()
        if name == "mcp_config.json":
            spec = json.loads(body)
            spec["mcpServers"]["bridge"]["command"] = config["python"]
            body = encode(spec)
        elif name.endswith(".md"):
            body = body.replace(b"python3 ~/.gemini/config/plugins/agy-duo/scripts/codex_bridge.py", command.encode())
        bodies[name] = body
    return bodies


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def run(cmd, payload="", env=None):
    return subprocess.run(cmd, input=payload, text=True, capture_output=True, timeout=12, env=env)


def probe(plugin):
    spec = json.loads((plugin/"mcp_config.json").read_text())["mcpServers"]["bridge"]
    args = [arg.replace("${PLUGIN_ROOT}", str(plugin)) for arg in spec["args"]]
    if args != ["-I","-B",str(plugin/"scripts/mcp_server.py")]:
        raise ValueError("Unexpected MCP entry point")
    requests = [
        {"id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},
          "clientInfo":{"name":"install","version":VERSION}}},
        {"method":"notifications/initialized"},
        {"id":2,"method":"tools/list","params":{}},
    ]
    payload = "".join(json.dumps(dict(jsonrpc="2.0", **r))+"\n" for r in requests)
    response = run([spec["command"], *args],payload)
    response.check_returncode()
    init, listing = map(json.loads,response.stdout.splitlines())
    info = init["result"]["serverInfo"]
    names = [tool["name"] for tool in listing["result"]["tools"]]
    if info != {"name":"agy-duo","version":VERSION} or names != ["duo_bridge"] or names != list(spec["tools"]):
        raise ValueError("MCP version or tool mismatch")
    run([spec["command"],"-I","-B",str(plugin/"scripts/codex_bridge.py"),"--help"]).check_returncode()


PYTHON_HINT = "Python 3.9+ required. Run AGY_DUO_PYTHON=/absolute/path/to/python3 ./install.sh"


def python_path(raw):
    if not raw or not Path(raw).is_absolute():
        raise ValueError(PYTHON_HINT)
    path = absolute(raw)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"Unavailable interpreter: {path}. {PYTHON_HINT}")
    return path


def handshake(exe, env, timeout=12):
    """Keep stdin open until Codex has replied. EOF can cancel initialization."""
    request = {"id": 1, "method": "initialize",
               "params": {"clientInfo": {"name": "agy_duo", "version": VERSION}}}
    with subprocess.Popen([exe, "app-server"], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            deadline = time.monotonic() + timeout
            proc.stdin.write((json.dumps(request) + "\n").encode())
            proc.stdin.flush()
            buf = b""
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while time.monotonic() < deadline and sel.select(max(0, deadline - time.monotonic())):
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise ValueError("App Server closed before initialize response")
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        msg = json.loads(line)
                        if not isinstance(msg, dict):
                            raise ValueError("Invalid App Server response")
                        if msg.get("id") != 1 or "method" in msg:
                            continue
                        if "error" in msg or not isinstance(msg.get("result"), dict):
                            raise ValueError("App Server rejected initialize")
                        return
                raise ValueError("App Server initialize timed out")
        finally:
            try:
                proc.stdin.close()
            finally:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def doctor(plugin, skill, config, paths, hashes):
    print(f"AGY Duo {VERSION} | {sys.platform}")
    print(f"Installer Python: {sys.executable} ({sys.version.split()[0]})")
    print(f"Plugin: {plugin}\nSkill: {skill}\nData: {DATA}\nLogs: {config['logs']}")
    errors = []
    def check(label, action):
        try:
            detail = action()
            print(f"OK    {label} {detail or ''}".rstrip())
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
            errors.append(label)
            print(f"FAIL  {label}: {exc}")

    def installed_python():
        path = python_path(config["python"])
        proc = run([str(path), "-I", "-B", "-c",
                    "import sys; print(sys.version.split()[0]); sys.exit(sys.version_info < (3, 9))"])
        if proc.returncode or not proc.stdout.strip():
            raise ValueError(f"{path}. {PYTHON_HINT}")
        return f"{path} ({proc.stdout.strip()})"

    def check_files():
        if not hashes:
            raise ValueError("Run ./install.sh first")
        for name, body in render(plugin,config).items():
            if hashes.get(name) != sha(body) or read(paths[name]) != body:
                raise ValueError(f"Missing, changed or outdated: {name}")
        return f"({len(paths)})"

    def check_data():
        private(DATA)
        for path in (DATA/"sessions", DATA/"inbox", Path(config["logs"])):
            if path.exists() or path.is_symlink():
                private(path)
            else:
                path = next(parent for parent in path.parents if parent.exists())
            if not os.access(path, os.W_OK | os.X_OK):
                raise ValueError(f"Cannot write to {path}")

    check("Storage",check_data)
    check("Managed files",check_files)
    if "Managed files" not in errors:
        check("Installed Python", installed_python)
        if "Installed Python" not in errors:
            check("MCP initialize + tools/list",lambda:probe(plugin))
    exe = config["codex"]
    env = dict(os.environ, CODEX_HOME=config["codex_home"])
    def version():
        proc=run([exe,"--version"],env=env)
        proc.check_returncode()
        return proc.stdout.strip()[:90]

    check("Codex "+exe,version)
    if not any(e.startswith("Codex ") for e in errors):
        try:
            status=run([exe,"login","status"],env=env)
            if status.returncode == 0:
                print("OK    Codex CLI reports signed in")
            elif "not logged in" in (status.stdout+status.stderr).lower():
                print("FAIL  Signed out. Run codex login.")
                errors.append("login")
            else:
                print("WARN  Login unknown. Check codex login status.")
        except (OSError,subprocess.SubprocessError):
            print("WARN  Login status unavailable")
        check("App Server initialize", lambda: handshake(exe, env))
    if errors:
        raise ValueError("Resolve failed checks, then run ./install.sh --doctor again")


def uninstall(paths, hashes):
    if not hashes:
        print("No managed installation found.")
        return
    removed = 0
    for name, path in paths.items():
        if name not in hashes:
            continue
        if path.is_symlink() or (path.exists() and (not path.is_file() or sha(path.read_bytes()) != hashes[name])):
            print(f"Preserved modified file: {path}")
        elif path.exists():
            path.unlink()
            removed += 1
    directories = set()
    for name, path in paths.items():
        depth = len(Path(name).parts)
        if name.startswith("codex-skills/"):
            depth -= 2
        directories.update(list(path.parents)[:depth])
    for parent in sorted(directories, key=lambda p:len(p.parts), reverse=True):
        try:
            parent.rmdir()
        except OSError:
            pass
    RECEIPT.unlink()
    print(f"Removed {removed} managed files. History retained in {DATA}")


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--doctor",action="store_true")
    mode.add_argument("--uninstall",action="store_true")
    args=parser.parse_args()
    if sys.version_info < (3,9):
        raise ValueError(PYTHON_HINT)
    interpreter = python_path(sys.executable)
    os.umask(0o077)
    if not DATA.exists() and args.uninstall:
        print("No managed installation found.")
        return
    if not args.doctor:
        DATA.mkdir(parents=True,exist_ok=True,mode=0o700)
    if DATA.exists():
        private(DATA)
        lock_fd=os.open(DATA,os.O_RDONLY)
        fcntl.flock(lock_fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
    previous=json.loads(read(RECEIPT) or b"{}")
    saved=previous.get("config",{})
    plugins=location("AGY_PLUGINS_DIR",previous.get("plugins"),Path.home()/".gemini/config/plugins")
    codex_home=location("CODEX_HOME",saved.get("codex_home"),Path.home()/".codex")
    if previous and (str(plugins)!=previous["plugins"] or str(codex_home)!=saved["codex_home"]):
        raise ValueError("Installation roots differ. Use the original paths to uninstall before relocating.")
    plugin=plugins/"agy-duo"
    skill=codex_home/"skills/duo"
    if plugin.resolve()==SOURCE or skill.resolve()==SOURCE/"codex-skills/duo":
        raise ValueError("Run the installer from a separate source checkout")
    hashes=previous.get("files",{})
    paths=targets(plugin,skill,hashes)
    if args.uninstall:
        return uninstall(paths,hashes)
    prefs=DATA/"preferences.json"
    settings=json.loads(read(prefs) or b"{}")
    logs=location("AGY_DUO_LOGS_DIR",settings.get("logs"),DATA/"logs")
    exe=location("AGY_DUO_CODEX",saved.get("codex"),
                 shutil.which("codex") or Path.home()/".local/bin/codex")
    config=dict(logs=str(logs),codex_home=str(codex_home),codex=str(exe),python=str(interpreter))
    if args.doctor:
        return doctor(plugin,skill,saved or config,paths,hashes)
    if not exe.is_file() or not os.access(exe,os.X_OK):
        raise ValueError("Codex CLI missing. Set AGY_DUO_CODEX to its absolute executable path.")
    if logs.exists() or logs.is_symlink():
        private(logs)
    for other in (plugin, skill, DATA / "sessions", DATA / "inbox"):
        if logs.resolve() == other.resolve() or other.resolve() in logs.resolve().parents:
            raise ValueError(f"Use a dedicated logs folder outside {other}")
    before={name:read(path) for name,path in paths.items()}
    actual={name:sha(body) for name,body in before.items() if body is not None}
    if not hashes and sha(json.dumps(actual,sort_keys=True).encode())==LEGACY:
        hashes=actual
    if not hashes:
        for root in (plugin, skill):
            if any(p.is_symlink() or not p.is_dir() for p in root.rglob("*")):
                raise ValueError(f"Unmanaged installation at {root}. Inspect it before installing.")
    for name,value in actual.items():
        if hashes.get(name)!=value:
            raise ValueError(f"Preserving local changes: {paths[name]}")
    bodies=render(plugin,config)
    receipt=encode(dict(plugins=str(plugins),config=config,files={n:sha(data) for n,data in bodies.items()}))
    changes=[]
    def update(path,body):
        old=read(path)
        if old!=body:
            if body is None:
                path.unlink()
            else:
                write(path,body)
            changes.append((path,old,body))
    try:
        for name,body in bodies.items():
            update(paths[name],body)
        for name,body in bodies.items():
            if read(paths[name])!=body:
                raise ValueError(f"Installed file mismatch: {name}")
        probe(plugin)
        for name in OBSOLETE_FILES:
            if name in paths and name in actual:
                update(paths[name], None)
        update(prefs,encode(dict(settings,logs=str(logs))))
        update(RECEIPT,receipt)
    except BaseException:
        for path,old,body in reversed(changes):
            if read(path)==body:
                if old is None:
                    path.unlink()
                else:
                    write(path,old)
        raise
    print(f"AGY Duo {VERSION}: {len(bodies)} files verified, MCP ready. Refresh the plugin in Antigravity.")
    print(f"Logs: {logs}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        sys.exit(f"AGY Duo: {error}")
