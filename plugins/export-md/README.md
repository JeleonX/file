# Export Markdown (`export-md`)

将当前 Antigravity 会话导出为当前工作目录下的 `.md` 文件。

- **零大模型调用**：通过 `PreInvocation` Hook 在发往大模型之前直接本地完成导出并终止本轮，**0 Token 消耗、毫秒级响应**。
- **全端通用**：自动兼容 **Antigravity 2.0 App**、**Antigravity IDE** 与 **Antigravity CLI (`agy`)**。

## 使用方式

在任意会话中输入：

- `/Export-md` 或 `/export-md:Export-md`：自动以会话标题（或时间戳）命名，导出到当前工作目录。
- `/Export-md 文件名.md`：指定导出文件名。
- `/Export-md --include-tools`：在导出的 Markdown 中以折叠块包含工具调用记录。
- `/Export-md --include-thinking`：在导出的 Markdown 中以折叠块包含模型思考过程。
