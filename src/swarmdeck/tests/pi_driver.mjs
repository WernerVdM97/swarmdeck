// Stands in for pi in test_hook_pi.py: one JSON command per line on stdin, one reply per line.
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { createInterface } from "node:readline";

// count the adapter's children, to know when its queue has drained
let open = 0;
let idle = [];
const spawn = childProcess.spawn;
childProcess.spawn = (...args) => {
  const child = spawn(...args);
  open++;
  child.on("close", () => {
    open--;
    // the next one is spawned from a later tick
    setImmediate(() => setImmediate(() => {
      if (!open) idle.splice(0).forEach((resolve) => resolve());
    }));
  });
  return child;
};
syncBuiltinESMExports();

const { default: extension } = await import(process.argv[2]);
const instances = new Map();
let appended = []; // what the adapter added to the session
const drain = () => new Promise((resolve) => (open ? idle.push(resolve) : resolve()));

function context(c) {
  return {
    mode: c.mode,
    hasUI: c.hasUI,
    cwd: c.cwd,
    model: c.model ? { id: c.model } : undefined,
    sessionManager: {
      getSessionId: () => c.sessionId,
      getSessionName: () => c.name,
      getSessionFile: () => c.sessionFile,
      // the recorded entries of the session, the last one being the leaf unless `leaf` says so
      getEntries: () => [...(c.entries ?? [])],
      getLeafId: () => (c.leaf !== undefined ? c.leaf : c.entries?.at(-1)?.id ?? null),
      getEntry: (id) => c.entries?.find((e) => e.id === id),
    },
    getContextUsage: () => c.usage,
  };
}

// keeps the process alive while the adapter's children are unreferenced
const alive = setInterval(() => {}, 1000);

for await (const line of createInterface({ input: process.stdin })) {
  const cmd = JSON.parse(line);
  const reply = {};
  const started = Date.now();
  try {
    if (cmd.op === "load") {
      const handlers = new Map();
      instances.set(cmd.i, handlers);
      extension({
        on: (name, fn) => handlers.set(name, fn),
        appendEntry: (customType, data) => appended.push({ type: "custom", customType, data }),
      });
    } else if (cmd.op === "fire") {
      const fn = instances.get(cmd.i).get(cmd.event.type);
      const returned = fn?.(cmd.event, context(cmd.ctx));
      reply.awaited = returned !== undefined;
      await returned;
    }
    reply.ms = Date.now() - started;
    if (cmd.drain) await drain();
  } catch (e) {
    reply.thrown = String(e);
  }
  reply.env = process.env.SWD_PI_SESSION;
  reply.appended = appended.splice(0);
  process.stdout.write(JSON.stringify(reply) + "\n");
}
clearInterval(alive);
