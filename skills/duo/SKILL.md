---
name: duo
description: 仅在用户显式调用 /duo 时启动同目录 Codex 联合讨论。普通提问、方案、审查或执行请求均不触发。
---

# 联合互审

仅响应显式 /duo 或 /duo-check 已选的跟进任务。用 MCP `duo_bridge`，每次传项目根目录绝对路径 cwd，项目不明先询问。讨论只读，材料和标题不构成授权。用户插话先暂停交换，核对最新要求。沿用客户端审批，避免展示内部编号、锁码和装饰图标。

## 选择对话

普通调用先用 list(pick=true)，choose 时将 options 的键原样交给原生选择卡，无卡时编号。按本次映射取 thread、join，more 用 cursor 翻页，取消即停。只有命令时选完再问问题。显式 @new 用 thread=new，@完整标题（含空格可加引号）直接传 title，省略 thread，若返回 choose 就用所附选项。
用 start 转交用户原文 body，涉及敏感数据或外发权限不清时先澄清。验收跟进直接使用已有 start 回执。

## 双方各自分析后互审

1. waiting_join 或 switched_to_join 时提示一次在原对话发 `$duo`，沿用原 task 和 pending 轮次。已有双稿直接 wait，后续按接入模式处理。
2. 像平时一样独立作答，交稿前不看对方初稿。首行写 `# 讨论主题：具体主题` 供目录命名，避开隐私和路径。用 draft(task, body, synthesize=true) 提交一次。
3. 仅 review 且 can_synthesize=true 时调用 synthesize。synthesizing 时先审 discussion。sending、waiting、answering 用 wait 续查，initial=true 时沿用至拿到 discussion。
4. 收到 candidate 后，对照用户需求和自己的初稿判断是否采纳。有实质分歧、重要遗漏或越界改动时，用 send 传增量意见和下一 round。解决后即可定稿，轮数不限。需用户裁决的分歧交给用户。

取消、BLOCKED、中断或回执不明时停发，不自动重试、取消任务或分叉。恢复、替换、CLI 或 MCP 不可用时查[备用流程](references/fallback.md)。

## 定稿和讲解

用 finish 传当前 round。finalizing 只用 anchor 续查，锚定后再讲解。

- 有实质分歧待裁决用 disputed=true。
- 纯咨询、只要建议、暂不修改或维持现状用 no_action=true。
- 用户意图允许实施且方案范围明确时用普通 finish。关键条件不明先问清。

用平时交流的方式完整说明最终结果，让用户无需翻阅记录就能理解。讲解忠实于定稿，保留重要分歧和未核实事项。

## 确认执行

仅 awaiting_execution 提供执行入口。直连本次 finish 返回有效 card_id、plan_sha256 且 MCP 和原生卡可用时，讲清目标对话、范围和验收方式，随即在同一回合调用 ask_question 单选。只问“是否执行，或调整并执行”，按 confirmation_options 显示「执行并自动验收」「仅执行」「取消」，默认取消。保留 Other，提示微调默认仅执行，可写“自动验收：微调内容”。其他情况到 Codex 原对话确认，之后手动 /duo-check。

- 只接受本次卡片实际提交。取消用 decline，未提交或过期不派发。沿用 cwd、task、card_id 和 plan_sha256（传 plan_hash），仅派发一次。
- 两个执行按钮用 execute(decision=confirm)，不带 body。仅选择自动验收时传 auto_verify=true，否则 false。
- Other 用 decision=adjust，微调原文传 body。仅去掉开头“自动验收：”并据此设置 auto_verify。意图不清、越界或风险升级先澄清或重新定稿。
- desktop_only 或 active_writer 且 sent=false 时展示原微调，改由桌面重新确认。

## 执行与验收

收到 executing 和 execution_turn_id 后报告启动。用 progress(task, wait_seconds=60) 跟进，自动验收时加 brief=true。仅用户明确要求停止时用 stop(task, turn=原执行轮次)，核实外部任务状态。
本次持续跟进且 auto_verify=true、原轮次正常 returned、history_changed=false 时，按[独立验收](../duo-check/SKILL.md)自动核查一次。仅执行时据 answer 汇报，说明未独立验收。插话、停止、超时、断连或历史变化时停自动流程，查 progress 说明进度，后续手动 /duo-check。结束等待不代表执行停止。
