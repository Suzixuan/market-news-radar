"use client";

import type { ReactNode } from "react";

export function EmptyState(props: { text: string; children?: ReactNode }) {
  return (
    <div className="empty-state" role="status">
      <p>{props.text}</p>
      {props.children}
    </div>
  );
}

/** 紧凑错误提示（不使用开发期大卡片；细节留在系统状态页）。 */
export function InlineError(props: { text: string; onRetry?: () => void }) {
  return (
    <div className="inline-error" role="alert">
      <span className="dot dot-bad" aria-hidden="true" />
      <span className="inline-error-text">{props.text}</span>
      {props.onRetry ? (
        <button type="button" className="text-btn" onClick={props.onRetry}>
          重试
        </button>
      ) : null}
    </div>
  );
}
