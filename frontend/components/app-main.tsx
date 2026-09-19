"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

/**
 * 主内容容器：默认沿用 V1 的 1360px 上限；
 * M8 工作台（`/` 与 `/news`）使用更宽上限，满足“1280px 及以上近全宽三栏”。
 */
export default function AppMain({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const wide = pathname === "/" || pathname === "/news";
  return (
    <main id="main" className={wide ? "app-main app-main-wide" : "app-main"}>
      {children}
    </main>
  );
}
