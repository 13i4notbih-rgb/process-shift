// The evaluator supplies unlabelled queries via stdin. Never echo their text.
"use strict";
const fs = require("node:fs");
const {version, thresholds, search} = require("../processshift/intent.js");
const {examples, queries, calibrate} = JSON.parse(fs.readFileSync(0, "utf8"));

function run(method, limit) {
  const trials = queries.map(({question, lang}, i) => {
    // Drop the example before computing document frequencies as well as neighbours.
    const index = calibrate ? examples.filter((_, n) => n !== i) : examples;
    const start = performance.now();
    const result = search(index, question, lang, method, limit);
    return {actual: result.intent, reason: result.reason, nearest: result.nearest?.id,
            score: result.score, margin: result.margin, ms: performance.now() - start};
  });
  return {limit, trials};
}

const methods = {};
for (const [method, limit] of Object.entries(thresholds)) {
  if (!calibrate) {
    methods[method] = [run(method, limit)];
    continue;
  }
  methods[method] = [];
  for (const score of [0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5]) {
    for (const margin of [0.02, 0.04, 0.06, 0.08, 0.1]) {
      methods[method].push(run(method, {score, margin}));
    }
  }
}
process.stdout.write(JSON.stringify({version, methods}));
