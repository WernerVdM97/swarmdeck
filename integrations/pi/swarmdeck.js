// swarmdeck adapter for pi: session and tool events become `swd emit` calls (see CONVENTIONS.md).
// No content is sent, only counters, model names and the session file's path, and nothing here may
// fail or slow pi.
import { spawn } from "node:child_process";
import { accessSync, constants, readFileSync, statSync } from "node:fs";
import path from "node:path";

// "<pid>:<session id>", inherited by a pi that this one starts
const ENV = "SWD_PI_SESSION";
// One per process, so that in-process sessions find each other
const SHARED = Symbol.for("swarmdeck.pi");
const LIMIT_MS = 5000;
const END_MS = 2000;
// The custom entry of a session that books its own spend
const MARK = "swarmdeck";
// The events that always carry the totals; tool_end does when they changed
const WITH_TOTALS = new Set(["spawn", "prompt", "done", "error", "interrupt", "end"]);
// The events that name the session file, for swd's estimator
const WITH_FILE = new Set(["spawn", "prompt"]);
const KINDS = { confirm: "permission", select: "question", input: "input", editor: "input", custom: "question" };

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
}

function shared() {
  if (!globalThis[SHARED]) {
    const value = process.env[ENV];
    const m = /^(\d+):(.+)$/.exec(value || "");
    const pid = m && Number(m[1]);
    globalThis[SHARED] = {
      original: value,
      parent: pid && pid !== process.pid && alive(pid) ? m[2] : undefined,
      owner: undefined, // the session the environment variable names
    };
  }
  return globalThis[SHARED];
}

function findSwd() {
  for (const dir of (process.env.PATH || "").split(path.delimiter)) {
    if (!path.isAbsolute(dir)) continue;
    const file = path.join(dir, "swd");
    try {
      accessSync(file, constants.X_OK);
      if (statSync(file).isFile()) return file;
    } catch {
      // not here
    }
  }
  return undefined;
}

/** A model as `swd stats` names it: without the provider, a Claude one by its family. */
function modelName(id) {
  if (typeof id !== "string" || !id) return undefined;
  const name = id.slice(id.lastIndexOf("/") + 1);
  return /opus|sonnet|haiku/.exec(name.toLowerCase())?.[0] ?? name;
}

const num = (v) => (Number.isFinite(v) && v > 0 ? v : 0);
const counters = (u, cost) => [num(u.input), num(u.output), num(u.cacheRead), num(u.cacheWrite), num(cost)];

const marks = (entry, session) =>
  entry.type === "custom" && entry.customType === MARK && entry.data?.session === session;

function booksItself(file) {
  try {
    const [head, ...lines] = readFileSync(file, "utf8").split("\n");
    const { id } = JSON.parse(head);
    return lines.some((line) => line.includes(`"${MARK}"`) && marks(JSON.parse(line), id));
  } catch {
    // unreadable, or gone (pi-subagents deletes old forks): counting it here could count it twice
    return true;
  }
}

const list = (v) => (Array.isArray(v) ? v : []);

/** A tool result's usage, without the background runs that book themselves. */
function toolUsage(message) {
  const total = counters(message.usage, message.usage.cost?.total);
  for (const done of list(message.details?.completions)) {
    for (const run of list(done?.results)) {
      if (!run?.usage || typeof run.sessionFile !== "string" || !booksItself(run.sessionFile)) continue;
      counters(run.usage, run.usage.cost).forEach((v, i) => {
        total[i] = total[i] - v > 1e-9 ? total[i] - v : 0;
      });
    }
  }
  return total;
}

/**
 * What the session has spent, added up over the entries pi's footer adds up. Every entry is
 * read once: all of them at the start, then those between the leaf and the last one read.
 */
function counter(sm, session) {
  const seen = new Set();
  const total = [0, 0, 0, 0, 0];
  let model; // of the last answer
  let other; // of the last `usage` entry: a side call, named only when no model is known
  let marked = false;
  let sent;

  function count(entry) {
    seen.add(entry.id);
    if (marks(entry, session)) marked = true;
    const message = entry.type === "message" ? entry.message : undefined;
    let usage;
    let by;
    if (message?.role === "assistant") [usage, by] = [message.usage, message.model];
    else if (message?.role === "toolResult") usage = message.usage;
    else if (entry.type === "usage") {
      usage = entry.usage;
      other = entry.model ?? other;
    } else if (entry.type === "compaction" || entry.type === "branch_summary") usage = entry.usage;
    if (!usage) return;
    const add = message?.role === "toolResult" ? toolUsage(message) : counters(usage, usage.cost?.total);
    add.forEach((v, i) => (total[i] += v));
    model = by ?? model;
  }

  function sync(sm) {
    const fresh = [];
    for (let e = sm.getEntry(sm.getLeafId()); e && !seen.has(e.id); e = sm.getEntry(e.parentId)) fresh.push(e);
    fresh.reverse().forEach(count);
  }

  sm.getEntries().forEach(count);
  sent = total.join();

  return {
    marked,
    sync,
    /** The fields of an event; `current` names the model picked, for when nothing was spent. */
    fields(sm, current) {
      sync(sm);
      const key = total.join();
      const changed = key !== sent;
      sent = key;
      const [tokens_in, tokens_out, cache_read, cache_write, usd] = total;
      const name = modelName((changed && model) || current || model || other);
      return {
        changed,
        totals: {
          tokens_in,
          tokens_out,
          cache_read,
          cache_write,
          ...(usd ? { usd } : {}), // no price, no cost
          ...(name ? { model: name } : {}),
        },
      };
    },
  };
}

