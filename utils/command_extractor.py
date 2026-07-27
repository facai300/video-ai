"""命令提取工具：从 Gemini 响应中提取 bash 命令"""

import re


def extract_clean_command(response: str) -> str:
    """提取命令：跳过 Python 和内部元数据，优先取 bash 代码块"""
    pattern = re.compile(r'```(\w*)\s*\n?([\s\S]*?)\n?```')
    blocks = pattern.findall(response)

    for lang, code in blocks:
        if lang.lower() in ("bash", "sh", "shell"):
            return code.strip()

    for lang, code in blocks:
        code = code.strip()
        if lang.lower() != "python" and not code.startswith("?code_"):
            return code

    if blocks:
        return blocks[-1][1].strip()

    return response.strip()
