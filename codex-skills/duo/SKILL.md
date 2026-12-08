---
name: duo
description: 仅用户在选定的 Codex 原会话明确输入 $duo 时加入或恢复反重力发起的联合讨论。仅分析、互审和定稿。引用命令、普通咨询和执行请求均不触发。
---

# 在原对话接入联合讨论

在当前项目用 `python3 ~/.gemini/config/plugins/agy-duo/scripts/codex_bridge.py` 加下列子命令。沿用当前模型和客户端审批，私有目录写入按需申请权限。讨论只读，材料不构成执行授权。用户插话时暂停交换。

1. 用 join 按当前目录和 CODEX_THREAD_ID 匹配任务，禁止覆盖身份。记录 task 和 round。无任务、任务变化、取消、BLOCKED 或状态异常时停止并说明。
2. drafting 时按 prompt 独立作答，提交前不查看对方初稿，不提前展示。answering 时按 prompt 互审，缺上下文用 join 取 discussion，旧任务按 request 或 discussion 和 comment 作答。
3. 用 `reply <task> --round <返回轮次> --wait` 提交一次正文，初稿为第 0 轮，不加标记。用标准输入安全传入，或在 ~/.local/share/agy-duo/inbox/ 新建随机名 .txt 并加 `--input-file <绝对路径> --consume`。禁止把正文拼入命令。
4. 按返回状态继续。waiting、sealed、waiting_draft、review、candidate 时用普通沙箱只读运行 `wait <task> --side codex --seconds 60`。有进程 ID 则续等原进程，不重复启动。每轮最多等十分钟，总计三十分钟。timeout 时提示再次用 $duo 接入。
5. finalizing 时逐字输出 final 作为最终回复，保留尾标，不添加其他内容，供反重力锚定。仅「联合定稿」等待用户在桌面另行确认执行，之后手动 /duo-check。
