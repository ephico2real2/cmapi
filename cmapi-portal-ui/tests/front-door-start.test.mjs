// How the front door's browser test starts nginx (front-door-start.mjs, #1021). Real servers on 127.0.0.1 stand in for what
// answers on the port, and a stand-in nginx child gives the stderr lines and the exit that nginx gives. Run by npm test.
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { frontDoorHealth, startFrontDoor } from "./front-door-start.mjs";

// What the servers on the port answer to GET /healthz.
const NGINX = (res) => { res.writeHead(200, { server: "nginx", "content-type": "text/plain" }); res.end("ok\n"); };
const FASTAPI = (res) => { res.writeHead(404, { server: "uvicorn", "content-type": "application/json" }); res.end('{"detail":"Not Found"}'); };

/** A server on 127.0.0.1 whose answer can change while it runs. */
async function serve(answer) {
  const s = { answer };
  s.server = createServer((_req, res) => s.answer(res));
  s.port = await new Promise((resolve) => s.server.listen(0, "127.0.0.1", () => resolve(s.server.address().port)));
  s.close = () => { s.server.closeAllConnections(); s.server.close(); };
  return s;
}

/**
 * A stand-in for the nginx child: "worker" logs nginx's worker start, as nginx does once its listening sockets are open;
 * "taken" gives up on the port as nginx does after its five tries; "killed" stops on a signal before it answers.
 */
function child(kind) {
  const c = Object.assign(new EventEmitter(), { stderr: new EventEmitter(), exitCode: null, signalCode: null });
  const stop = (code, signal) => { Object.assign(c, { exitCode: code, signalCode: signal }); c.emit("exit", code, signal); c.emit("close", code, signal); };
  if (kind === "worker") setImmediate(() => c.stderr.emit("data", "[notice] 1#1: start worker processes\n[notice] 1#1: start worker process 42\n"));
  if (kind === "taken") setTimeout(() => {
    c.stderr.emit("data", "[emerg] 1#1: bind() to 127.0.0.1:1 failed (98: Address in use)\n[emerg] 1#1: still could ");
    c.stderr.emit("data", "not bind()\n");
    stop(1, null);
  }, 400);
  if (kind === "killed") setTimeout(() => stop(null, "SIGTERM"), 200);
  return c;
}

/** startFrontDoor with these ports in turn and these children, each rendered by a stand-in that keeps render's rule. */
async function start(ports, kinds, { launched, ...options } = {}) {
  const work = mkdtempSync(join(tmpdir(), "front-door-start-"));
  const notes = [], outs = [];
  try {
    const listen = await startFrontDoor({
      work, budgetMs: 5000, echo: () => {}, log: (line) => notes.push(line),
      freePort: async () => ports.shift(),
      launch: (_port, out) => {
        // deploy/tests/front-door-test.py's render refuses a folder that is not empty, then writes html/ into it.
        if (existsSync(out) && readdirSync(out).length) throw new Error(`${out} is not empty`);
        mkdirSync(join(out, "html"), { recursive: true });
        outs.push(out);
        const c = child(kinds.shift());
        launched?.(c);
        return c;
      },
      ...options,
    });
    return { listen, notes, outs };
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

test("frontDoorHealth: the front door's answer is true; FastAPI's 404 of run 47963823230 is named", async () => {
  const front = await serve(NGINX), fastapi = await serve(FASTAPI);
  try {
    assert.equal(await frontDoorHealth(front.port), true);
    assert.equal(await frontDoorHealth(fastapi.port), '404 "{\\"detail\\":\\"Not Found\\"}" from the server "uvicorn"');
  } finally {
    front.close();
    fastapi.close();
  }
});

test("M2: a server that keeps sending and never ends does not hold the probe past its limit", { timeout: 10_000 }, async () => {
  const stream = await serve((res) => {
    res.writeHead(200, { server: "nginx" });
    const beat = setInterval(() => res.write("ok\n"), 20);
    res.on("close", () => clearInterval(beat));
  });
  // Without a limit on the whole exchange the probe waits for this end, 3 s later.
  const end = setTimeout(() => stream.server.closeAllConnections(), 3000);
  const began = Date.now();
  try {
    const answer = await frontDoorHealth(stream.port, 300);
    assert.match(String(answer), /no whole answer within 300 ms/);
    assert.ok(Date.now() - began < 1500, `the probe took ${Date.now() - began} ms`);
  } finally {
    clearTimeout(end);
    stream.close();
  }
});

test("#1021: a port that FastAPI holds is given up when nginx cannot bind it, and the next port is used", async () => {
  const fastapi = await serve(FASTAPI), front = await serve(NGINX);
  try {
    const { listen, notes } = await start([fastapi.port, front.port], ["taken", "worker"]);
    assert.equal(listen, front.port);
    assert.match(notes[0], new RegExp(`port ${fastapi.port} was taken .*from the server "uvicorn"`));
  } finally {
    fastapi.close();
    front.close();
  }
});

test("M1: another front door on the port does not count while this nginx is still trying to bind it", async () => {
  const other = await serve(NGINX), front = await serve(NGINX);
  try {
    const { listen, notes } = await start([other.port, front.port], ["taken", "worker"]);
    assert.equal(listen, front.port, "the answer of the other front door was taken for this nginx's");
    assert.match(notes[0], new RegExp(`port ${other.port} was taken .*the front door's 200 ok`));
  } finally {
    other.close();
    front.close();
  }
});

test("L3: when the same port comes back after a bind failure, it is rendered in a new, empty folder", async () => {
  // The holder of the port answers as FastAPI does until the second nginx starts; then the port answers as the front door.
  const port = await serve(FASTAPI);
  try {
    let launches = 0;
    const launched = () => { if (++launches === 2) port.answer = NGINX; };
    const { listen, outs } = await start([port.port, port.port], ["taken", "worker"], { launched });
    assert.equal(listen, port.port);
    assert.equal(new Set(outs).size, 2, `each try had its own folder: ${outs}`);
  } finally {
    port.close();
  }
});

test("L4: a stop that is not a bind failure names the stop and the last answer", async () => {
  await assert.rejects(start([1], ["killed"], { probe: async () => "ECONNREFUSED" }),
    /nginx stopped \(SIGTERM\) before it answered on 127\.0\.0\.1:1; the last answer: ECONNREFUSED/);
});

test("nginx.conf logs notices to stderr, where startFrontDoor reads nginx's worker start", () => {
  const conf = readFileSync(new URL("../nginx/nginx.conf", import.meta.url), "utf8");
  assert.match(conf, /^error_log stderr notice;$/m);
  assert.doesNotMatch(conf, /^\s*master_process\s+off/m, "with no master process nginx starts no worker and logs no worker start");
});
