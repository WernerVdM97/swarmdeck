// Regenerates sample_records.json from the picker's sample agents (SWD.AG) as swd records:
//   node sample_records.gen.js <picker dir> > sample_records.json
// The header facts (limits, usage, estimator, headless) are copied from head.js constants,
// which the picker does not export. The fixed clock is 14:32 SAST (12:32 UTC) on 08 Dec 2026.
// Detail fields: model, effort, context (%), mcp, tokens_in/out (numbers), next, milestones
// [{label, done}] (the current step is the first not done), loop_text, drift_text, tool and
// tool_since on the record; jira and pr in facts.git; cache hit in facts.cache.
const fs = require('fs'), vm = require('vm'), path = require('path');
const dir = process.argv[2];
const sb = { console }; sb.window = sb;
vm.createContext(sb);
['engine.js', 'app.js'].forEach(f => vm.runInContext(fs.readFileSync(path.join(dir, f), 'utf8'), sb));
const X = sb.SWD;
// Sub-agents list in urgency order (swarmdeck.state.URGENCY), ties in data order, as swd does.
const URGENCY = ['waiting', 'error', 'done', 'quiet', 'running', 'spawned', 'idle'];
X.AG.forEach(a => { if (a.subs) a.subs.sort((p, q) => URGENCY.indexOf(p.st) - URGENCY.indexOf(q.st)); });
const NOW = 1796733120;
const slug = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
const records = [], cache = {}, git = {};
const tokens = t => parseInt(t, 10) * 1000;
X.AG.forEach((a, i) => {
  const id = slug(a.wt || a.title), pane = '%' + (i + 1);
  const r = { id, state: a.st, ts: NOW - a.age, state_since: NOW - a.age, pane, window: String(a.win), cwd: a.dir.replace('~', '/home/user'), repo: a.repo, label: a.title };
  if (a.br) r.branch = a.br;
  if (a.wt) r.worktree = a.wt;
  if (a.m) r.progress = a.m.join('/');
  if (a.e != null) r.estimate = a.e;
  if (a.loop) r.loop = a.loop;
  if (a.drift) r.drift = a.drift;
  if (a.why) r.why = a.why;
  Object.assign(r, { model: a.model, effort: a.effort, context: a.ctx, mcp: a.mcp, tokens_in: tokens(a.tin), tokens_out: tokens(a.tout) });
  if (a.next) r.next = a.next;
  if (a.ms && a.ms.length) r.milestones = a.ms.map(([label, s]) => ({ label, done: s === 1 }));
  if (a.loopTxt) r.loop_text = a.loopTxt;
  if (a.driftTxt) r.drift_text = a.driftTxt;
  if (a.tool) { r.tool = a.tool[0]; r.tool_since = NOW - a.tool[1]; }
  if (a.jira || a.pr) git[id] = { jira: a.jira, pr: a.pr };
  records.push(r);
  cache[id] = { hit: a.cache.hit, expires: a.cache.left ? NOW + a.cache.left : 0 };
  (a.subs || []).forEach((s, j) => records.push({ id: id + '-sub' + (j + 1), parent: id, state: s.st, ts: NOW - s.age, state_since: NOW - s.age, agent_type: s.type, label: s.desc }));
});
[['pulse', 'inbox-triage', 'running', 30], ['pi -p', 'summarise PR', 'done', 300]].forEach(([src, label, st, age], i) =>
  records.push({ id: 'headless-' + (i + 1), state: st, ts: NOW - age, state_since: NOW - age, headless: true, source: src, label }));
const out = {
  now: NOW,
  selected: slug(X.AG[2].wt),
  records,
  facts: {
    clock: '14:32',
    limits: { h5: { pct: 42, reset: '2.1h' }, wk: { pct: 18, reset: '4d' } },
    usage_7d: [2.1, 3.4, 0.8, 1.9, 4.4, 2.8, 3.12],
    estimator: { month: 0.22, today: 0.01, cap: 0.05 },
    toggles: { est: true, bell: true },
    git,
    cache,
  },
};
console.log(JSON.stringify(out, null, 2));
