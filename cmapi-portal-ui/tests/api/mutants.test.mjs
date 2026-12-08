// Exercise the mutation driver without changing the developer's source tree or starting a browser.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const app = fileURLToPath(new URL("../../", import.meta.url));

function withDriver(suite, verify, { only = "407:", edit = () => {} } = {}) {
  const output = join(app, "test-output");
  mkdirSync(output, { recursive: true });
  const root = mkdtempSync(join(output, "mutant-driver-"));
  try {
    cpSync(join(app, "src"), join(root, "src"), { recursive: true });
    const driver = join(root, "tests/api/mutants.mjs");
    mkdirSync(dirname(driver), { recursive: true });
    cpSync(join(app, "tests/api/mutants.mjs"), driver);
    const vite = join(root, "node_modules/.bin/vite");
    mkdirSync(dirname(vite), { recursive: true });
    writeFileSync(vite, "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    writeFileSync(join(dirname(driver), "portal.test.mjs"), suite);
    // The one mutated file outside src/: every mutant's file is in the copy, so a run of all of them reads each one.
    cpSync(join(app, "tests/api/standin-admin.mjs"), join(dirname(driver), "standin-admin.mjs"));
    edit(root);
    const run = spawnSync(process.execPath, only === null ? [driver] : [driver, only], { cwd: root, encoding: "utf8" });
    verify(run, root);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test("a portal startup error cannot kill a mutant", () => {
  withDriver('throw new Error("stand-in failed to start");', (run, root) => {
    assert.equal(run.status, 1, run.stdout);
    assert.match(run.stdout + run.stderr, /stand-in failed to start/);
    assert.doesNotMatch(run.stdout, /ok +407:/);
    assert.equal(readFileSync(join(root, "src/components/ui.tsx"), "utf8"), readFileSync(join(app, "src/components/ui.tsx"), "utf8"));
  });
});

test("the mutation driver selects each paged list's check for its own broken pager", () => {
  // Record which check the driver selected when each real source-file edit was present.
  const files = ["RequestsTab", "ExpirationTab", "PoliciesTab"];
  const suite = `
    import { appendFileSync, readFileSync } from "node:fs";
    for (const file of ${JSON.stringify(files)}) {
      const source = readFileSync("src/portal/" + file + ".tsx", "utf8");
      for (const [index, block] of [...source.matchAll(/<Pager\\s+([^>]*?)range=/g)].entries()) {
        if (!block[1].includes("busy={false}")) continue;
        appendFileSync("edits.jsonl", JSON.stringify([file, index, process.env.CHECK]) + "\\n");
      }
    }
    console.log("ok - " + process.env.CHECK);
  `;
  withDriver(suite, (run, root) => {
    // The recording suite passes every edit, so the driver must report survivors.
    assert.equal(run.status, 1, run.stdout);
    const edits = readFileSync(join(root, "edits.jsonl"), "utf8").trim().split("\n").map(line => JSON.parse(line));
    assert.deepEqual(edits, [
      ["RequestsTab", 0, "407 Requests keeps"],
      ["ExpirationTab", 0, "407 Expiration keeps"],
      ["PoliciesTab", 0, "407 Policies results"],
      ["PoliciesTab", 1, "407 Policies refusals"]
    ]);
  });
});

test("a run with a name checks the text of its own mutants only; a run of all checks every one (review of PR #1032)", () => {
  // Another mutant's text is no longer in its source: a run of the 407 mutants goes on, and a run of all stops before any build.
  const stale = "no renewal on a 401";
  const edit = (root) => {
    const file = join(root, "src/api/client.ts");
    writeFileSync(file, readFileSync(file, "utf8").replace("const fresh = await replacement.token;", "const fresh = (await replacement.token);"));
  };
  const suite = 'console.log("ok - " + process.env.CHECK);';
  withDriver(suite, (run) => {
    assert.doesNotMatch(run.stdout + run.stderr, /exactly one time/);
    // The suite passes every mutant, so the driver ran each 407 mutant and reports it survived.
    assert.match(run.stdout, /^FAIL 407:.* - SURVIVED$/m);
  }, { edit });
  withDriver(suite, (run) => {
    assert.equal(run.status, 1);
    assert.match(run.stderr, new RegExp(`not in the source exactly one time: .*${stale} \\(src/api/client\\.ts\\)`));
    assert.doesNotMatch(run.stdout, /SURVIVED|killed/);
  }, { only: null, edit });
  withDriver(suite, (run) => {
    assert.equal(run.status, 1);
    assert.match(run.stderr, new RegExp(`not in the source exactly one time: ${stale} \\(src/api/client\\.ts\\)$`, "m"));
  }, { only: stale, edit });
});
