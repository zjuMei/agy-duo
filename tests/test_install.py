"""Exercise the real installer and MCP entry point without touching client accounts."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
RUN = """
import sys, runpy
from pathlib import Path
from unittest.mock import patch
root = Path(__file__).resolve().parents[2]
sys.argv[0] = str(Path(__file__).with_name("real_install.py"))
with patch.object(Path, 'home', return_value=root):
    runpy.run_path(sys.argv[0], run_name='__main__')
"""


class Installation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Example's 项目 & tools"
        self.source = self.root / "source"
        for name in ("skills", "codex-skills", "scripts", "docs", "assets"):
            shutil.copytree(SOURCE / name, self.source / name)
        for name in ("README.md", "README.en.md", "plugin.json", "mcp_config.json", "LICENSE"):
            shutil.copy2(SOURCE / name, self.source / name)
        # Exercise the production shell entry point while redirecting Path.home
        # only inside the temporary installer process.
        shutil.copy2(SOURCE / "install.sh", self.source / "install.sh")
        installer = self.source / "scripts/install.py"
        installer.rename(installer.with_name("real_install.py"))
        installer.write_text(RUN)
        self.cli = self.root / "mock codex"
        self.cli.write_text("""#!/bin/sh
case "$1" in
  --version) echo 'codex-cli test' ;;
  login) exit 0 ;;
  app-server) read -r request; echo '{"id":1,"result":{}}' ;;
  *) exit 2 ;;
esac
""")
        self.cli.chmod(0o700)
        self.data = self.root / ".local/share/agy-duo"
        self.plugin = self.root / ".gemini/config/plugins/agy-duo"
        self.skill = self.root / ".codex/skills/duo"

    def invoke(self, *args, ok=True, **settings):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGY_", "CODEX_"))}
        # Match the Python running unittest, including in the CI version matrix.
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
        env.update(settings)
        env.setdefault("AGY_DUO_CODEX", str(self.cli))
        proc = subprocess.run([str(self.source / "install.sh"), *args],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return proc.stdout + proc.stderr

    def test_handshake(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("installer", SOURCE/"scripts/install.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        def check(body, timeout=3):
            self.cli.write_text("#!/bin/sh\nread -r request\n" + body + "\n")
            installer.handshake(str(self.cli), os.environ, timeout)
        check("""echo '{"method":"notice"}'