/** One `swd emit -` at a time, so that events arrive in order. */
function emitter(swd) {
  const queue = [];
  const kept = new Set(); // tool ids whose events must all arrive
  let busy = false;
  let closed = false;
  let flight; // the send in progress

  function send(event, limit, hold) {
    let child;
    const sent = new Promise((resolve) => {
      let timer;
      const done = () => {
        clearTimeout(timer);
        resolve();
      };
      try {
        child = spawn(swd, ["emit", "-"], { stdio: ["pipe", "ignore", "ignore"] });
        child.on("error", done);
        child.on("close", done);
        child.stdin.on("error", () => {});
        child.stdin.end(JSON.stringify(event));
        timer = setTimeout(() => {
          child.kill("SIGKILL");
          done();
        }, limit);
        if (!hold) {
          child.unref();
          timer.unref();
        }
      } catch {
        done();
      }
    });
    return { sent, kill: () => child?.kill("SIGKILL") };
  }

  function pump() {
    if (busy || !queue.length) return;
    busy = true;
    flight = send(queue.shift(), LIMIT_MS, false);
    flight.sent.then(() => {
      busy = false;
      flight = undefined;
      pump();
    });
  }

  /** Resolves with `promise` or after `ms`, and holds pi until then. */
  function within(promise, ms) {
    let timer;
    const late = new Promise((resolve) => (timer = setTimeout(resolve, ms)));
    return Promise.race([promise, late]).finally(() => clearTimeout(timer));
  }

  /**
   * Sends `event` once `earlier` is stored. A kill could leave it half booked, so it is only
   * killed at END_MS; `event` goes beside it after half that time.
   */
  async function quit(earlier, event) {
    const until = Date.now() + END_MS;
    if (earlier) await within(earlier.sent, END_MS / 2);
    await send(event, until - Date.now(), true).sent;
    if (!earlier) return;
    await within(earlier.sent, until - Date.now());
    earlier.kill();
  }

  return {
    push(event) {
      if (closed) return;
      // one with totals is sent
      if (event.event === "tool_end" && !kept.has(event.tool_id) && event.tokens_in === undefined) {
        const i = queue.findIndex((e) => e.event === "tool_start" && e.tool_id === event.tool_id);
        if (i >= 0) {
          queue.splice(i, 1);
          return;
        }
      }
      queue.push(event);
      pump();
    },
    keep(id) {
      kept.add(id);
    },
    /** Drops what is queued and resolves when `event` is stored, or after END_MS. */
    end(event) {
      if (closed) return undefined;
      closed = true;
      queue.length = 0;
      return quit(flight, event);
    },
  };
}

