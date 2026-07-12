#!/usr/bin/env python3
"""Video AI Pipeline — 7 阶段流水线"""

import argparse
import sys
from pathlib import Path

import yaml

from utils.project import create_project, load_project

PHASES = {
    "compress": "phases.compress",
    "slice": "phases.slice",
    "describe": "phases.describe",
    "narrate": "phases.narrate",
    "plan": "phases.plan",
    "validate": "phases.validate",
    "execute": "phases.execute",
}

PHASE_ORDER = ["compress", "slice", "describe", "narrate", "plan", "validate", "execute"]


def load_config(path: str = None) -> dict:
    if path is None:
        path = str(Path(__file__).parent / "config.yaml")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def import_phase(name: str):
    import importlib
    return importlib.import_module(f"phases.{name}")


def run_pipeline(video_dir: str, start_phase: str, config: dict) -> dict:
    video_dir = Path(video_dir).resolve()
    proj_json = video_dir / "project.json"

    if proj_json.exists():
        print(f"📂 加载已有项目: {video_dir.name}")
        project = load_project(str(video_dir))
    else:
        print(f"🆕 创建新项目: {video_dir.name}")
        project = create_project(str(video_dir))

    start_idx = PHASE_ORDER.index(start_phase)
    idx = start_idx
    while idx < len(PHASE_ORDER):
        phase = PHASE_ORDER[idx]
        current = project.get("current_phase", "compress")
        if phase != current and PHASE_ORDER.index(phase) < PHASE_ORDER.index(current):
            print(f"  [跳过] {phase} 已完成")
            idx += 1
            continue

        print(f"\n{'='*50}")
        print(f"  阶段: {phase} ({PHASE_ORDER.index(phase)+1}/{len(PHASE_ORDER)})")
        print(f"{'='*50}")

        module = import_phase(phase)
        project = module.run(project, config)

        if phase == "validate" and project.get("current_phase") == "validate":
            print(f"\n  ↻ 验证迭代")
            continue

        idx += 1

    status = project.get("current_phase", "unknown")
    print(f"\n{'='*50}")
    if status == "done":
        print("  ✅ 全部完成！最终视频在 output/ 目录")
        output_dir = Path(project["video_dir"]) / "output"
        if output_dir.exists():
            for f in sorted(output_dir.glob("*")):
                size = f.stat().st_size / 1024 / 1024
                print(f"     📹 {f.name} ({size:.1f}MB)")
    else:
        print(f"  流水线状态: {status}")
    print(f"{'='*50}")
    return project


# ========== 调试入口 ==========

