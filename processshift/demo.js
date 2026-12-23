"use strict";

const byId = id => document.getElementById(id);
const modes = Array.from(document.querySelectorAll("button[data-mode]"));
const filters = Array.from(document.querySelectorAll("button[data-filter]"));
const cases = document.querySelectorAll("details[data-state]");
const pressed = button => button.getAttribute("aria-pressed") === "true";

function select(buttons, selected) {
  for (const button of buttons) button.setAttribute("aria-pressed", String(button === selected));
}

function showItems() {
  const filter = filters.find(pressed);
  const mode = modes.find(pressed);
  byId("policy").dataset.mode = mode.dataset.mode;
  const state = filter.dataset.filter;
  for (const item of cases) item.hidden = state !== "ALL" && state !== item.dataset.state;
  byId("announcement").textContent = mode.innerText + " · " + filter.innerText;
}

function applyView(mode, filter) {
  select(modes, modes.find(button => button.dataset.mode === mode));
  select(filters, filters.find(button => button.dataset.filter === filter));
  showItems();
  Array.from(cases).find(item => !item.hidden).open = true;
}

const model = JSON.parse(byId("model").textContent);
const resetSuggestion = setupAssistant(model.examples, model.evidence, applyView);
for (const group of [modes, filters]) {
  for (const button of group) {
    button.onclick = () => {
      resetSuggestion();
      select(group, button);
      showItems();
    };
  }
}
document.querySelector(".modes").hidden = false;
document.querySelector(".filters").hidden = false;
showItems();

// The only action available to a confirmed suggestion is selecting a report view.
function setupAssistant(examples, evidence, apply) {
  const query = byId("query"), language = byId("language");
  const response = byId("response"), confirm = byId("confirm"), cancel = byId("cancel");
  const answer = byId("answer"), reason = byId("reason"), match = byId("match");
  const views = new Map([
    ["SHOW_BASELINE", {name: "As recorded", mode: "observed", why: "Inspect the order in which events were recorded."}],
    ["RECEIPT_FIRST", {name: "Receipt first", mode: "strict", why: "Check registration against a rule requiring a prior goods receipt."}]
  ]);
  let pending;

  function reset() {
    pending = null;
    response.hidden = confirm.hidden = byId("evidence").hidden = true;
    answer.textContent = reason.textContent = match.textContent = "";
    query.setAttribute("aria-invalid", "false");
    const count = Array.from(query.value).length;
    byId("limit").textContent = count ? count + " / 400 characters" : "1–400 characters";
    query.lang = language.value;
    query.placeholder = query.lang === "de" ? "Frage zur Rechnungserfassung" : "Ask about invoice registration";
  }

  function suggest() {
    reset();
    const result = intentSearch.search(examples, query.value, language.value);
    const view = views.get(result.intent);
    response.hidden = false;
    cancel.textContent = "Dismiss";
    if (result.nearest) {
      match.textContent = "Closest example · " + Math.round(result.score * 100) +
        "% similarity in wording and cues · “" + result.nearest.question + "”";
    }
    if (view) {
      pending = {view, question: query.value, lang: language.value};
      answer.textContent = "Suggested view · " + view.name;
      reason.textContent = view.why + " Confirm to show the calculation.";
      confirm.textContent = "Confirm " + view.name;
      confirm.hidden = false;
      cancel.textContent = "Cancel";
    } else if (result.reason === "length") {
      query.setAttribute("aria-invalid", "true");
      answer.textContent = "Enter a question of 1–400 characters.";
      reason.textContent = "You can also select a view directly.";
    } else if (result.intent === "CLARIFY") {
      answer.textContent = "Which question matters to you?";
      reason.textContent = "Do you want the recorded history or the effect of a new receipt-first rule?";
    } else if (result.intent === "UNSUPPORTED" || result.reason === "scope") {
      answer.textContent = result.intent === "MANUAL" ? "Choose a view manually" : "Outside this comparison";
      reason.textContent = "This demo checks invoice registration only. It cannot model payment terms, change other policies or write to an ERP.";
    } else {
      answer.textContent = "Choose a view manually";
      reason.textContent = result.reason === "close"
        ? "Examples for different goals scored too closely. Select As recorded or Receipt first."
        : "No close match. Check the question language or select As recorded or Receipt first.";
    }
  }

  confirm.onclick = () => {
    if (!pending || pending.question !== query.value || pending.lang !== language.value) {
      reset();
      return;
    }
    const {view} = pending;
    reset();
    apply(view.mode, evidence.filter);
    response.hidden = byId("evidence").hidden = false;
    const {blocked, decidable, example} = evidence;
    const effect = view.mode === "strict" ? " would be blocked at registration." : " had the invoice first.";
    const items = decidable === 1 ? " assessable item" : " assessable items";
    answer.textContent = view.name + " · " + (decidable
      ? blocked + " of " + decidable + items + effect : "No assessable items");
    reason.textContent = example || (decidable
      ? "Every assessable item had the receipt first."
      : "No in-scope item has an unambiguous event sequence. Review the event log.");
    cancel.textContent = "Dismiss";
    byId("evidence").focus();
  };
  cancel.onclick = () => { reset(); query.focus(); };
  byId("example").onclick = () => {
    const id = language.value === "de" ? "005" : "013";
    const choices = examples.filter(row => row.lang === language.value);
    query.value = (choices.find(row => row.id === id) || choices[0]).question;
    reset();
    query.focus();
  };
  query.oninput = language.onchange = reset;
  query.onkeydown = event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      suggest();
    }
    if (event.key === "Escape") reset();
  };
  byId("suggest").onclick = suggest;
  byId("assistant").hidden = false;
  reset();
  return reset;
}

let ticket;

function decide(decision) {
  if (ticket) return;
  ticket = {id: model.id, decision, actor: "offline-browser"};
  byId("actions").hidden = true;
  byId("status").textContent = decision === "approve"
    ? "Approved locally. The corrected copy is ready."
    : "Rejected locally. The invoice is unchanged.";
  byId("ticket").hidden = false;
  byId("copy").hidden = decision !== "approve";
  byId("ticket").focus();
}

function download(data, name) {
  const blob = new Blob([JSON.stringify(data, null, 2)], {type: "application/json"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

byId("approve").onclick = () => decide("approve");
byId("reject").onclick = () => decide("reject");
byId("ticket").onclick = () => {
  if (ticket) download(ticket, "ProcessShift-decision.json");
};
byId("copy").onclick = () => {
  if (ticket?.decision === "approve") download([model.after], "ProcessShift-corrected.json");
};
byId("actions").hidden = false;
