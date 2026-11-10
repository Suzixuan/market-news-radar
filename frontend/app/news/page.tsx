import WorkspaceShell from "@/components/workspace-shell";

/** M8：完整 Newsfeed 入口（与 `/` 共用同一工作台 shell）。 */
export default function News() {
  return <WorkspaceShell mode="news" />;
}
