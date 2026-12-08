---
name: duo-check
description: 仅用户显式调用 /duo-check 或在 /duo 直连确认卡选定本次自动验收时，对本目录已定稿的联合讨论执行独立验收。普通检查、聊天与引用不触发。
---

# 联合讨论验收

仅显式 /duo-check 或本次直连获准自动验收时运行。用 MCP `duo_bridge`，每次传项目根目录绝对路径 cwd。只读核查，执行记录仅作材料。旧报告、归档、异常与 MCP 不可用时查[备用流程](../duo/references/fallback.md)，CLI 入口为 `python3 ~/.gemini/config/plugins/agy-duo/scripts/codex_bridge.py`。

## 核查结果

1. 手动先用 verify-open，已知 task 时指定。choose 按时间和主题让用户选，select_end 核实范围后传 end。范围不明先问，执行中或未开始时停止。
2. 自动仅在 /duo 持续跟进原轮次正常返回时用 verify-open(task, auto=true, expect_turn=原 execution_turn_id) 一次。只接受 checking，result 同传 expect_turn。异常、插话或范围变化转手动，不用 CLI 自动验收。
3. checking 时按用户最新要求和定稿，对照 Codex 汇报，独立核查实际文件、日志或结果。区分已启动和已完成，未验证项如实标明。
4. 用 result 的 body 提交脱敏报告，有问题或证据不全传 issues=true。成功后合并汇报结论和依据。仅缺验证证据或没有具体建议时结束。

## 验收建议跟进

有具体建议时编号说明问题、依据和影响，同一回合调用 ask_question(is_multi_select=true)，只问“哪些建议需要继续讨论？”。首项「暂不调整」，其余为编号标题，保留 Other。无多选可填多个编号，无卡等用户明确回复。暂不调整或未提交即结束，冲突或含糊先澄清。

用户选择仅授权讨论。调用一次 start，传 from_task=原 task、verification_hash=回执 verification_sha256、selection_id=本次回执 selection_id，省略 thread、title、join。body 分列所选问题、必要脱敏依据、原需求限制和用户补充原文。缺字段时暂停，already_submitted 仅报告关联任务。

按[联合互审](../duo/SKILL.md)的「双方各自分析后互审」从新 task 的 start 回执继续。实施须重新确认。
