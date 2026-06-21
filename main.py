#!/usr/bin/env python3
"""Video AI Pipeline — 主入口编排"""

import argparse
import sys
import subprocess
from pathlib import Path

import yaml

from utils.project import create_project, load_project, save_project

# 阶段名称 => 模块映射
PHASES = {
    "slicing": "phases.slicing",
    "describe": "phases.describe",
    "discuss": "phases.discuss",
    "plan": "phases.plan",
    "execute": "phases.execute",
    "review": "phases.review",
}

PHASE_ORDER = ["slicing", "describe", "discuss", "plan", "execute", "review"]


def load_config(path: str = None) -> dict:
    if path is None:
        path = str(Path(__file__).parent / "config.yaml")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def import_phase(name: str):
    """动态导入阶段模块"""
    import importlib
    return importlib.import_module(f"phases.{name}")


def run_pipeline(video_dir: str, start_phase: str, config: dict) -> dict:
    """从指定阶段开始运行流水线"""
    proj_name = Path(video_dir).name
    project = None

    # 尝试加载已有项目
    projects_dir = Path(config.get("projects_dir", "projects"))
    proj_json = projects_dir / proj_name / "project.json"
    if proj_json.exists():
        print(f"📂 加载已有项目: {proj_name}")
        project = load_project(proj_name)
    else:
        print(f"🆕 创建新项目: {proj_name}")
        project = create_project(video_dir)

    start_idx = PHASE_ORDER.index(start_phase)
    for phase in PHASE_ORDER[start_idx:]:
        # 检查是否已完成（断点续传支持）
        current = project.get("current_phase", "slicing")
        if phase != current and PHASE_ORDER.index(phase) < PHASE_ORDER.index(current):
            print(f"  [跳过] {phase} 已完成")
            continue

        print(f"\n{'='*50}")
        print(f"  阶段: {phase}")
        print(f"{'='*50}")

        module = import_phase(phase)
        project = module.run(project, config)

        if phase == "plan" and project.get("current_phase") == "plan":
            # 审核迭代：回到 plan
            continue

        if phase == "execute" and project.get("current_phase") == "plan":
            # 执行失败重试后回到 plan
            continue

    status = project.get("current_phase", "unknown")
    print(f"\n{'='*50}")
    if status == "done":
        print("  ✅ 流水线全部完成！")
    else:
        print(f"  流水线状态: {status}")
    print(f"{'='*50}")

    return project


def test_prompt_mode(video_dir: str, test_phase: str, config: dict):
    """交互式 prompt 测试模式"""
    proj_name = Path(video_dir).name
    projects_dir = Path(config.get("projects_dir", "projects"))
    proj_json = projects_dir / proj_name / "project.json"

    if proj_json.exists():
        project = load_project(proj_name)
    else:
        project = create_project(video_dir)

    module = import_phase(test_phase)
    prompt_dir = Path("prompts")

    from utils.gemini_api import chat_raw, upload_video
    from utils.project import save_prompt, save_response

    print(f"\n🧪 Prompt 测试模式 — 阶段: {test_phase}")
    print("=" * 50)

    while True:
        # 列出相关 prompt 文件
        if test_phase == "discuss":
            prompt_files = [
                prompt_dir / "discuss_round1.txt",
                prompt_dir / "discuss_round2.txt",
            ]
            role_dir = prompt_dir / "roles"
            for rf in sorted(role_dir.glob("*.txt")):
                prompt_files.append(rf)
        else:
            prompt_files = sorted(prompt_dir.glob(f"{test_phase}*.txt"))

        print("\n📄 相关 prompt 文件:")
        for i, pf in enumerate(prompt_files, 1):
            print(f"  {i}. {pf}")

        print("\n   a. 执行测试请求")
        print("   s. 查看请求/响应记录")
        print("   q. 退出测试模式")
        choice = input("\n选择 (编号修改文件 / a执行 / s查看 / q退出): ").strip()

        if choice == "q":
            break
        elif choice == "a":
            _do_test_request(project, test_phase, module, config)
        elif choice == "s":
            _show_records(project, test_phase)
        elif choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(prompt_files):
                _edit_file(str(prompt_files[idx]))
        else:
            print("  无效输入")

    # 固化 prompt：标记为不再修改
    print("\n✅ 测试完成。Prompt 已就绪。")
    project["current_phase"] = test_phase
    save_project(project)


