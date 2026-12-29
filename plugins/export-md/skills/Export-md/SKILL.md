---
name: Export-md
description: >-
  将当前 Antigravity 会话导出为当前工作目录下的 Markdown 文件（xxx.md）。
  当用户输入 `/Export-md`、`/export-md:Export-md`（可选附带文件名或 `--include-tools` / `--include-thinking`）或要求导出当前会话为 Markdown 时立即使用。
---

# Export-md — 导出当前会话为 Markdown

执行以下步骤即可完成当前会话的导出，无需手动拼接对话内容。

## 执行步骤

1. 使用 `run_command` 直接在当前工作目录运行本技能自带的导出脚本（不要切换目录，确保文件写入当前工作目录）：

   ```powershell
   python "$HOME/.gemini/config/plugins/export-md/skills/Export-md/scripts/export_conversation.py" [可选参数]
   ```

   如果当前环境是 macOS / Linux（bash/zsh），使用：

   ```bash
   python3 "$HOME/.gemini/config/plugins/export-md/skills/Export-md/scripts/export_conversation.py" [可选参数]
   ```

2. 参数透传规则：
   - 若用户在 `/Export-md` 后指定了文件名（如 `/Export-md summary.md` 或 `/Export-md my-chat`），将其作为第一个位置参数传给脚本。
   - 若用户要求包含工具调用记录，追加 `--include-tools`。
   - 若用户要求包含思考过程，追加 `--include-thinking`。
   - 其余情况不传额外参数，脚本会自动读取当前会话 ID（`ANTIGRAVITY_CONVERSATION_ID`）及会话标题生成 `<标题>.md`。

3. 解析脚本输出的 JSON 结果，向用户简明汇报：
   - 导出的 Markdown 文件（使用可点击的 `file://` 链接）。
   - 导出的消息条数。
