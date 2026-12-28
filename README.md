# Max Companion

一个跑在本机的「陪伴型 AI 聊天」项目：Max 会主动找你聊天，也会陪你说说话、记住你说过的事，还能生成自己的日记和一周日程。聊天界面用浏览器访问，数据都保存在你自己的电脑里。

> 当前版本面向 **macOS**。核心逻辑是纯 Python 标准库，Windows 需要额外改造（通知、启动方式、文件锁等），暂不直接支持。

## 特性

- 双向聊天 + 主动陪伴（按时间段随机发起话题）
- 长期记忆抽取、当前情境、情绪系统、生气系统、小脾气催促
- 日记与一周日程生成
- 聊天记录归档，避免界面越来越卡
- 可编辑的资料库（人设、世界观、人物、地点、消息池等）
- 数据本地存储，**不会上传**（聊天记录、记忆、情绪、日记等都是本地 JSON）

## 运行要求

- macOS 12+
- 系统自带 Python 3.9 或更高版本（仅标准库，无第三方依赖）
- 你自己的、兼容 OpenAI 格式的 API 接口和 Key（例如 DeepSeek、火山方舟等）

## 快速开始

### 方式一：安装后台服务（推荐，可常驻）

```bash
bash scripts/install_launchd.sh
```

然后用浏览器打开 <http://127.0.0.1:8765/> 即可。

停止后台服务：

```bash
bash scripts/uninstall_launchd.sh
```

### 方式二：临时前台运行

```bash
bash scripts/start.sh
```

同样访问 <http://127.0.0.1:8765/>；按 `Ctrl+C` 停止。

首次运行会自动生成 `config.json`。打开控制台，在顶部「模型与接口」里填入你自己的接口地址、模型名和 API Key，点「保存接口」。

### 可选：原生窗口 App

```bash
bash window/build.sh
open dist/Max.app
```

它会用 WebView 打开本机后端；前提是后台服务已经启动。

## 配置

所有配置都在 `config.json`（从 `config.example.json` 复制而来）。关键项：

- `model.api_key`：你自己的 API Key（**不要提交到仓库**）
- `model.base_url`：接口地址，需以 `http://` 或 `https://` 开头
- `model.model`：模型名
- `count_per_day` / `window_start` / `window_end`：每天主动消息条数与时间窗口
- `weather` / `news`：天气与新闻来源
- 其余各功能块（情绪、记忆、日记、归档、生气等）可在控制台里开关与调整

## 目录结构

```
├── server.py          # HTTP 后端（仅监听 127.0.0.1）
├── scheduler.py       # 定时任务：主动消息、记忆抽取、日记、归档、情绪
├── common.py          # 配置、天气、新闻、消息选择、通知
├── reply_engine.py    # LLM 回复与气泡分段
├── long_memory.py     # 长期记忆
├── mood.py / anger.py # 情绪 / 生气
├── diary.py / weeklife.py / history_trim.py / scene.py
├── console.html / chat.html / lore.html / diary.html / album.html
├── assets/            # 原创占位素材（可自行替换）
├── window/            # 可选的 macOS 原生窗口外壳
├── launchd/           # macOS 后台服务模板
└── scripts/           # 安装 / 卸载 / 启动脚本
```

## 关于素材与版权

仓库内的头像、背景、相册、聊天表情和图标由项目作者自行生成/制作，角色设定、世界观与文案也由项目作者整理；**这些内容仅用于个人学习与交流，请勿用于商业用途**。

本项目是非官方作品。如其中涉及第三方作品的角色名、设定或形象，相关权利归原权利人所有；公开使用前请自行确认授权范围。详见 [DISCLAIMER.md](DISCLAIMER.md)。

## 隐私

- 聊天记录、长期记忆、情绪状态、日记、场景等数据都保存在项目目录下，并已加入 `.gitignore`，不会被提交。
- API Key 只保存在本地 `config.json`，请勿提交或分享。
- 后端默认只监听 `127.0.0.1`，并带 Host 校验与 CSRF 防护；如需局域网/远程访问，请自行加上鉴权和 HTTPS。

## License

代码与随附原创素材采用 [MIT License](LICENSE)。第三方内容保留各自权利。