def test_describe(project: dict, config: dict, segment_path: str = None):
    from utils.gemini_api import send_with_tracking
    from utils.project import save_prompt, save_response

    if not segment_path:
        seg_dir = Path(project["video_dir"]) / "segments"
        segments = sorted(seg_dir.glob("*.mp4"))
        if not segments:
            print("❌ 没有切片文件")
            return
        print("\n可选切片文件:")
        for i, s in enumerate(segments, 1):
            size = s.stat().st_size / 1024 / 1024
            print(f"  {i}. {s.name} ({size:.1f}MB)")
        choice = input("\n选择编号: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(segments):
            segment_path = str(segments[int(choice) - 1])
        else:
            print("❌ 无效选择")
            return

    desc_prompt = Path("prompts/describe_role_desc.txt").read_text(encoding="utf-8")
    print(f"\n  [测试-描述] {Path(segment_path).name}")
    save_prompt(project, "test_describe", desc_prompt)
    response = send_with_tracking(desc_prompt, "planner", project, config, files=[segment_path])
    save_response(project, "test_describe", {"response": response})
    print(f"\n  📝 描述结果:\n  {'='*40}\n{response}\n  {'='*40}")
    save = input("\n保存到 descriptions/ 目录？(y/N): ").strip().lower()
    if save == "y":
        seg_name = Path(segment_path).stem
        d = Path(project["video_dir"]) / "descriptions"
        d.mkdir(exist_ok=True)
        (d / f"{seg_name}.md").write_text(response, encoding="utf-8")
        print("  ✓ 已保存")


def test_narrate(project: dict, config: dict, desc_path: str = None):
    from utils.deepseek_api import send_with_tracking as ds_send
    from utils.project import save_prompt, save_response

    if not desc_path:
        desc_dir = Path(project["video_dir"]) / "descriptions"
        files = sorted(desc_dir.glob("*.md"))
        if not files:
            print("❌ 没有描述文件")
            return
        print("\n可选描述文件:")
        for i, f in enumerate(files, 1):
            print(f"  {i}. {f.name}")
        choice = input("\n选择编号: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(files):
            desc_path = str(files[int(choice) - 1])
        else:
            print("❌ 无效选择")
            return

    narration_prompt = Path("prompts/narration_deepseek.txt").read_text(encoding="utf-8")
    desc_content = Path(desc_path).read_text(encoding="utf-8")
    user_message = f"以下是视频描述文档，请根据此生成解说词：\n\n{desc_content}"

    print(f"\n  [测试-解说] 发送到解说 DeepSeek ...")
    save_prompt(project, "test_narrate", user_message)
    response = ds_send(user_message, "narration", project, config, system_prompt=narration_prompt)
    save_response(project, "test_narrate", {"response": response})

    print(f"\n  📝 解说结果:\n  {'='*40}\n{response[:1000]}\n  {'='*40}")
    if len(response) > 1000:
        print("  ...（省略）")

    save = input("\n保存为解说词文件？(y/N): ").strip().lower()
    if save == "y":
        nf = Path(project["video_dir"]) / "descriptions" / "narration.txt"
        nf.write_text(response, encoding="utf-8")
        print(f"  ✓ 已保存: {nf}")


def test_plan(project: dict, config: dict, desc_path: str = None):
    from utils.deepseek_api import send_with_tracking as ds_send
    from utils.project import save_prompt, save_response

    if not desc_path:
        desc_dir = Path(project["video_dir"]) / "descriptions"
        files = sorted(desc_dir.glob("*.md"))
        if not files:
            print("❌ 没有描述文件")
            return
        print("\n可选描述文件:")
        for i, f in enumerate(files, 1):
            print(f"  {i}. {f.name}")
        choice = input("\n选择编号: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(files):
            desc_path = str(files[int(choice) - 1])
        else:
            print("❌ 无效选择")
            return

    plan_prompt = Path("prompts/plan_deepseek.txt").read_text(encoding="utf-8")
    desc_content = Path(desc_path).read_text(encoding="utf-8")
    user_message = f"以下是视频描述文档，请根据此制定剪辑方案：\n\n{desc_content}"

    narration_file = project.get("narration_file")
    if narration_file and Path(narration_file).exists():
        narration_content = Path(narration_file).read_text(encoding="utf-8")
        user_message += f"\n\n以下是解说词：\n\n{narration_content}"

    print(f"\n  [测试-方案] 发送到运营 DeepSeek ...")
    save_prompt(project, "test_plan", user_message)
    response = ds_send(user_message, "operations", project, config, system_prompt=plan_prompt)
    save_response(project, "test_plan", {"response": response})

    print(f"\n  📝 方案结果:\n  {'='*40}\n{response[:1000]}\n  {'='*40}")
    if len(response) > 1000:
        print("  ...（省略）")


def test_script(project: dict, config: dict, plan_path: str = None):
    from utils.gemini_api import send_with_tracking
    from utils.project import save_prompt, save_response

    if not plan_path:
        plans = project.get("plans", [])
        if plans:
            print("  使用项目中的已有方案？")
            for i, p in enumerate(plans, 1):
                print(f"  {i}. {p.get('场景', f'方案_{i}')}")
            choice = input("  选择编号 (留空手动输入): ").strip()
            if choice.isdigit() and 1 <= int(choice) <= len(plans):
                plan_text = str(plans[int(choice) - 1])
            else:
                plan_text = input("  粘贴方案文本: ")
        else:
            plan_text = input("  粘贴方案文本: ")
        if not plan_text:
            print("❌ 无方案内容")
            return
    else:
        plan_text = Path(plan_path).read_text(encoding="utf-8")

    editor_prompt = Path("prompts/editor_prompt.txt").read_text(encoding="utf-8")
    tmp_dir = Path("/tmp") / f"video_ai_test_{project.get('project_name', 'test')}"

    originals = project.get("originals", [])
    source_info = "\n".join(f"    {i+1}. {o}" for i, o in enumerate(originals))
    segment_times = project.get("segment_times", {})
    times_text = "\n".join(
        f"    {name}: {t.get('start_tc','?')} → {t.get('end_tc','?')} ({t.get('duration','?')}s)"
        for name, t in sorted(segment_times.items())
    ) if segment_times else "    无片段时间信息"

    user_message = (
        f"{editor_prompt}\n\n"
        f"剪辑方案：\n{plan_text}\n\n"
        f"源视频：\n{source_info}\n\n"
        f"片段时间（以源视频为准）：\n{times_text}\n\n"
        f"中间产物放临时目录：{tmp_dir}"
    )

    print(f"\n  [测试-脚本] 发送到剪辑师 Gemini ...")
    save_prompt(project, "test_script", user_message)
    response = send_with_tracking(user_message, "planner", project, config)
    save_response(project, "test_script", {"response": response})

    print(f"\n  📝 脚本结果:\n  {'='*40}\n{response[:1000]}\n  {'='*40}")
    if len(response) > 1000:
        print("  ...（省略）")


def main():
    parser = argparse.ArgumentParser(description="Video AI Pipeline")
    parser.add_argument("video_dir", help="视频目录路径或 m3u8 地址")
    parser.add_argument("--phase", choices=PHASE_ORDER, default="compress",
                        help="从哪个阶段开始（默认 compress）")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--test", choices=["describe", "narrate", "plan", "script"],
                        help="调试模式：describe(描述) / narrate(解说) / plan(方案) / script(脚本)")
    parser.add_argument("--segment", help="测试描述时指定切片文件")
    parser.add_argument("--desc-file", help="测试方案/解说时指定描述文件")
    parser.add_argument("--plan-file", help="测试脚本时指定方案文件")

    args = parser.parse_args()
    config = load_config(args.config)

    from utils.ffmpeg import is_m3u8_url, download_m3u8
    import hashlib

    if is_m3u8_url(args.video_dir):
        url_hash = hashlib.md5(args.video_dir.encode()).hexdigest()[:12]
        cache_dir = Path("projects") / "_m3u8_cache" / url_hash
        mp4_path = cache_dir / "input.mp4"
        if not mp4_path.exists():
            print(f"检测到 m3u8 地址，开始下载...")
            download_m3u8(args.video_dir, str(cache_dir))
        else:
            print(f"使用缓存: {mp4_path}")
        proj_dir = Path("projects") / f"m3u8_{url_hash}"
        proj_dir.mkdir(parents=True, exist_ok=True)
        target = proj_dir / "input.mp4"
        if not target.exists():
            import shutil
            shutil.copy2(str(mp4_path), str(target))
        video_path = str(proj_dir)
    else:
        video_dir = Path(args.video_dir)
        if not video_dir.is_dir():
            print(f"错误: 目录不存在: {video_dir}")
            sys.exit(1)
        video_path = str(video_dir)

    vd = Path(video_path).resolve()
    proj_json = vd / "project.json"
    if proj_json.exists():
        project = load_project(video_path)
    else:
        project = create_project(video_path)

    if args.test == "describe":
        test_describe(project, config, args.segment)
    elif args.test == "narrate":
        test_narrate(project, config, args.desc_file)
    elif args.test == "plan":
        test_plan(project, config, args.desc_file)
    elif args.test == "script":
        test_script(project, config, args.plan_file)
    else:
        run_pipeline(video_path, args.phase, config)


if __name__ == "__main__":
    main()
