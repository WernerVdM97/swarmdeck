// swarmdeck adapter for pi: session and tool events become `swd emit` calls (see CONVENTIONS.md).
// No content is sent, and nothing here may fail or slow pi.
import { spawn } from "node:child_process";
import { accessSync, constants, statSync } from "node:fs";
import path from "node:path";

// "<pid>:<session id>", inherited by a pi that this one starts
const ENV = "SWD_PI_SESSION";
// One per process, so that in-process sessions find each other
const SHARED = Symbol.for("swarmdeck.pi");
const LIMIT_MS = 5000;
const END_MS = 2000;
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

/** One `swd emit -` at a time, so that events arrive in order. */
function emitter(swd) {
  const queue = [];
  const kept = new Set(); // tool ids whose events must all arrive
  let busy = false;
  let closed = false;
  let current;

  function send(event, limit, hold) {
    return new Promise((resolve) => {
      let timer;
      const done = () => {
        clearTimeout(timer);
        resolve();
      };
      try {
        const child = spawn(swd, ["emit", "-"], { stdio: ["pipe", "ignore", "ignore"] });
        current = child;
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
  }

  function pump() {
    if (busy || !queue.length) return;
    busy = true;
    send(queue.shift(), LIMIT_MS, false).then(() => {
      busy = false;
      pump();
    });
  }

  return {
    push(event) {
      if (closed) return;
      if (event.event === "tool_end" && !kept.has(event.tool_id)) {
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
      if (current && current.exitCode === null) current.kill("SIGKILL");
      return send(event, END_MS, true);
    },
  };
}

export default function swarmdeck(pi) {
  const state = shared();
  const tools = new Map(); // pi's call id -> {tool, tool_id}, of the calls in flight
  let calls = 0;
  let out; // unset without swd: then nothing happens
  let base;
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

  function emit(ctx, event, extra) {
    if (!out) return;
    const label = ctx.sessionManager.getSessionName();
    out.push({ ...base, event, ts: Date.now() / 1000, ...(label ? { label } : {}), ...extra });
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
    emit(ctx, "spawn");
  });

  on("session_shutdown", (event, ctx) => {
    if (event.reason === "reload" || !base) return undefined;
    if (state.owner === base.id) {
      state.owner = undefined;
      if (state.original === undefined) delete process.env[ENV];
      else process.env[ENV] = state.original;
    }
    return out?.end({ ...base, event: "end", ts: Date.now() / 1000 });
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
    emit(ctx, "tool_start", last);
  });
}
