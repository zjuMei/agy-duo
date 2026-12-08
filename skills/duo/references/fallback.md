# CLI 差异和异常恢复

## 恢复前先核对

- MCP 可用时继续使用 MCP。上下文缺失用 tasks 定位原任务，再用 open 读取已封存的讨论。查看 failure，回执不清时停发。timeout 后可在原对话重新接入，禁止自动重发、取消或分叉。
- 执行断连或缺少回执先查 progress。遇 needs_reconciliation 或 execution_interrupted，用 reconcile 只读核对原轮次，不发消息。送达不明或审批阻塞时说明已知状态，禁止重跑，需要新授权时回桌面处理。

## CLI 备用入口

在项目根目录运行 `python3 ~/.gemini/config/plugins/agy-duo/scripts/codex_bridge.py` 加以下子命令。沿用主入口的授权、独立分析和用户确认要求。

- `list [--cursor ID]` 每页 5 项，使用 choices 的 label 和对应 ID。标题直达用 `start --title 完整标题`，未匹配时用返回的 choices。新建用 start new，已有对话用 start ID，接入追加 --join --parallel。
- 传正文用标准输入或私有 `~/.local/share/agy-duo/inbox/` 随机 .txt，追加 `--input-file 绝对路径 --consume`。首次缺目录可用 prepare。不要把正文拼入命令。
- 仅用户明确选用「帮我批准」且要求该任务使用此模式时，直连 start 可加 --auto-review。MCP 不设置此参数。交互授权受阻时停下，不绕过客户端审批。
- 直连后台运行 start，拿到 task 即独立分析。用 `draft TASK --wait-open` 提交，review 后后台 `synthesize TASK`；接入路径自动并行。增量用 `send TASK --round N --wait`，等待用 `wait TASK --side gemini`。接受后 `finish TASK --round N --wait-anchor`，无需执行时加 --no-action，需裁决时加 --disputed，二者互斥。finalizing 只续查 anchor，未绑定不可视为定稿成功。
- start、synthesize、send 返回 switched_to_join=true 时沿用原任务，提示用户在原对话发送 `$duo`。pending=0 时继续独立初稿，否则直接 wait。仅在用户明确要求时使用 --fork，分叉不回写。
- 先查 tasks 和 failure。accepted 仅表示收到轮次 ID，unknown 表示无法确认送达，均不得重发。已确认 ID 且设置未变时可用 recover TASK 核实是否完成。open TASK 只读返回双方已封存的完整轮次。等待超时不等于任务失败。
- 定稿时插话先核实影响。仅用户明确沿用原稿时，用 reconfirm TASK 查看原稿和最近轮次，用户确认后追加 --after ID，原对话重新接入，再 anchor。沿用原稿不代表批准执行。
- 用户明确要求替换时先展示旧任务并确认已停，用 replace-join TASK --revision 版本号传新问题，勿先取消。明确要求归档或恢复时用 archive TASK 或 restore TASK，tasks --all 查看历史。

## 验收与旧记录

- verify-open 返回 none 时用 tasks 检查待锚定任务。select_end 仅含预览，确认范围后指定 end。原执行轮次以 execution_turn_id 为准。history_changed=true 时勿混入后续对话。状态不明先查 progress，按上文恢复，无法分离无关内容时停止。
- 手动 CLI 用 verify-open TASK，必要时追加 --end 轮次ID。脱敏报告用标准输入或上文私有文件方式提交给 result TASK，有问题或未验证完整时加 --issues。验收跟进用 start --from-task TASK --verification-hash HASH --selection-id ID，按主流程提交选中内容，执行交回桌面确认。
- 用户要求重看旧建议时用 tasks(all=true) 确认任务，verify-open(task, report=true) 或 CLI verify-open TASK --report 获取 verified 或 issues 的报告和新选择标识。按[验收建议跟进](../../duo-check/SKILL.md)重新选择，不复用旧卡或重交 result。
- 仅按用户明确要求用 archive 或 restore 处理指定桥接任务。tasks --all 查看历史。归档范围仅限桥接记录。
