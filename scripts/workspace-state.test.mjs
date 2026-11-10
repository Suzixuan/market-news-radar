import test from 'node:test';
import assert from 'node:assert/strict';
import { initialWorkspaceState, workspaceReducer as reduce, workspaceCatalysts } from '../frontend/lib/workspace-state.ts';

test('stock -> news -> catalyst -> close preserves the stock filter', () => {
  let state = reduce(initialWorkspaceState, {type:'symbol', symbol:'NVDA'});
  assert.equal(state.tab, 'focus');
  state = reduce(state, {type:'news', id:'news-1'});
  state = reduce(state, {type:'catalyst', id:'event-1'});
  assert.deepEqual(state.selection, {kind:'catalyst', id:'event-1'});
  state = reduce(state, {type:'clear-detail'});
  assert.equal(state.selectedSymbol, 'NVDA');
  assert.equal(state.selection, null);
});

test('switching stocks clears the previous detail; toggling or clearing restores all', () => {
  let state = reduce(initialWorkspaceState, {type:'symbol', symbol:'NVDA'});
  state = reduce(state, {type:'news', id:'old-news'});
  state = reduce(state, {type:'symbol', symbol:'INTC'});
  assert.equal(state.selectedSymbol, 'INTC');
  assert.equal(state.selection, null);
  assert.equal(state.tab, 'focus');
  assert.deepEqual(reduce(state, {type:'symbol', symbol:'INTC'}), initialWorkspaceState);
  assert.deepEqual(reduce(state, {type:'clear-symbol'}), initialWorkspaceState);
});

test('search and tab changes do not erase the explicit detail or ticker', () => {
  let state = reduce(initialWorkspaceState, {type:'symbol', symbol:'NVDA'});
  state = reduce(state, {type:'news', id:'n'});
  state = reduce(state, {type:'tab', tab:'related'});
  state = reduce(state, {type:'query', query:'earnings'});
  assert.equal(state.selectedSymbol, 'NVDA');
  assert.deepEqual(state.selection, {kind:'news', id:'n'});
  assert.equal(state.query, 'earnings');
});

test('catalysts obey per-ticker evidence, maintain API order and never fill empty rows', () => {
  const events = ['DIRECT','UNRELATED','SYMPATHY','MARKET_CONTEXT'].map((relation, id) => ({id, symbol_relations:{NVDA:relation}}));
  assert.deepEqual(workspaceCatalysts(events, 'NVDA').map(e=>e.id), [0,2]);
  assert.deepEqual(workspaceCatalysts(events, 'INTC'), []);
  assert.deepEqual(workspaceCatalysts([], null), []);
  assert.equal(workspaceCatalysts(events, null).length, 4);
  assert.equal(workspaceCatalysts(Array(25).fill(events[0]), null).length, 20);
});
