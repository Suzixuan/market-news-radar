import type { QuoteRow, WatchlistGroupData } from "@/lib/api";

export type QuoteGroup = WatchlistGroupData & { rows: QuoteRow[] };

/**
 * 只按后端 `config/watchlist.yaml` 的分组组织行情；缺失配置时退回单一列表，
 * 未知 symbol 进入“其他”，绝不在前端猜行业。
 */
export function groupQuoteRows(rows: QuoteRow[], groups: WatchlistGroupData[]): QuoteGroup[] {
  if (groups.length === 0) {
    return rows.length > 0 ? [{ id: "all", label: "全部", symbols: [], rows }] : [];
  }

  const bySymbol = new Map(rows.map((row) => [row.symbol.trim().toUpperCase(), row]));
  const claimed = new Set<string>();
  const result = groups
    .map((group) => {
      const groupRows = group.symbols.flatMap((raw) => {
        const symbol = raw.trim().toUpperCase();
        const row = bySymbol.get(symbol);
        if (!row || claimed.has(symbol)) return [];
        claimed.add(symbol);
        return [row];
      });
      return { ...group, rows: groupRows };
    })
    .filter((group) => group.rows.length > 0);

  const ungrouped = rows.filter((row) => !claimed.has(row.symbol.trim().toUpperCase()));
  if (ungrouped.length > 0) {
    result.push({ id: "other", label: "其他", symbols: [], rows: ungrouped });
  }
  return result;
}
