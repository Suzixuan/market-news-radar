"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { translateNewsTitles, type NewsTranslationResponse } from "@/lib/api";

const BATCH_SIZE = 50;
const RETRY_DELAY_MS = 15_000;

export function useNewsTranslations(titles: string[]) {
  const stableKey = titles.filter(Boolean).join("\u0000");
  const stableTitles = useMemo(
    () => Array.from(new Set(stableKey.split("\u0000").filter(Boolean))),
    [stableKey],
  );
  const [translations, setTranslations] = useState<Record<string, string>>({});
  const [status, setStatus] = useState<NewsTranslationResponse["status"] | "loading">("loading");
  const [retryTick, setRetryTick] = useState(0);
  const completedTitlesRef = useRef(new Set<string>());

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    async function load() {
      const pending = stableTitles.filter((title) => !completedTitlesRef.current.has(title));
      if (pending.length === 0) {
        setStatus("ok");
        return;
      }
      setStatus("loading");
      let finalStatus: NewsTranslationResponse["status"] = "ok";
      try {
        for (let start = 0; start < pending.length; start += BATCH_SIZE) {
          const batch = pending.slice(start, start + BATCH_SIZE);
          const result = await translateNewsTitles(batch, controller.signal);
          if (result.status !== "ok") finalStatus = result.status;
          const completed: string[] = [];
          const batchTranslations: Record<string, string> = {};
          batch.forEach((title, index) => {
            const translated = result.translations[index]?.trim();
            if (translated) {
              completed.push(title);
              if (translated !== title) batchTranslations[title] = translated;
            }
          });
          for (const title of completed) completedTitlesRef.current.add(title);
          if (active && Object.keys(batchTranslations).length > 0) {
            // 每批立即上屏；新闻列表更新时不丢掉已经完成的翻译。
            setTranslations((current) => ({ ...current, ...batchTranslations }));
          }
          if (result.status !== "ok") break;
        }
        if (active) {
          setStatus(finalStatus);
          if (finalStatus === "degraded") {
            retryTimer = setTimeout(() => setRetryTick((tick) => tick + 1), RETRY_DELAY_MS);
          }
        }
      } catch {
        if (active) {
          setStatus("degraded");
          retryTimer = setTimeout(() => setRetryTick((tick) => tick + 1), RETRY_DELAY_MS);
        }
      }
    }

    void load();
    return () => {
      active = false;
      controller.abort();
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [retryTick, stableTitles]);

  return { translations, status };
}
