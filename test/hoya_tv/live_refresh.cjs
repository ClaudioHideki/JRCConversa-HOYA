'use strict';
// Execute the real V7 callbacks and snapshot replacement, with a minimal DOM.
const { evaluate: ev, data, document, assert } = require('./dom_vm.cjs');
const sources = names => Object.fromEntries(names.map(name => [name, {
  last_success_at: new Date().toISOString(), ok: true, coverage: { complete: true },
}]));
const snapshot = (version, next) => ({ version, data: next,
  groups: { live: { sources: sources(['agents', 'users', 'queues']) },
    history: { sources: sources(['sessions', 'states']) } },
  stale_after: { live: 15, history: 360 }, intervals: { live: 5, history: 120 },
});
const replace = next => ev(`replaceSnapshot(${JSON.stringify(next)})`);
ev("state.tab='queues';state.queueTeamsExpanded=new Set([0,1]);state.queueExpanded=new Set([0]);state.dark=true;state.tv=true;state.pauseUser='kept-person';pauseMediaEvidence={old:true};");
const teamKeys = JSON.parse(ev('JSON.stringify(expandedIdentities(state.queueTeamsExpanded))'));
const next = structuredClone(data);
next.queues.reverse();
replace(snapshot('one', next));
assert.deepEqual(JSON.parse(ev('JSON.stringify(expandedIdentities(state.queueTeamsExpanded))')).sort(), teamKeys.sort());
assert.equal(ev('state.dark'), true);
assert.equal(ev('state.tv'), true);
assert.equal(ev('state.tab'), 'queues');
assert.equal(ev('state.pauseUser'), 'kept-person');
assert.equal(ev('pauseMediaEvidence===null'), true);
ev('state.campaigns=[];state.queues=[];state.channels=[];state.search="kept search";');
replace(snapshot('two', data));
assert.equal(ev('JSON.stringify(state.campaigns)'), '[]');
assert.equal(ev('JSON.stringify(state.queues)'), '[]');
assert.equal(ev('JSON.stringify(state.channels)'), '[]');
assert.equal(ev('state.search'), 'kept search');
assert.equal(ev('filteredQueues().length'), 0);
assert.equal(ev('filteredAgents().length'), 0);
ev('state.campaigns=null;state.queues=null;state.channels=null;state.search="";state.pauseUser="";');
replace(snapshot('three', data));
const csv = JSON.parse(ev('JSON.stringify(pauseHistoryCSV())'));
assert.equal(csv.rows.length, data.pauseHistory.length);
assert.equal(ev('JSON.stringify(data.sessions)'), JSON.stringify(data.sessions));
const summary = ev('pauseTotals(pauseHistoryRows()).total.seconds');
assert.equal(summary, 20087);
const nodes = document.getElementById('view-queues').innerHTML;
replace(snapshot('three', { ...data, queues: [] }));
assert.equal(document.getElementById('view-queues').innerHTML, nodes);
console.log('Passed: stable teams, filters, empty selection, display modes, cache invalidation, pause total, CSV and unchanged-version rendering.');

// The red warning starts exactly 15 minutes before six hours.
ev("data.meta.captureStartedAt='2026-12-04T14:44:59-03:00';");
assert.equal(ev("journeyTiming({channel:'Voz',journeyStartedAt:'2026-12-04T09:00:00-03:00'}).remaining"), 901);
assert.ok(ev("journeyCell({channel:'Voz',journeyStartedAt:'2026-12-04T09:00:00-03:00'})").includes('journey-normal'));
ev("data.meta.captureStartedAt='2026-12-04T14:45:00-03:00';");
assert.ok(ev("journeyCell({channel:'Voz',journeyStartedAt:'2026-12-04T09:00:00-03:00'})").includes('journey-alert'));
ev("data.meta.captureStartedAt='2026-12-04T15:01:00-03:00';");
assert.ok(ev("journeyCell({channel:'Voz',journeyStartedAt:'2026-12-04T09:00:00-03:00'})").includes('Excedida'));
assert.equal(ev("journeyTiming({channel:'Voz',journeyStartedAt:'2026-12-03T09:00:00-03:00'})"), null);
assert.equal(ev('journeyTiming({})'), null);
ev("state.tab='monitor';renderMonitor();");
assert.equal(document.querySelectorAll('[data-filter-namespace=queue-panel]').length, 0);
assert.equal(document.getElementById('monitor-agent-sort'), null);
assert.equal(document.querySelectorAll('[data-agent-order]').length, 7);
console.log('Passed: six-hour boundary, overdue and missing references, compact queue filters and agent ordering.');

assert.ok(ev("statusCell('LoggedInAndNotACDAvailable','Pausa operacional')").includes('Pausa operacional'));
assert.ok(!ev("statusCell('WaitingForCall','Pausa antiga')").includes('Pausa antiga'));
assert.ok(ev("statusCell('LoggedInAndNotACDAvailable','<script>')").includes('&lt;script&gt;'));
const waitingRow = structuredClone(data.queues[0]);
waitingRow.waiting = 1;
assert.ok(ev(`queueCard(${JSON.stringify(waitingRow)})`).includes('has-waiting alert-pulse'));
waitingRow.waiting = 0;
assert.ok(ev(`queueCard(${JSON.stringify(waitingRow)})`).includes('queue-clear'));
waitingRow.waiting = null;
assert.ok(!ev(`queueCard(${JSON.stringify(waitingRow)})`).includes('queue-clear'));
console.log('Passed: API reason display, escaping, current-state gating and red/green waiting alerts.');
