"use client";

import { useNewsTranslations } from "@/lib/use-news-translations";

export default function CatalystHeadline({ title }: { title: string }) {
  const { translations } = useNewsTranslations([title]);
  const translated = translations[title];
  return (
    <span className="catalyst-bilingual">
      <span className="catalyst-title-primary">{translated || title}</span>
      {translated ? <small className="catalyst-title-original" lang="en">{title}</small> : null}
    </span>
  );
}
