export type WorkspaceSelection =
  | { kind: "news"; id: string }
  | { kind: "catalyst"; id: string }
  | null;

export type WorkspaceTab = "all" | "catalyst" | "focus" | "related";
export type WorkspaceState = {
  selectedSymbol: string | null;
  selection: WorkspaceSelection;
  tab: WorkspaceTab;
  query: string;
};

export const initialWorkspaceState: WorkspaceState = {
  selectedSymbol: null, selection: null, tab: "all", query: "",
};

export type WorkspaceAction =
  | { type: "symbol"; symbol: string }
  | { type: "news" | "catalyst"; id: string }
  | { type: "clear-symbol" | "clear-detail" }
  | { type: "tab"; tab: WorkspaceTab }
  | { type: "query"; query: string };

export function workspaceReducer(state: WorkspaceState, action: WorkspaceAction): WorkspaceState {
  switch (action.type) {
    case "symbol": {
      const selectedSymbol = state.selectedSymbol === action.symbol ? null : action.symbol;
      return { ...state, selectedSymbol, selection: null, tab: selectedSymbol ? "focus" : "all" };
    }
    case "news":
    case "catalyst":
      return { ...state, selection: { kind: action.type, id: action.id } };
    case "clear-symbol":
      return { ...state, selectedSymbol: null, selection: null, tab: "all" };
    case "clear-detail":
      return { ...state, selection: null };
    case "tab":
      return { ...state, tab: action.tab };
    case "query":
      return { ...state, query: action.query };
  }
}

export const WORKSPACE_CATALYST_LIMIT = 20;

// The API has already applied the B.5 quality gate. Never widen it in the UI.
export function workspaceCatalysts<T extends { symbol_relations: Record<string, string> }>(
  events: readonly T[], selectedSymbol: string | null,
): T[] {
  return events.filter((event) => !selectedSymbol ||
    ["DIRECT", "SYMPATHY"].includes(event.symbol_relations[selectedSymbol]))
    .slice(0, WORKSPACE_CATALYST_LIMIT);
}