echo '{"id":2,"result":{}}'
sleep 0.05
printf '{"id":1,'
echo '"result":{}}'
read -r done""")
        for body, message in (("exit 0","closed"), ("echo '{\"id\":1,\"error\":{}}'","rejected"),
                              ("read -r done","timed out")):
            with self.assertRaisesRegex(ValueError, message):
                check(body, 0.3)

    def test_python_override(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools/"dirname").symlink_to(shutil.which("dirname"))
        interpreter = self.root / "指定 Python 3"
        interpreter.symlink_to(sys.executable)
        options = dict(PATH=str(tools), AGY_DUO_PYTHON=str(interpreter))
        self.assertIn("AGY_DUO_PYTHON", self.invoke(PATH=str(tools), ok=False))
        self.invoke(**options)
        actual = subprocess.check_output([str(interpreter), "-I", "-B", "-c",
                                          "import sys; print(sys.executable)"], text=True).strip()
        self.assertEqual(json.loads((self.plugin/"runtime.json").read_text())["python"], actual)
        spec = json.loads((self.plugin/"mcp_config.json").read_text())
        self.assertEqual(spec["mcpServers"]["bridge"]["command"], actual)
        self.assertIn(shlex.quote(actual), (self.skill/"SKILL.md").read_text())
        # A working override must still win over a broken default.
        default = tools/"python3"
        default.write_text("#!/bin/sh\nexit 23\n")
        default.chmod(0o700)
        self.invoke(**options)
        self.assertIn("Installed Python", self.invoke("--doctor", **options))
        self.assertIn("Installer Python", self.invoke("--doctor"))
        interpreter.unlink()
        if actual == str(interpreter):
            self.assertIn("AGY_DUO_PYTHON", self.invoke("--doctor", ok=False))
        self.invoke("--uninstall", AGY_DUO_PYTHON=sys.executable)
        self.assertFalse(self.plugin.exists())

    def test_invalid_python_does_not_fall_back(self):
        broken = self.root / "broken"
        broken.symlink_to(self.root / "missing")
        marker = self.root / "injected"
        for value in ("", "python3", "./python3", str(broken), str(self.root),
                      str(self.source/"README.md"), sys.executable+" -V",
                      sys.executable+"; touch "+shlex.quote(str(marker)),
                      "/x/../bin/python3", "/x\ny", "/x\ry", "/x`y"):
            with self.subTest(value=value):
                self.assertIn("AGY_DUO_PYTHON", self.invoke(AGY_DUO_PYTHON=value, ok=False))
        self.assertFalse(marker.exists())
        self.assertFalse(self.data.exists())

    def test_old_default_python(self):
        # Simulate the old version at the installer's gate without installing 3.8.
        entry = self.source / "scripts/install.py"
        entry.write_text(RUN.replace("    runpy.run_path",
                                     "    sys.version_info = (3, 8, 0)\n    runpy.run_path"))
        self.assertIn("AGY_DUO_PYTHON", self.invoke(ok=False))
        self.assertFalse(self.data.exists())
        entry.write_text(RUN)
        self.invoke(AGY_DUO_PYTHON=sys.executable)

    def test_installed_icons(self):
        self.invoke()
        logo = json.loads((self.plugin / "plugin.json").read_text())["logo"]
        self.assertEqual((self.plugin / logo).read_bytes(), (SOURCE / "assets/icon.svg").read_bytes())
        for name in ("README.md", "README.en.md"):
            self.assertIn('src="assets/icon-128.png"', (self.plugin / name).read_text())
        self.assertTrue((self.plugin / "assets/icon-128.png").is_file())
        metadata = (self.skill / "agents/openai.yaml").read_text()
        for key, name in (("icon_small", "icon-128.png"), ("icon_large", "icon-512.png")):
            self.assertIn(f'{key}: "./assets/{name}"', metadata)
            self.assertEqual((self.skill / "assets" / name).read_bytes(), (SOURCE / "assets" / name).read_bytes())

    def test_upgrade_readme_languages(self):
        self.invoke()
        receipt = self.data / "installation.json"
        saved = json.loads(receipt.read_text())
        legacy = self.plugin / "README.zh-CN.md"
        (self.plugin / "README.md").rename(legacy)
        (self.plugin / "README.en.md").rename(self.plugin / "README.md")
        saved["files"]["README.zh-CN.md"] = saved["files"]["README.md"]
        saved["files"]["README.md"] = saved["files"].pop("README.en.md")
        receipt.write_text(json.dumps(saved))
        self.invoke()
        self.assertFalse(legacy.exists())
        self.assertIn("[English](README.en.md)", (self.plugin / "README.md").read_text())
        self.assertIn("[中文说明](README.md)", (self.plugin / "README.en.md").read_text())

    def test_upgrade_security_document(self):
        import hashlib
        self.invoke()
        legacy = self.plugin / "SECURITY.md"
        self.assertFalse(legacy.exists())
        receipt = self.data / "installation.json"
        saved = json.loads(receipt.read_text())
        legacy.write_bytes(b"old security policy")
        saved["files"][legacy.name] = hashlib.sha256(legacy.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(saved))
        self.invoke()
        self.assertFalse(legacy.exists())
        self.assertNotIn(legacy.name, json.loads(receipt.read_text())["files"])

    def test_upgrade_skill_icons(self):
        import hashlib
        self.invoke()
        receipt = self.data / "installation.json"
        saved = json.loads(receipt.read_text())
        for name in ("icon.svg", "icon-32.png"):
            path = self.skill / "assets" / name
            path.write_bytes(b"legacy icon")
            saved["files"]["codex-skills/duo/assets/" + name] = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(saved))
        self.invoke()
        self.assertEqual(sorted(p.name for p in (self.skill/"assets").iterdir()),
                         ["icon-128.png", "icon-512.png"])
        self.assertTrue((self.plugin/"assets/icon.svg").is_file())

    def test_install_update_uninstall(self):
        self.invoke()
        receipt = self.data / "installation.json"
        first = receipt.read_bytes()
        self.invoke()
        self.assertEqual(receipt.read_bytes(), first)
        self.assertIn("App Server initialize", self.invoke("--doctor"))
        self.assertEqual(json.loads(first)["config"]["logs"], str(self.data/"logs"))
        (self.source/"README.md").write_text("next version")
        self.invoke()
        self.assertEqual((self.plugin/"README.md").read_text(), "next version")
        history = self.data/"sessions"
        history.mkdir(mode=0o700)
        (history/"example").write_text("keep")
        self.cli.unlink()
        self.invoke("--uninstall")
        self.assertFalse(self.plugin.exists())
        self.assertFalse(self.skill.exists())
        self.assertTrue((self.data/"preferences.json").exists())
        self.assertEqual((history/"example").read_text(), "keep")
        self.invoke("--uninstall")

    def test_custom_paths(self):
        plugins = self.root / "扩展 $dir"
        client = self.root / "local client"
        logs = self.root / "private notes"
        self.invoke(AGY_PLUGINS_DIR=str(plugins), CODEX_HOME=str(client), AGY_DUO_LOGS_DIR=str(logs))
        self.invoke()
        plugin = plugins/"agy-duo"
        runtime = json.loads((plugin/"runtime.json").read_text())
        self.assertEqual(runtime["logs"], str(logs))
        self.assertEqual(runtime["codex_home"], str(client))
        # CI starts tests with python, while install.sh resolves python3.
        self.assertTrue(Path(runtime["python"]).samefile(sys.executable))
        command = shlex.join([runtime["python"], "-I", "-B", str(plugin/"scripts/codex_bridge.py")])
        for md in (client/"skills/duo/SKILL.md", plugin/"skills/duo-check/SKILL.md",
                   plugin/"skills/duo/references/fallback.md"):
            self.assertIn(command, md.read_text())
        self.invoke("--doctor")
        self.invoke("--uninstall")
        self.assertFalse(plugin.exists())

    def test_collisions(self):
        self.skill.mkdir(parents=True)
        custom = self.skill/"SKILL.md"
        custom.write_text("another skill")
        self.invoke(ok=False)
        self.assertFalse(self.plugin.exists())
        self.assertEqual(custom.read_text(), "another skill")
        custom.unlink()
        self.invoke()
        custom.write_text("edited")
        extra = self.plugin/"local"
        extra.write_text("mine")
        self.invoke(ok=False)
        self.invoke("--doctor", ok=False)
        self.invoke("--uninstall")
        self.assertEqual(custom.read_text(), "edited")
        self.assertEqual(extra.read_text(), "mine")

    def test_rollback(self):
        server = self.source/"scripts/mcp_server.py"
        good = server.read_bytes()
        server.write_text("raise SystemExit(2)")
        self.invoke(ok=False)
        self.assertFalse((self.data/"installation.json").exists())
        server.write_bytes(good)
        self.invoke()
        saved = (self.plugin/"README.md").read_bytes()
        (self.source/"README.md").write_text("do not keep")
        server.write_text("raise SystemExit(2)")
        self.invoke(ok=False)
        self.assertEqual((self.plugin/"README.md").read_bytes(), saved)
        self.assertEqual((self.plugin/"scripts/mcp_server.py").read_bytes(), good)

    def test_link_and_invalid_logs(self):
        self.plugin.parent.mkdir(parents=True)
        self.plugin.symlink_to(self.source, target_is_directory=True)
        self.invoke(ok=False)
        self.plugin.unlink()
        self.invoke(AGY_DUO_LOGS_DIR="relative", ok=False)
        self.assertFalse(self.skill.exists())
