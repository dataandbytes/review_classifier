// The review page. It uses the same API, and the same rights, as any other client.
// Review text is untrusted: always insert it with textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const PAGE_SIZE = 200;
const NAMES = {
  severity: "Severity", has_property_damage: "Property damage", issue_type: "Issue", component: "Part",
  root_cause: "Root cause", primary_category: "Category", sentiment: "Sentiment",
};
const FILTERS = {
  All: () => true,
  Safety: isSafety,
  "1 star": (i) => i.reasons.includes("1-star rating"),
  Failed: (i) => i.reasons.includes("classification failed"),
  Sample: (i) => i.reasons.includes("random sample"),
};

let config, token, me;
let items = [], pending = 0, filter = "All", current = null, toastTimer;
const drafts = new Map(); // item ID -> { values, reason }, so moving around loses nothing

function isSafety(item) {
  return item.reasons.some((r) => r === "Critical severity" || r === "property damage");
}

const show = (value) => (value === true ? "Yes" : value === false ? "No" : value ?? "No answer");

function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// --- API ---------------------------------------------------------------------

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function request(url, options = {}) {
  // Reading is safe to repeat, so a stalled connection is retried. Writing is not.
  const tries = options.method ? 1 : 3;
  for (let i = 1; ; i++) {
    try {
      const response = await fetch(url, { ...options, signal: AbortSignal.timeout(8000) });
      const body = await response.json();
      if (response.ok) return body;
      throw new ApiError(response.status, typeof body.detail === "string" ? body.detail : "The server refused the request.");
    } catch (e) {
      if (e instanceof ApiError) throw e;
      if (i >= tries) throw new ApiError(0, "The server did not answer. Check your connection and try again.");
    }
  }
}

