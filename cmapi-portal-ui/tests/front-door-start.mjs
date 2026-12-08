// How tests/front-door.test.mjs starts the front door's nginx, and knows that its own nginx answers on the port before a
// browser loads a page (#1021). Unit tests: tests/front-door-start.test.mjs, run by npm test.
import { mkdtempSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

/**
 * GET /healthz on the port: true when the front door answers it, with its own location (`location = /healthz`, `return 200
 * "ok\n"` in cmapi.conf.template) and nginx's Server header (server_tokens off), otherwise what answered instead.
 *
 * It settles within timeoutMs, whatever the server does. A request's own timeout counts inactivity only ("timeout
 * milliseconds of inactivity on the socket", Node's socket.setTimeout), so a server that keeps sending would hold it open.
 */
export function frontDoorHealth(port, timeoutMs = 2000) {
  return new Promise((resolve) => {
    let timer;
    const finish = (answer) => { clearTimeout(timer); resolve(answer); };
    const req = httpRequest({ host: "127.0.0.1", port, path: "/healthz", agent: false }, (r) => {
      let body = "";
      r.setEncoding("utf8");
      // The front door's body is three characters, and a note shows 80 at most.
      r.on("data", (chunk) => { body += chunk.slice(0, 80 - body.length); });
      r.on("error", (e) => finish(e.code ?? e.message));
      r.on("end", () => finish((r.statusCode === 200 && body === "ok\n" && r.headers.server === "nginx")
        || `${r.statusCode} ${JSON.stringify(body)} from the server "${r.headers.server ?? ""}"`));
    });
    req.on("error", (e) => finish(e.code ?? e.message));
    timer = setTimeout(() => { finish(`no whole answer within ${timeoutMs} ms`); req.destroy(); }, timeoutMs);
    req.end();
  });
}

/**
 * Starts nginx on a port from freePort and returns the port once that nginx answers there. launch(port, out) renders the
 * front door's configuration into the new, empty folder out, starts nginx on it and returns the child process, whose stderr
 * is nginx's error log.
 *
 * nginx takes no port 0 ("invalid port", src/core/ngx_inet.c), so the port is found free and released before nginx binds it.
 * Whatever binds it first keeps nginx from starting: nginx tries five times, 500 ms apart, then stops with "still could not
 * bind()" (src/core/ngx_connection.c). In main's run 47963823230 a listener that the test started after choosing the port
 * took it (it answered as FastAPI does), and a wait that only connected took that listener for nginx. So the caller starts
 * every other listener first, and here:
 * - an answer counts only once this nginx has logged "start worker process" and still runs. nginx opens its listening
 *   sockets before it starts a worker (ngx_init_cycle, then ngx_start_worker_processes, which logs at notice), so once it
 *   has, nothing else answers on the port, not even another run's front door (review of PR #1025). nginx.conf logs
 *   notices to stderr.
 * - when nginx stops with "still could not bind()", another port is tried, `attempts` in all, each rendered in a new folder:
 *   the renderer refuses a folder that is not empty, and a port can come back.
 */
export async function startFrontDoor({ work, freePort, launch, attempts = 3, budgetMs = 15_000, probe = frontDoorHealth,
  echo = (chunk) => process.stderr.write(chunk), log = console.log }) {
  const taken = [];
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const listen = await freePort();
    const nginx = launch(listen, mkdtempSync(join(work, `conf-${listen}-`)));
    let stderr = "";
    nginx.stderr.on("data", (chunk) => { echo(chunk); stderr += chunk; });
    let stopped;
    nginx.on("close", (code, signal) => { stopped = code ?? signal; });
    const deadline = Date.now() + budgetMs;
    let started = false;
    let answer = "none yet";
    while (stopped === undefined && Date.now() < deadline) {
      // Read before the probe, so the answer comes after this nginx held the port.
      started = /start worker process \d+/.test(stderr);
      const health = await probe(listen, Math.max(1, Math.min(2000, deadline - Date.now())));
      answer = health === true ? "the front door's 200 ok" : health;
      if (started && health === true && nginx.exitCode === null && nginx.signalCode === null) return listen;
      await sleep(100);
    }
    if (stopped === undefined) {
      throw new Error(`nginx was not ready on 127.0.0.1:${listen} within ${budgetMs / 1000} s: ${started ? "it logged its worker's start"
        : "no \"start worker process\" in its stderr"}; the last answer: ${answer}`);
    }
    if (!stderr.includes("still could not bind()")) {
      throw new Error(`nginx stopped (${stopped}) before it answered on 127.0.0.1:${listen}; the last answer: ${answer}; its messages are above`);
    }
    taken.push(listen);
    log(`  note port ${listen} was taken before nginx could bind it (it answers ${answer}); trying another port`);
  }
  throw new Error(`nginx could bind none of the ports ${taken.join(", ")}: each was taken before nginx bound it`);
}
