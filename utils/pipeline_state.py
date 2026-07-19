"""流水线状态（基于文件，跨进程安全）"""

import json
import os
import time
from pathlib import Path

PENDING_DIR = "pending"


def _pending_dir(project_dir: str) -> Path:
    return Path(project_dir) / PENDING_DIR


def save_pending_command(project_dir: str, command: str,
                         content_name: str, plan_idx: int,
                         cmd_file: str = ""):
    """保存待审核命令到文件"""
    d = _pending_dir(project_dir)
    d.mkdir(exist_ok=True)

    (d / "pending_command.sh").write_text(command, encoding="utf-8")
    meta = {
        "content_name": content_name,
        "plan_idx": plan_idx,
        "cmd_file": cmd_file,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (d / "pending_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    # 清理旧的信号
    for f in ["approved.signal", "rejected.signal", "approved_command.sh"]:
        (d / f).unlink(missing_ok=True)


def get_pending_command(project_dir: str) -> dict | None:
    """获取待审核命令，如果没有返回 None"""
    d = _pending_dir(project_dir)
    cmd_file = d / "pending_command.sh"
    meta_file = d / "pending_meta.json"
    if not cmd_file.exists():
        return None
    meta = {}
    if meta_file.exists():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    return {
        "command": cmd_file.read_text(encoding="utf-8"),
        "content_name": meta.get("content_name", ""),
        "plan_idx": meta.get("plan_idx", 0),
        "cmd_file_path": meta.get("cmd_file", ""),
    }


def approve_command(project_dir: str, approved_command: str):
    """用户批准命令"""
    d = _pending_dir(project_dir)
    (d / "approved_command.sh").write_text(approved_command, encoding="utf-8")
    (d / "approved.signal").write_text("approved", encoding="utf-8")


def reject_command(project_dir: str):
    """用户驳回命令"""
    d = _pending_dir(project_dir)
    (d / "rejected.signal").write_text("rejected", encoding="utf-8")


def wait_for_decision(project_dir: str, poll_interval: float = 0.5,
                      timeout: float | None = None) -> tuple:
    """等待用户决策，返回 (approved: bool, command: str)"""
    d = _pending_dir(project_dir)
    t0 = time.time()
    while True:
        if (d / "approved.signal").exists():
            cmd = (d / "approved_command.sh").read_text(encoding="utf-8")
            _cleanup(d)
            return True, cmd
        if (d / "rejected.signal").exists():
            _cleanup(d)
            return False, ""
        if timeout and time.time() - t0 > timeout:
            return False, ""
        time.sleep(poll_interval)


def _cleanup(d: Path):
    """清理待审核目录"""
    import shutil
    if d.exists():
        shutil.rmtree(d)