function api(path, body) {
  const headers = { Authorization: `Bearer ${token}` };
  if (!body) return request(path, { headers });
  return request(path, { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

// --- sign-in: OpenID Connect code flow with PKCE -------------------------------
// The token is kept in memory only, so closing or reloading the page signs you out of it.

const base64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const randomText = () => base64url(crypto.getRandomValues(new Uint8Array(32)));
const redirectUri = `${location.origin}/review/`;

async function signIn() {
  const verifier = randomText(), state = randomText();
  sessionStorage.setItem("sign-in", JSON.stringify({ verifier, state }));
  const challenge = base64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  const url = new URL(config.authorize_url);
  url.search = new URLSearchParams({
    ...Object.fromEntries(url.searchParams), response_type: "code", client_id: config.client_id, redirect_uri: redirectUri,
    scope: config.scope, state, code_challenge: challenge, code_challenge_method: "S256",
  });
  location.assign(url);
}

async function finishSignIn(params) {
  const saved = JSON.parse(sessionStorage.getItem("sign-in") ?? "null");
  sessionStorage.removeItem("sign-in");
  history.replaceState(null, "", "/review/"); // drop the one-time code from the address bar
  if (!params.has("code") || !saved || params.get("state") !== saved.state) throw new ApiError(0, "Sign-in was not completed.");
  const answer = await request(config.token_url, {
    method: "POST",
    body: new URLSearchParams({
      grant_type: "authorization_code", code: params.get("code"), client_id: config.client_id,
      redirect_uri: redirectUri, code_verifier: saved.verifier,
    }),
  });
  token = answer.access_token;
}

function message(title, text, action, run) {
  $("workspace").hidden = true;
  $("message").hidden = false;
  $("message-title").textContent = title;
  $("message-text").textContent = text;
  $("message-action").textContent = action;
  $("message-action").onclick = run;
}

function signedOut(title = "Sign in to review", text = "Check the labels on reviews that may involve safety, damage or a failed classification.") {
  token = null;
  $("account").hidden = true;
  $("count").textContent = "";
  $("toast").hidden = true;
  message(title, text, "Sign in", signIn);
}

function handle(e) {
  if (e.status === 401) signedOut("Your sign-in has expired", "Sign in again to carry on. Decisions you saved are safe.");
  else message("Something went wrong", e.message, "Try again", start);
}

// --- list ----------------------------------------------------------------------

async function load() {
  const page = await api(`/v1/queue?limit=${PAGE_SIZE}`);
  pending = page.pending;
  items = page.items.sort((a, b) => isSafety(b) - isSafety(a) || a.item_id - b.item_id);
}

const visible = () => items.filter(FILTERS[filter]);

function drawList() {
  $("count").textContent = pending === 1 ? "1 waiting" : `${pending} waiting`;
  $("filters").replaceChildren(...Object.entries(FILTERS).map(([name, test]) => {
    const button = make("button", `${name} ${items.filter(test).length}`);
    button.setAttribute("aria-pressed", name === filter);
    button.onclick = () => { filter = name; drawList(); };
    return button;
  }));
  $("list").replaceChildren(...visible().map((item) => {
    const row = make("li"), button = make("button");
    button.append(make("strong", item.result.title || item.result.text), make("span", item.reasons.join(", "), isSafety(item) ? "danger" : ""));
    button.setAttribute("aria-current", item.item_id === current?.item_id);
    button.onclick = () => open(item);
    row.append(button);
    return row;
  }));
  $("list-note").textContent = !visible().length ? "Nothing here."
    : pending > items.length ? `Showing ${items.length} of ${pending}, oldest first. The rest load as you finish these.` : "";
}

// --- one review ------------------------------------------------------------------

const fieldNames = (item) => [...new Set([...Object.keys(NAMES), ...Object.keys(item.labels)])].filter((f) => f in item.labels);

function draftFor(item) {
  if (!drafts.has(item.item_id)) {
    const values = Object.fromEntries(fieldNames(item).map((f) => [f, item.decision?.changes[f]?.to ?? item.result[f]]));
    drafts.set(item.item_id, { values, reason: item.decision?.reason ?? "" });
  }
  return drafts.get(item.item_id);
}

const changesIn = (item) => Object.fromEntries(
  Object.entries(draftFor(item).values).filter(([f, v]) => v !== null && v !== item.result[f]));

function open(item) {
  current = item;
  const r = item.result;
  $("message").hidden = true;
  $("workspace").hidden = false;
  $("workspace").classList.add("open");
  $("meta").textContent = [r.rating && `${r.rating} of 5 stars`, r.date, r.review_id].filter(Boolean).join(" · ");
  $("title").textContent = r.title || "Untitled review";
  $("text").textContent = r.text;
  $("reasons").textContent = `Sent to you because: ${item.reasons.join(", ")}.`;
  $("decided").hidden = !item.decision;
  if (item.decision) $("decided").textContent = `Already ${item.decision.decision} by ${item.decision.reviewer}. Saving again replaces that decision. Both stay in the audit log.`;
  $("reasoning").textContent = r.error ? `The model gave no usable answer: ${r.error}` : r.reasoning || "The model gave no explanation.";
  $("overrides").replaceChildren(...r.overrides.map((o) =>
    make("li", `A rule changed ${NAMES[o.field] ?? o.field} from ${show(o.llm)} to ${show(o.final)}: ${o.reason}`)));
  document.querySelector("details").open = false;
  $("reason").value = draftFor(item).reason;
  drawFields();
  drawList();
  $("detail").scrollTop = 0;
}

function drawFields() {
  const item = current, draft = draftFor(item);
  $("fields").replaceChildren(...fieldNames(item).map((field) => {
    const box = make("div"), label = make("label", NAMES[field] ?? field), select = make("select"), was = make("span", null, "was");
    label.htmlFor = select.id = `field-${field}`;
    const options = item.labels[field];
    if (draft.values[field] === null) select.append(new Option("Choose…", "", true, true));
    options.forEach((v, i) => select.append(new Option(show(v), i, false, v === draft.values[field])));
    const mark = () => {
      const changed = draft.values[field] !== item.result[field];
      box.className = changed ? "changed" : "";
      was.textContent = changed ? `Was ${show(item.result[field])}` : "";
    };
    select.onchange = () => {
      draft.values[field] = select.value === "" ? null : options[Number(select.value)];
      mark();
      drawActions();
    };
    mark();
    box.append(label, select, was);
    return box;
  }));
  drawActions();
}

function drawActions() {
  const changed = Object.keys(changesIn(current)).length;
  $("error").textContent = "";
  $("why").hidden = $("reset").hidden = !changed;
  $("submit").textContent = changed ? `Save ${changed} ${changed === 1 ? "change" : "changes"}` : Object.values(draftFor(current).values).includes(null) ? "Save labels" : "Confirm labels";
}

$("reason").oninput = () => { draftFor(current).reason = $("reason").value; $("error").textContent = ""; };
$("reset").onclick = () => {
  draftFor(current).values = Object.fromEntries(fieldNames(current).map((f) => [f, current.result[f]]));
  drawFields();
};
$("back").onclick = () => $("workspace").classList.remove("open");

$("form").onsubmit = async (event) => {
  event.preventDefault();
  const item = current, draft = draftFor(item), changes = changesIn(item);
  const empty = fieldNames(item).filter((f) => draft.values[f] === null);
  const reason = Object.keys(changes).length ? draft.reason.trim() : "";
  $("error").textContent = empty.length ? `Choose a value for: ${empty.map((f) => NAMES[f] ?? f).join(", ")}.`
    : Object.keys(changes).length && !reason ? "Say why you are changing this. It goes in the audit log." : "";
  if ($("error").textContent) return $(empty.length ? `field-${empty[0]}` : "reason").focus();

  $("submit").disabled = true;
  try {
    await api(`/v1/queue/${item.item_id}/decision`, { changes, reason, revise: Boolean(item.decision) });
    await finished(item, `${item.result.review_id} ${Object.keys(changes).length ? "changed" : "confirmed"}.`, true);
  } catch (e) {
    if (e.status === 409) await finished(item, `Someone else has already decided ${item.result.review_id}.`, false).catch(handle);
    else if (e.status === 404) await finished(item, `${item.result.review_id} was erased.`, false).catch(handle);
    else if (e.status === 0) await checkSaved(item, e);
    else if (e.status === 401) handle(e);
    else $("error").textContent = e.message;
  } finally {
    $("submit").disabled = false;
  }
};

// The answer to a save was lost, so find out whether the save itself worked.
async function checkSaved(item, error) {
  try {
    const now = await api(`/v1/queue/${item.item_id}`);
    if (now.decision && now.decision.at !== item.decision?.at) {
      const mine = now.decision.reviewer === me.user;
      return await finished(item, mine ? `${item.result.review_id} saved.` : `Someone else has already decided ${item.result.review_id}.`, mine);
    }
  } catch { /* still unreachable: say so below */ }
  $("error").textContent = `Not saved. ${error.message}`;
}

async function finished(item, text, canChange) {
  const before = visible(), at = before.indexOf(item);
  const next = before[at + 1] ?? before[at - 1];
  if (items.includes(item)) pending -= 1;
  items = items.filter((i) => i !== item);
  drafts.delete(item.item_id);
  $("toast-text").textContent = text;
  $("toast-action").hidden = !canChange;
  $("toast-action").onclick = async () => {
    try { $("toast").hidden = true; open(await api(`/v1/queue/${item.item_id}`)); } catch (e) { handle(e); }
  };
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 15000);
  if (!items.length) await load();
  showNext(items.includes(next) ? next : undefined);
}

function showNext(next = visible()[0] ?? items[0]) {
  if (!next) {
    current = null;
    $("count").textContent = "0 waiting";
    return message("All done", "Nothing is waiting for review.", "Check again", start);
  }
  if (!FILTERS[filter](next)) filter = "All";
  open(next);
  $("detail").focus({ preventScroll: true });
}

// --- start -------------------------------------------------------------------------

async function start() {
  try {
    config ??= await request("/review/config");
    const params = new URLSearchParams(location.search);
    if (params.has("code") || params.has("error")) {
      try { await finishSignIn(params); } catch (e) { return signedOut("Sign-in did not work", e.message); }
    }
    if (!token) return signedOut();
    me = await api("/v1/me");
    $("who").textContent = me.user;
    $("account").hidden = false;
    if (!me.roles.includes("reviewer")) {
      return message("You need the reviewer role", `You are signed in as ${me.user}. Ask whoever manages access to add it.`, "Use another account", signIn);
    }
    await load();
    showNext();
    $("workspace").classList.remove("open"); // on a phone, start with the list
  } catch (e) {
    handle(e);
  }
}

$("sign-out").onclick = () => { drafts.clear(); items = []; signedOut("Signed out", "You are signed out of this page. Your company sign-in may still be active."); };
addEventListener("beforeunload", (e) => {
  if (token && current && Object.keys(changesIn(current)).length && items.includes(current)) e.preventDefault();
});
start();
