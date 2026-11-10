import WorkspaceShell from "@/components/workspace-shell";

/** M8：默认首页为桌面 News Workspace（左自选股 / 中真实新闻流 / 右详情）。 */
export default function Home() {
  return <WorkspaceShell mode="overview" />;
}