export default function swarmdeck(pi) {
  const state = shared();
  const tools = new Map(); // pi's call id -> {tool, tool_id}, of the calls in flight
  let calls = 0;
  let out; // unset without swd: then nothing happens
  let base;
  let spend; // unset when the entries cannot be read
  let running = false;
  let stopReason;
  let prompt; // {id, custom} of the dialog we sent a `wait` for, the id made up
  let prompts = 0;

  const on = (name, fn) => pi.on(name, (event, ctx) => {
    try {
      return fn(event, ctx);
    } catch {
      return undefined;
    }
  });

  function totals(ctx, event) {
    if (!WITH_TOTALS.has(event) && event !== "tool_end") return {};
    try {
      const { changed, totals } = spend.fields(ctx.sessionManager, ctx.model?.id);
      return changed || event !== "tool_end" ? totals : {};
    } catch {
      return {};
    }
  }

  function emit(ctx, event, extra) {
    if (!out) return;
    const label = ctx.sessionManager.getSessionName();
    const transcript = WITH_FILE.has(event) ? ctx.sessionManager.getSessionFile() : undefined;
    out.push({
      ...base,
      event,
      ts: Date.now() / 1000,
      ...(label ? { label } : {}),
      ...(transcript ? { transcript } : {}),
      ...totals(ctx, event),
      ...extra,
    });
  }

  function endWait(ctx) {
    const { id } = prompt;
    prompt = undefined;
    emit(ctx, "tool_end", { tool_id: id });
  }

  function usage(ctx) {
    const percent = ctx.getContextUsage?.()?.percent;
    return typeof percent === "number" ? { context: Math.round(percent * 10) / 10 } : {};
  }

  on("session_start", (_event, ctx) => {
    const swd = findSwd();
    if (!swd) return;
    const id = ctx.sessionManager.getSessionId();
    const tui = ctx.mode === "tui";
    const pane = tui ? process.env.TMUX_PANE : undefined;
    if (!state.owner || state.owner === id) {
      state.owner = id;
      process.env[ENV] = `${process.pid}:${id}`;
    }
    const parent = tui ? undefined : state.parent ?? (state.owner === id ? undefined : state.owner);
    base = {
      id,
      source: "pi",
      pid: process.pid,
      cwd: ctx.cwd,
      ...(pane ? { pane } : {}),
      ...(tui ? {} : { headless: true }),
      ...(parent ? { parent } : {}),
    };
    out = emitter(swd);
    try {
      spend = counter(ctx.sessionManager, id);
    } catch {
      spend = undefined;
    }
    emit(ctx, "spawn");
    // tells a parent that waits for this run not to count it again
    if (!tui && (parent || state.original) && spend && !spend.marked) pi.appendEntry(MARK, { session: id });
  });

  // what is on the branch being left
  on("session_before_tree", (_event, ctx) => {
    spend?.sync(ctx.sessionManager);
  });

  on("session_shutdown", (event, ctx) => {
    if (event.reason === "reload" || !base) return undefined;
    if (state.owner === base.id) {
      state.owner = undefined;
      if (state.original === undefined) delete process.env[ENV];
      else process.env[ENV] = state.original;
    }
    return out?.end({ ...base, event: "end", ts: Date.now() / 1000, ...totals(ctx, "end") });
  });

  on("agent_start", (_event, ctx) => {
    if (running) return; // a retry or a queued message: the same run
    running = true;
    stopReason = undefined;
    emit(ctx, "prompt", usage(ctx));
  });

  on("message_end", (event) => {
    if (event.message.role === "assistant") stopReason = event.message.stopReason;
  });

  on("agent_settled", (event, ctx) => {
    if (!running) return;
    running = false;
    prompt = undefined;
    tools.clear();
    if (event.aborted) emit(ctx, "interrupt");
    else if (stopReason === "error") emit(ctx, "error");
    else emit(ctx, "done", usage(ctx));
  });

  on("tool_execution_start", (event, ctx) => {
    if (event.parentToolCallId) return;
    // A provider may use an id again, and swarmdeck remembers ended ones, also over a reload
    const call = { tool: event.toolName, tool_id: `call-${Date.now()}-${++calls}` };
    tools.set(event.toolCallId, call);
    emit(ctx, "tool_start", call);
  });

  on("tool_execution_end", (event, ctx) => {
    if (event.parentToolCallId) return;
    const tool_id = tools.get(event.toolCallId)?.tool_id ?? event.toolCallId;
    tools.delete(event.toolCallId);
    // a panel opened while the tool ran, and left open
    if (prompt?.custom && !tools.size) endWait(ctx);
    emit(ctx, "tool_end", { tool: event.toolName, tool_id });
  });

  on("session_before_compact", (_event, ctx) => emit(ctx, "compact"));
  on("session_compact", (_event, ctx) => emit(ctx, "compact_end"));
  on("session_compact_failed", (_event, ctx) => emit(ctx, "compact_end"));

  on("ui_prompt_start", (event, ctx) => {
    const kind = KINDS[event.kind];
    // Outside a run it is a dialog the user opened. A custom one with no tool in flight is a panel,
    // which may stay open all session
    if (!running || !kind || (event.kind === "custom" && !tools.size)) return;
    // An id of its own: a parallel tool ending must not resume the agent
    prompt = { id: `ui-${Date.now()}-${++prompts}`, custom: event.kind === "custom" };
    emit(ctx, "wait", { tool_id: prompt.id, kind });
  });

  on("ui_prompt_end", (_event, ctx) => {
    if (!prompt) return;
    endWait(ctx);
    const last = [...tools.values()].pop();
    if (!last) return;
    // shows the tool again; its end must not cancel against this start
    out?.keep(last.tool_id);
    emit(ctx, "tool_start", { ...last, again: true });
  });
}