def _do_test_request(project: dict, phase: str, module, config: dict):
    """执行单次测试请求"""
    print(f"\n  🚀 发送 {phase} 阶段测试请求...")
    try:
        result = module.run(project, config)
        print(f"  ✅ 请求成功，响应已保存到 responses/")
        # 打印最后一条响应
        resp_dir = Path(project["project_dir"]) / "responses"
        resp_files = sorted(resp_dir.glob(f"{phase}*.json"))
        if resp_files:
            import json
            last = resp_files[-1]
            data = json.loads(last.read_text(encoding="utf-8"))
            text = data.get("response", "") or str(data)
            print(f"\n  📝 响应预览 (前 500 字符):")
            print(f"  {text[:500]}")
    except Exception as e:
        print(f"  ❌ 请求失败: {e}")


def _show_records(project: dict, phase: str):
    """显示已保存的请求/响应记录"""
    proj_dir = Path(project["project_dir"])
    prompt_dir = proj_dir / "prompts"
    resp_dir = proj_dir / "responses"

    print(f"\n  📁 Prompt 记录 ({prompt_dir}):")
    for f in sorted(prompt_dir.glob(f"{phase}*")):
        print(f"    {f.name}")

    print(f"\n  📁 响应记录 ({resp_dir}):")
    for f in sorted(resp_dir.glob(f"{phase}*")):
        print(f"    {f.name}")


def _edit_file(file_path: str):
    """用编辑器打开文件"""
    editors = ["vim", "nano", "vi"]
    for editor in editors:
        try:
            subprocess.run([editor, file_path], check=True)
            print(f"  ✅ {file_path} 已更新")
            return
        except (FileNotFoundError, subprocess.CalledProcessError):
            continue
    print(f"  ⚠ 无法打开编辑器，请手动编辑: {file_path}")


def main():
    parser = argparse.ArgumentParser(description="Video AI Pipeline")
    parser.add_argument("video_dir", help="视频目录路径或 m3u8 地址")
    parser.add_argument("--phase", choices=PHASE_ORDER, default="slicing",
                        help="从哪个阶段开始（默认 slicing）")
    parser.add_argument("--test-prompt", action="store_true",
                        help="Prompt 测试模式（交互式测试 prompt 并保存请求/响应）")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")

    args = parser.parse_args()
    config = load_config(args.config)

    # 检测是否为 m3u8 地址
    from utils.ffmpeg import is_m3u8_url, download_m3u8
    from pathlib import Path as _Path

    if is_m3u8_url(args.video_dir):
        import hashlib
        url_hash = hashlib.md5(args.video_dir.encode()).hexdigest()[:12]
        cache_dir = _Path("projects") / "_m3u8_cache" / url_hash
        mp4_path = cache_dir / "input.mp4"

        if not mp4_path.exists():
            print(f"检测到 m3u8 地址，开始下载...")
            download_m3u8(args.video_dir, str(cache_dir))
        else:
            print(f"使用缓存: {mp4_path}")

        proj_dir = _Path("projects") / f"m3u8_{url_hash}"
        proj_dir.mkdir(parents=True, exist_ok=True)
        target = proj_dir / "input.mp4"
        if not target.exists():
            import shutil
            shutil.copy2(str(mp4_path), str(target))
        video_path = str(proj_dir)
    else:
        video_dir = _Path(args.video_dir)
        if not video_dir.is_dir():
            print(f"错误: 目录不存在: {video_dir}")
            sys.exit(1)
        video_path = str(video_dir)

    if args.test_prompt:
        test_prompt_mode(video_path, args.phase, config)
    else:
        run_pipeline(video_path, args.phase, config)


if __name__ == "__main__":
    main()
