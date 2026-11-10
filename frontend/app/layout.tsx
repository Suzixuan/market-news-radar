import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";

import AppHeader from "@/components/app-header";
import AppMain from "@/components/app-main";
import BottomNav from "@/components/bottom-nav";
import { MarketFeedProvider } from "@/lib/use-market-feed";

import "./globals.css";

export const metadata: Metadata = {
  title: "Market News Radar",
  description: "自选股即时新闻与异动解释系统",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#0b1220",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>
        <a className="skip-link" href="#main">
          跳到主要内容
        </a>
        <MarketFeedProvider>
          <AppHeader />
          <AppMain>{children}</AppMain>
          <BottomNav />
        </MarketFeedProvider>
      </body>
    </html>
  );
}
