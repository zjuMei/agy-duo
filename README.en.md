<p align="center">
  <img src="assets/icon-128.png" width="96" height="96" alt="AGY Duo">
</p>

# AGY Duo

Gemini and Codex think independently and compare notes. You decide. Codex implements, and Gemini checks the result.

[中文说明](README.md) · [Usage](#usage) · [Install and uninstall](#install-and-uninstall) · [Workflow and recovery (中文)](docs/DETAILS.md) · [Security and privacy](#security-and-privacy)

## Usage

In Antigravity, enter `/duo What should we do next?` and choose an existing Codex chat for the current project or start a new one.

1. **Start a discussion.** Gemini and Codex each analyze your question independently.
2. **Compare approaches.** They review each other’s suggestions and discuss any significant disagreements. Gemini explains the final recommendation, trade-offs and open questions.
3. **Decide whether to proceed.** If you only want advice, stop here. Otherwise, approve, adjust or cancel the plan. Codex carries out the work you approve.
4. **Check the result.** Gemini verifies the work automatically if you selected that option, or when you enter `/duo-check`. Select any findings you want to discuss further, along with the evidence from the review.

| Where | Command | Purpose |
|---|---|---|
| Antigravity | `/duo` | Start a joint discussion |
| Antigravity | `/duo @new question` | Start with a new Codex chat |
| Codex App | `$duo` | Join in the selected chat when prompted |
| Antigravity | `/duo-check` | Check the result |

In direct mode, choose **执行并自动验收** (execute and check once), **仅执行** (execute only) or **取消** (cancel). Minor adjustments in Other default to execution only. Start with `自动验收：` to include verification for this run. For desktop handoff, approve the plan in the original Codex chat and request verification manually after execution.

## Install and uninstall

You need Git, Python 3.9+, Antigravity with local plugin support, and a signed-in Codex CLI with `app-server` support. Desktop handoff also requires the Codex App. No extra Python packages or API keys are needed.

Open the same project folder in both apps on the same machine under the same OS account.

### Option 1 · Ask an agent to install

Send this to an agent with local access.

```text
Install AGY Duo from https://github.com/zjuMei/agy-duo. Check the prerequisites first and use ~/agy-duo by default. If the folder exists, verify its origin and preserve local edits. Stop and ask me if the origin is unclear or there is a conflict. Read the README and installer, then run ./install.sh in the source folder. If it succeeds, run ./install.sh --doctor. Keep other plugins, approval settings and chats intact. Do not force-quit apps. Tell me the installed version, check results and what to refresh.
```

### Option 2 · Install from the terminal

Run each line separately. Continue only if the download succeeds. If you choose another folder, replace `~/agy-duo` throughout the commands below.

```sh
git clone https://github.com/zjuMei/agy-duo.git ~/agy-duo
~/agy-duo/install.sh
```

After installing or upgrading, wait for active tasks to finish, then refresh the Antigravity plugin and reload Codex skills if needed. If commands are missing, run `~/agy-duo/install.sh --doctor` to check the installation, login and local connections without calling a model.

### Upgrade

Check that `~/agy-duo` points to this repository and has no uncommitted changes, then run the following command.

```sh
git -C ~/agy-duo pull --ff-only && ~/agy-duo/install.sh
```

For ZIP installs, download and extract the latest version, then run `./install.sh` in the new source folder.

### Uninstall

```sh
~/agy-duo/install.sh --uninstall
```

This removes only unchanged managed files. Local edits, history, preferences and the source folder stay intact.

## Scope and limits

- Best for ongoing projects with repeated decisions and checks. A single assistant may be faster for simple questions. Both services meter usage, and more rounds can increase latency and cost.
- macOS is the primary target. Linux desktop integration awaits validation. WSL2 is experimental and requires shared paths and locks. Native Windows is unsupported.
- Existing chats carry prior context. Use a new chat for a fresh perspective. Independent drafts do not guarantee accuracy.
- Desktop and direct mode can have different tools and permissions. If a task is active or delivery is uncertain, inspect the original chat before retrying.

<details>
<summary>Custom paths and maintenance</summary>

The installer saves these paths locally. Uninstall with the old paths before relocating.

| Variable / 变量 | Default / 默认值 |
|---|---|
| `AGY_PLUGINS_DIR` | `~/.gemini/config/plugins` |
| `CODEX_HOME` | `~/.codex` |
| `AGY_DUO_PYTHON` | PATH → `python3` (3.9+) |
| `AGY_DUO_CODEX` | PATH → `~/.local/bin/codex` |
| `AGY_DUO_LOGS_DIR` | `~/.local/share/agy-duo/logs` |

Use trusted absolute paths. `AGY_DUO_PYTHON` accepts executable symlinks but no flags. An invalid override stops the command. Repeat the override when upgrading. Installation saves the active interpreter for both clients and doctor checks it separately.

Run offline tests in the checkout with `python3 -B -m unittest discover -s tests -v`.

</details>

## Security and privacy

- Use trusted workspaces, checkouts, plugins and executables. AGY Duo inherits client permissions. Review-only behavior relies on model instructions. Confirmation helps prevent duplicate dispatch but cannot authenticate the person approving it. Keep native approvals enabled. Interrupting a turn may leave processes running.
- The selected Codex chat receives discussion material. Gemini may read later messages during verification. Both services may retain content. Redact secrets and personal data, and start a fresh chat for unrelated work.
- Sessions and inputs live under `~/.local/share/agy-duo/`. Keep exports in a private (0700), unsynced folder outside Git. Drafts are shared after both submissions, but the same OS account can read both files. Uninstall retains history and preferences. End active tasks before removing records.
- Report vulnerabilities privately through GitHub when available or request a private channel. Include versions and redacted reproduction steps. Keep exploit details, session files, tokens and private paths out of public reports.

## License and links

- [MIT License](LICENSE)
- Community link · [LINUX DO](https://linux.do/)
