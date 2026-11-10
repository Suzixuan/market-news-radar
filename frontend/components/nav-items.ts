/** 主导航项（顶部导航与移动端底部导航共用同一份定义）。
 *
 * M8 桌面 News Workspace：总览（工作台）| 新闻流 | 催化 | 异动 | 自选股 | 系统状态。
 * 移动端使用短标签；`/settings` 与旧 `/event/{id}` 仍为兼容路径，不进入导航。
 */
export const NAV_ITEMS = [
  { href: "/", label: "总览", shortLabel: "总览" },
  { href: "/news", label: "新闻流", shortLabel: "新闻" },
  { href: "/events", label: "催化", shortLabel: "催化" },
  { href: "/moves", label: "异动", shortLabel: "异动" },
  { href: "/watchlist", label: "自选股", shortLabel: "自选" },
  { href: "/system", label: "系统状态", shortLabel: "状态" },
] as const;

export function isActivePath(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}
