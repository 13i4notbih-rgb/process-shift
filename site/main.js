import { mountHistory } from "./history.js";
import { createSource } from "./source.js";

let source;
function open() {
  source ??= fetch("data/bpi-2019.json").then(reply => {
    if (!reply.ok) throw Object.assign(new Error("Data unavailable"), { status: 503 });
    return reply.json();
  }).then(createSource).catch(error => {
    source = undefined; // The Retry button downloads the file again
    throw error;
  });
  return source;
}

mountHistory(document.getElementById("replay"), async path => (await open())(path), {
  credit: "Data: B. F. van Dongen, BPI Challenge 2019, 4TU.ResearchData, CC BY 4.0. Classified, filtered to early invoices and pseudonymised by ProcessShift."
});
