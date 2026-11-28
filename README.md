# Market News Radar

本地自选股新闻雷达。后端提供行情、新闻和事件 API，前端用于浏览和筛选。支持本地模拟数据、配置新闻源和可选的 AI 判断。

## 本地运行

1. 在 backend 目录创建 Python 虚拟环境并安装 requirements.txt。
2. 以 backend/.env.example 为模板创建本机 backend/.env。仅在本机填写使用中的服务凭据。
3. 在 backend 目录运行 python -m uvicorn app.main:app --host 127.0.0.1 --port 8000。
4. 在 frontend 目录运行 npm ci，再运行 npm run dev。

默认以本机开发为目标。行情采集、模型调用及发送功能由本机配置控制。需要开放给其他设备时，请在应用外配置身份认证和访问控制。

## 检查

后端测试位于 backend/tests。前端检查可在 frontend 运行 npm run lint。
