# Frontend — Market News Radar

Next.js + TypeScript（App Router）前端骨架（Phase 0）。

首页请求后端 `GET /api/health`，显示 `Backend Connected` / `Backend Disconnected`；
后端不可用时页面正常渲染，可点「重新检测」。

PowerShell 下的安装、lint、build、启动命令见项目根目录 `README.md`。
后端 API 地址默认 `http://127.0.0.1:8000`，可用 `NEXT_PUBLIC_API_BASE_URL` 覆盖。
