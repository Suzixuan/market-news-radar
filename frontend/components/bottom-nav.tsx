"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { isActivePath, NAV_ITEMS } from "@/components/nav-items";

/** 移动端底部导航（短标签）；桌面/平板隐藏，改用顶部导航。 */
export default function BottomNav() {
  const pathname = usePathname();
  return (
    <nav className="bottom-nav" aria-label="主导航">
      {NAV_ITEMS.map((item) => {
        const active = isActivePath(pathname, item.href);
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={active ? "nav-item nav-item-active" : "nav-item"}
          >
            <span className="nav-label-full">{item.label}</span>
            <span className="nav-label-short">{item.shortLabel}</span>
          </Link>
        );
      })}
    </nav>
  );
}
