# Video AI Pipeline

AI 驱动的视频自动剪辑流水线。输入视频 → AI 分析内容 → 多角色讨论 → 自动生成剪辑方案 → 执行输出。

## 工作流程

```
输入视频
  │
  ▼
┌─────────────────────┐
│ 1. 切片 (slicing)    │ 压缩 → detect-adaptive 场景检测 → 按 3-5 分钟合并区块
└─────────────────────┘
  │
  ▼
┌─────────────────────┐
│ 2. 描述 (describe)   │ Gemini 逐段描述画面内容、镜头类型、色调、音频等
└─────────────────────┘
  │
  ▼
┌─────────────────────┐
│ 3. 讨论 (discuss)    │ 导演 / 观众 / 特效 / 专场 多角色讨论制作方案
└─────────────────────┘
  │
  ▼
┌─────────────────────┐
│ 4. 方案 (plan)       │ Gemini 汇总讨论，生成可执行的剪辑命令
└─────────────────────┘
  │
  ▼
┌─────────────────────┐
│ 5. 执行 (execute)    │ 执行剪辑命令，失败自动重试
└─────────────────────┘
  │
  ▼
┌─────────────────────┐
│ 6. 审核 (review)     │ 角色审核 + 迭代改进（最多 3 轮）
└─────────────────────┘
  │
  ▼
 输出视频
```

## 特性

- **M3U8 支持** — 输入 m3u8 地址自动下载为 MP4
- **断点续传** — 中断后自动从中断阶段继续
- **失败重试** — 执行失败自动送回 Gemini 修正命令
- **Prompt 测试** — 交互式测试各阶段 Prompt，满意后固化
- **Web UI** — 可视化操作页面
- **CLI** — 命令行支持

## 环境要求

- Python 3.10+
- FFmpeg 6.x（含 ffprobe）
- [WebAI-to-API](https://github.com/your-username/WebAI-to-API)（Gemini API 代理服务，运行在 localhost:6969）

## 安装

```bash
git clone <repo>
cd video-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 启动

### Web UI（推荐）

```bash
cd /home/erpao/video-ai
python -m webui.app
# → http://127.0.0.1:5000
```

### CLI

```bash
python main.py /path/to/video/dir
python main.py https://example.com/stream.m3u8   # m3u8 地址
python main.py /path/to/video/dir --phase discuss # 从指定阶段开始
python main.py /path/to/video/dir --phase describe --test-prompt  # 测试 prompt
```

## 配置

编辑 `config.yaml`：

```yaml
slicing:
  chunk_min_sec: 180   # 每段最少 3 分钟
  chunk_max_sec: 300   # 每段最长 5 分钟
  scene_threshold: 27.0

roles:
  - name: "导演"
    session_id: "director"
  - name: "观众代表"
    session_id: "audience"
  - name: "特效指导"
    session_id: "vfx"
  - name: "专场策划"
    session_id: "special"
```

各阶段 Prompt 模板在 `prompts/` 下，可直接编辑。

## 项目结构

```
video-ai/
├── main.py               # CLI 入口
├── config.yaml           # 配置
├── webui/                # Web UI
│   ├── app.py            # Flask 应用
│   └── templates/        # 页面模板
├── phases/               # 6 个处理阶段
│   ├── slicing.py        # 切片
│   ├── describe.py       # AI 描述
│   ├── discuss.py        # 多角色讨论
│   ├── plan.py           # 方案生成
│   ├── execute.py        # 命令执行
│   └── review.py         # 审核迭代
├── utils/                # 工具
│   ├── gemini_api.py     # Gemini API 客户端
│   ├── ffmpeg.py         # FFmpeg 封装
│   └── project.py        # 项目文件管理
├── prompts/              # 各阶段 Prompt 模板
│   └── roles/            # 角色定义
└── projects/             # 项目输出
```

## Prompt Lab

Web UI 的 Prompt Lab 页可交互式测试各阶段 Prompt：

1. 选择阶段 → 加载对应 Prompt
2. 编辑 Prompt 内容
3. 点「发送测试」查看 API 响应
4. 满意后点「批准固化」
5. 不满意则修改重试
