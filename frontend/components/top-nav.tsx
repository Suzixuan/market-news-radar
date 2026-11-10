"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { isActivePath, NAV_ITEMS } from "@/components/nav-items";

/** Desktop / Tablet 顶部导航（长标签）；移动端隐藏，改用底部导航短标签。 */
export default function TopNav() {
  const pathname = usePathname();
  return (
    <nav className="top-nav" aria-label="主导航">
      {NAV_ITEMS.map((item) => {
        const active = isActivePath(pathname, item.href);
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={active ? "top-nav-item top-nav-item-active" : "top-nav-item"}
          >
            <span className="nav-label-full">{item.label}</span>
            <span className="nav-label-short">{item.shortLabel}</span>
          </Link>
        );
      })}
    </nav>
  );
}
