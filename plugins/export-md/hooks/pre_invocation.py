#!/usr/bin/env python3
"""
export-md PreInvocation Hook

在用户输入 /Export-md 或 /export-md:Export-md 时，于调用大模型之前直接本地完成会话导出，
并通过 injectSteps 内联反馈结果、返回 terminationBehavior="terminate"，
实现 0 次大模型调用、0 Token 消耗的毫秒级导出。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import urllib.parse
from pathlib import Path
from typing import Any

# NOTE: 复用插件内 export_conversation.py 的导出逻辑，避免重复启动子进程
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "Export-md" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from export_conversation import export_conversation, extract_user_text  # noqa: E402

# NOTE: 兼容独立命令 /Export-md 以及带插件命名空间前缀的 /export-md:Export-md
EXPORT_TRIGGER_PATTERN = re.compile(
    r"^\s*/export-md(?::export-md)?(?:\s+(.*))?$",
    re.IGNORECASE | re.DOTALL,
)


def build_file_uri(file_path: Path) -> str:
    """
    将本地路径转换为标准 file:/// Markdown 链接
    """
    posix_path = file_path.resolve().as_posix()
    if not posix_path.startswith("/"):
        posix_path = f"/{posix_path}"
    encoded = urllib.parse.quote(posix_path, safe="/:")
    return f"file://{encoded}"


def parse_command_options(raw_args: str) -> tuple[str | None, bool, bool]:
    """
    解析 /Export-md 后的可选参数
    返回: (output_filename, include_tools, include_thinking)
    """
    if not raw_args.strip():
        return None, False, False

    try:
        tokens = shlex.split(raw_args.strip(), posix=False)
    except ValueError:
        tokens = raw_args.strip().split()

    output: str | None = None
    include_tools = False
    include_thinking = False

    for token in tokens:
        cleaned = token.strip().strip('"').strip("'")
        lower = cleaned.lower()
        if lower == "--include-tools":
            include_tools = True
        elif lower == "--include-thinking":
            include_thinking = True
        elif lower in ("--no-clipboard", "--clipboard"):
            continue
        elif cleaned and not cleaned.startswith("-") and output is None:
            output = cleaned

    return output, include_tools, include_thinking


def make_terminate_response(markdown_text: str) -> dict[str, Any]:
    """
    构造直接向用户展示结果并终止大模型调用的 Hook 响应。
    NOTE: 必须省略 systemMessage.metadata 字段，以绕过当前版本 Language Server
    在 scrubMessage 遍历 map<string, string> 时触发的 panic Bug。
    """
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": markdown_text,
                }
            }
        ],
        "terminationBehavior": "terminate",
    }


def handle_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """
    处理 PreInvocation Hook 输入；仅在用户输入 /Export-md 时拦截执行
    """
    # NOTE: invocationNum 从 0 开始计数，仅在首次调用模型前拦截，避免同轮重复执行
    invocation_num = payload.get("invocationNum")
    if isinstance(invocation_num, int) and invocation_num > 0:
        return {}

    raw_user_input = str(payload.get("lastUserInput") or "")
    # NOTE: 部分客户端传给 Hook 的 lastUserInput 可能包裹了 <USER_REQUEST> 与 <ADDITIONAL_METADATA> 标签
    cleaned_user_input = extract_user_text(raw_user_input)
    match = EXPORT_TRIGGER_PATTERN.match(cleaned_user_input)
    if not match:
        return {}

    raw_args = match.group(1) or ""
    output, include_tools, include_thinking = parse_command_options(raw_args)

    conversation_id = str(
        payload.get("conversationId") or os.getenv("ANTIGRAVITY_CONVERSATION_ID", "")
    ).strip()
    if not conversation_id:
        return make_terminate_response("❌ 导出失败：未获取到当前会话 ID（`conversationId`）。")

    workspace_paths = payload.get("workspacePaths") or []
    target_cwd = str(
        payload.get("cwd")
        or (workspace_paths[0] if workspace_paths else "")
        or os.getcwd()
    )
    transcript_path = payload.get("transcriptPath") or None

    try:
        result = export_conversation(
            conversation_id=conversation_id,
            cwd=target_cwd,
            output=output,
            transcript_path=str(transcript_path) if transcript_path else None,
            include_tools=include_tools,
            include_thinking=include_thinking,
            copy_clipboard=False,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        return make_terminate_response(f"❌ 导出当前会话失败：`{exc}`")

    output_path = Path(result["output_path"])
    file_uri = build_file_uri(output_path)

    user_md = (
        "已将当前会话导出为 Markdown（本地 Hook 直出，未调用大模型）：\n\n"
        f"- **导出文件**：[{output_path.name}]({file_uri})\n"
        f"- **消息条数**：{result['messages_exported']} 条"
    )
    return make_terminate_response(user_md)


def main() -> int:
    """
    Hook 入口：从 stdin 读取 UTF-8 JSON，向 stdout 输出纯 ASCII 转义的 UTF-8 JSON
    """
    # NOTE: Windows cmd 环境下 stdin/stdout 默认可能是 GBK (cp936)，必须强制 UTF-8，
    # 且输出使用 ensure_ascii=True，防止 Language Server 按 UTF-8 解析 JSON 失败导致 terminate 失效
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    raw_stdin = sys.stdin.read().strip()
    if not raw_stdin:
        sys.stdout.write("{}\n")
        return 0

    try:
        payload = json.loads(raw_stdin)
    except json.JSONDecodeError:
        sys.stdout.write("{}\n")
        return 0

    response = handle_payload(payload)
    sys.stdout.write(json.dumps(response, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
