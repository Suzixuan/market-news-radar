"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import StatusPill from "@/components/status-pill";
import TopNav from "@/components/top-nav";

/** 桌面/平板 sticky 顶部导航；移动端只保留品牌与状态点。
 *
 * M8：工作台路由（`/`、`/news`）使用更宽的内容上限，Header 同步放宽以保持与三栏对齐。
 */
export default function AppHeader() {
  const pathname = usePathname();
  const wide = pathname === "/" || pathname === "/news";
  return (
    <header className="app-header">
      <div className={wide ? "app-header-inner app-header-inner-wide" : "app-header-inner"}>
        <Link className="brand" href="/">
          Market News Radar
        </Link>
        <TopNav />
        <StatusPill />
      </div>
    </header>
  );
}
