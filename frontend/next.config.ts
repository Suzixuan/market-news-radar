import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 允许 README 约定的 127.0.0.1 本地开发入口加载 HMR/dev 资源
  // （Next 16 默认阻止跨站 dev 资源请求，见 block-cross-site-dev）
  allowedDevOrigins: ["127.0.0.1"],
  // 禁止 next dev 自动生成 AGENTS.md / CLAUDE.md，保持工作树干净
  agentRules: false,
};

export default nextConfig;
