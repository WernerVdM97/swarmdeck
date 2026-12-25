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
// A `custom` prompt is left out on purpose: a side panel holds one open for the whole session
const KINDS = { confirm: "permission", select: "question", input: "input", editor: "input" };
// rpiv-ask-user-question. Read from its tool call: with such a panel open pi reports no prompt
const ASK_TOOL = "ask_user_question";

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
      if (event.event === "wait") kept.add(event.tool_id);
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
  const tools = new Map(); // id -> name, of the calls in flight
  let out; // unset without swd: then nothing happens
  let base;
  let running = false;
  let stopReason;
  let prompt; // the made-up id of the dialog we sent a `wait` for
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

  /** Waits on the newest questionnaire still open; false when there is none. */
  function ask(ctx) {
    const open = ctx.hasUI && [...tools].reverse().find(([, name]) => name === ASK_TOOL);
    if (open) emit(ctx, "wait", { tool: ASK_TOOL, tool_id: open[0], kind: "question" });
    return Boolean(open);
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
    const call = { tool: event.toolName, tool_id: event.toolCallId };
    tools.set(call.tool_id, call.tool);
    emit(ctx, "tool_start", call);
    if (call.tool === ASK_TOOL) ask(ctx);
  });

  on("tool_execution_end", (event, ctx) => {
    if (event.parentToolCallId) return;
    tools.delete(event.toolCallId);
    emit(ctx, "tool_end", { tool: event.toolName, tool_id: event.toolCallId });
    // another one may be open still; under a dialog this waits for its end
    if (event.toolName === ASK_TOOL && !prompt) ask(ctx);
  });

  on("session_before_compact", (_event, ctx) => emit(ctx, "compact"));
  on("session_compact", (_event, ctx) => emit(ctx, "compact_end"));
  on("session_compact_failed", (_event, ctx) => emit(ctx, "compact_end"));

  on("ui_prompt_start", (event, ctx) => {
    const kind = KINDS[event.kind];
    // Outside a run it is a dialog the user opened
    if (!running || !kind) return;
    // An id of its own: a parallel tool ending must not resume the agent
    prompt = `ui-${Date.now()}-${++prompts}`;
    emit(ctx, "wait", { tool_id: prompt, kind });
  });

  on("ui_prompt_end", (_event, ctx) => {
    if (!prompt) return;
    const id = prompt;
    prompt = undefined;
    // e.g. a permission gate in front of the questionnaire
    if (ask(ctx)) return;
    emit(ctx, "tool_end", { tool_id: id });
    const last = [...tools].pop();
    if (!last) return;
    // shows the tool again; its end must not cancel against this start
    out?.keep(last[0]);
    emit(ctx, "tool_start", { tool: last[1], tool_id: last[0] });
  });
}
