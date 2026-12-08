<p align="center">
  <img src="assets/icon-128.png" width="96" height="96" alt="AGY Duo">
</p>

# AGY Duo

Gemini 和 Codex 各自想、一起议。你拍板，Codex 执行，Gemini 验收。

[English](README.en.md) · [使用说明](#使用说明) · [安装与卸载](#安装与卸载) · [流程与异常恢复](docs/DETAILS.md) · [隐私与安全](#隐私与安全)

## 使用说明

在 Antigravity 输入 `/duo 下一步做什么？`，选择当前项目已有的 Codex 对话，或新建一个。

1. **发起讨论**　Gemini 和 Codex 各自独立分析你的问题。
2. **交换意见**　双方核查彼此的建议，有重要分歧时继续讨论。Gemini 会解释最终方案、取舍和仍需确认的问题。
3. **确认执行**　只想听建议时，讨论到此结束。需要实施时，你可以确认、调整或取消。确认后由 Codex 执行。
4. **检查结果**　Gemini 按你的选择自动验收，或在你输入 `/duo-check` 后核查实际成果。你可以勾选想跟进的建议，带着验收依据继续讨论。

| 使用位置 | 命令 | 用途 |
|---|---|---|
| Antigravity | `/duo` | 发起联合讨论 |
| Antigravity | `/duo @new 问题` | 使用新对话讨论 |
| Codex App | `$duo` | 收到接入提示时，在选中的原对话发送 |
| Antigravity | `/duo-check` | 检查执行结果 |

直连时可选「执行并自动验收」「仅执行」或「取消」。在 Other 输入微调要求默认仅执行，若还需要本次验收，请以 `自动验收：` 开头。接入模式下，在 Codex App 原对话确认执行，完成后手动验收。

## 安装与卸载

需要 Git、Python 3.9+、支持本地插件的 Antigravity，以及已登录且支持 `app-server` 的 Codex CLI。桌面接入还需要 Codex App。无需额外安装 Python 包或配置 API 密钥。

请在同一台机器上使用同一系统账户，并在两端打开同一个项目目录。

### 方式一 · 让 Agent 安装

把下面这段话发给有本机操作权限的 Agent。

```text
请从 https://github.com/zjuMei/agy-duo 安装 AGY Duo。先检查环境，默认下载到 ~/agy-duo。若目录已存在，请核对来源并保留本地修改，来源不明或有冲突就停下来问我。阅读 README 和安装脚本后，在源码目录运行 ./install.sh，成功后用 ./install.sh --doctor 自检。保留其他插件、审批设置和聊天记录，不要强制退出应用。最后告诉我安装的版本、自检结果和需要刷新的入口。
```

### 方式二 · 命令行安装

逐行运行，第一行下载成功后再执行第二行。若使用其他目录，请将下文的 `~/agy-duo` 换成实际路径。

```sh
git clone https://github.com/zjuMei/agy-duo.git ~/agy-duo
~/agy-duo/install.sh
```

安装或升级后，等当前任务结束再刷新 Antigravity 插件，必要时重新加载 Codex Skill。若找不到命令，可运行 `~/agy-duo/install.sh --doctor` 检查安装、登录和本地连接。自检不会调用模型。

### 升级

确认 `~/agy-duo` 来自本仓库且没有未提交的改动后，运行以下命令。

```sh
git -C ~/agy-duo pull --ff-only && ~/agy-duo/install.sh
```

如果使用压缩包，请下载并解压新版，在新版源码目录运行 `./install.sh`。

### 卸载

```sh
~/agy-duo/install.sh --uninstall
```

卸载只移除未经修改的受管文件，保留个人修改、历史记录、偏好设置和源码目录。

## 适用范围与局限

- 适合需要反复讨论、实施和核查的长期项目。简单问题直接问一个助手更快。双方服务各自计量，多轮讨论会增加等待和用量。
- 主要在 macOS 使用。Linux 桌面联调待验证，WSL2 需共享路径和文件锁，属实验性支持。原生 Windows 暂不支持。
- 旧对话会保留背景，想减少历史影响可新建对话。独立起草不能保证结论正确。
- 直连与桌面端可用权限和工具可能不同。遇到正在执行的任务或回执不明，先核查原对话，避免重复派发。

<details>
<summary>自定义路径与维护</summary>

安装器在本机保存以下路径。迁移安装位置前先用原路径卸载。

| Variable / 变量 | Default / 默认值 |
|---|---|
| `AGY_PLUGINS_DIR` | `~/.gemini/config/plugins` |
| `CODEX_HOME` | `~/.codex` |
| `AGY_DUO_PYTHON` | PATH 中的 `python3`（3.9+） |
| `AGY_DUO_CODEX` | PATH → `~/.local/bin/codex` |
| `AGY_DUO_LOGS_DIR` | `~/.local/share/agy-duo/logs` |

使用可信的绝对路径。`AGY_DUO_PYTHON` 可指向符号链接，不能带参数，路径无效时停止。升级时请再次指定所需解释器。安装和升级会记录实际使用的解释器，自检也会检查已安装的解释器。

离线测试可在源码目录执行 `python3 -B -m unittest discover -s tests -v`。

</details>

## 隐私与安全

- 仅在可信工作区使用可信的源码、插件和可执行文件。AGY Duo 沿用客户端权限。仅讨论阶段依赖模型遵守指令，确认机制可减少重复派发，但无法验证操作者身份。请保留客户端审批。中断对话后，已启动的进程可能仍在运行。
- 所选 Codex 对话会收到请求和讨论材料，验收时 Gemini 可能读到后续消息。双方服务可能保留记录，请先移除密钥和个人信息，无关任务另开对话。
- 任务和临时输入位于 `~/.local/share/agy-duo/`。导出目录请设为本人专用（0700），避免同步或提交到 Git。双方交稿后才互看初稿，但同一系统账户仍能读取文件。卸载会保留历史和偏好，清理前请先结束任务。
- 发现漏洞请优先使用 GitHub 私密报告，或先索取私密联系方式。仅提供版本和脱敏复现步骤，勿公开漏洞细节、会话文件、令牌或私人路径。

## 协议与链接

- 开源协议 [MIT License](LICENSE)
- 友情链接 [LINUX DO](https://linux.do/)
