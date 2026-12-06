# Human Agent Web (`web/`)

基于 **React 19 + TypeScript + Vite + Tailwind CSS v4 + Radix Primitives + React Flow (`@xyflow/react`)** 构建的新一代前端工作台，专注于 **「主对话工作台 + 神经元网络透视」**。

## 启动方式

1. **启动后端神经总线服务**（在仓库根目录，默认监听 `127.0.0.1:8765`）：

   ```bash
   .venv/bin/python run.py
   ```

2. **启动前端工作台**（新开终端）：

   ```bash
   npm --prefix web run dev
   ```

   打开 `http://127.0.0.1:5173`。`vite.config.ts` 已内置 `/api` 同源代理转发至 `http://127.0.0.1:8765`（可通过环境变量 `HUMAN_AGENT_API` 覆盖目标后端地址）。

## 快捷键

- `⌘1` / `Ctrl+1`：切换至 **对话工作台**
- `⌘2` / `Ctrl+2`：切换至 **神经元与突触网络专页**
- `⌘K` / `Ctrl+K`：打开全局命令与神经元快速检索面板
- `⌘B` / `Ctrl+B`：收起 / 展开左侧导航与会话栏
- `⌘I` / `Ctrl+I`：收起 / 展开右侧本轮神经元脉冲侧栏
- `⇧⌘N` / `Ctrl+Shift+N`：新建干净对话视图
