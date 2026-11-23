# 线簿评测系统 · 本地启动

需要 Python 3.12、Node.js（与 CI 一致使用 22）和 uv。以下命令在仓库根目录执行。

## 安装依赖

首次启动或依赖更新后执行：

```powershell
uv sync
npm --prefix frontend ci
```

## 启动评测工作台

```powershell
npm --prefix frontend run build:workbench
uv run --no-sync python -m eval.benchmark.workbench_api
```

启动后访问 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。工作台仅监听本机，无需启动写作台。前端代码更新后重新构建，平时可直接执行第二条命令。

默认加载 `writing` 任务库，以及本机已有的 T01 历史索引。运行档案默认保存在 `eval/data/workbench/`。可用 `--port` 更换端口、`--state` 指定档案目录、`--history` 指定历史索引，或用一个或多个 `--library 库ID=目录` 替换任务库配置。

## 启用真实模型评测

工作台默认复用线簿在仓库根目录的 `config.yaml` 和其中选中的模型，无需重新输入 API Key。只有使用不同配置文件时才传 `--config`；若只想浏览、复核或重判、不允许在线开跑，启动时加 `--read-only`。评测只支持已选中且可用的 API Key 连接，不使用订阅登录凭据。

```powershell
uv run --no-sync python -m eval.benchmark.workbench_api --config 'C:\path\to\config.yaml'
```

在「任务库」选题，点「执行评测」。抽屉自动预检，显示模型连接、实际模型和后端代码摘要。确认后点「开始运行」，工作台发送作者原话并打开本次运行的详情。详见[评测工作台使用说明](benchmark/workbench.md)。
