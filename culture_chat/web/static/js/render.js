// A message, a run's card and a run notice, built in the page for an event from the stream.
// The same markup as culture_chat/web/pages/parts.py renders on the server. Chat text only ever
// becomes text nodes (textContent); the one element made of it is a link, for an http or https
// address with a host, opened with rel="noopener noreferrer".

const SVG = "http://www.w3.org/2000/svg";
const ADDRESS = /https?:\/\/[^\s<>"'`]+/gi;
const TRAILING = new Set([".", ",", ";", ":", "!", "?", ")", "]", "}", "*", "_", "~"]);
const ROBOT = ["M12 8V4M9.5 13.5v1M14.5 13.5v1"];
const RUN_STATES = { question: "Waiting for an answer", result: "Ended" };
const RUN_NOTE =
  "Your answer is posted as a reply in this run's thread. The run bridge decides whether " +
  "it reaches the run.";

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, value));
  children.forEach((child) =>
    node.append(typeof child === "string" ? document.createTextNode(child) : child),
  );
  return node;
}

function trimAddress(address) {
  let end = address.length;
  while (end > 0 && TRAILING.has(address[end - 1])) {
    end -= 1;
  }
  return address.slice(0, end);
}

function isWebAddress(address) {
  try {
    const parsed = new URL(address);
    return (parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname !== "";
  } catch {
    return false;
  }
}

function appendLine(parent, line) {
  let end = 0;
  for (const found of line.matchAll(ADDRESS)) {
    const address = trimAddress(found[0]);
    if (isWebAddress(address)) {
      parent.append(document.createTextNode(line.slice(end, found.index)));
      parent.append(el("a", { href: address, rel: "noopener noreferrer", target: "_blank" }, [address]));
      end = found.index + address.length;
    }
  }
  parent.append(document.createTextNode(line.slice(end)));
}

export function textInto(parent, text, links) {
  text
    .replaceAll("\r\n", "\n")
    .split("\n")
    .forEach((line, index) => {
      if (index > 0) {
        parent.append(el("br"));
      }
      if (links) {
        appendLine(parent, line);
      } else {
        parent.append(document.createTextNode(line));
      }
    });
  return parent;
}

export function timeOf(event) {
  const when = new Date(event.hlc?.wall_ms || 0);
  const stamp = when.toISOString().replace(/\.\d{3}Z$/, "Z");
  return el("time", { datetime: stamp }, [
    when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
  ]);
}

function robot() {
  const svg = document.createElementNS(SVG, "svg");
  const attrs = { "aria-hidden": "true", width: "20", height: "20", viewBox: "0 0 24 24",
    fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round",
    "stroke-linejoin": "round" };
  Object.entries(attrs).forEach(([name, value]) => svg.setAttribute(name, value));
  const rect = document.createElementNS(SVG, "rect");
  [["x", "5"], ["y", "8"], ["width", "14"], ["height", "11"], ["rx", "3"]].forEach(([n, v]) =>
    rect.setAttribute(n, v),
  );
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ROBOT[0]);
  svg.append(rect, path);
  return svg;
}

export function who(participant, me) {
  if (participant?.kind === "person") {
    return participant.email === me ? "You" : participant.email || "";
  }
  return participant?.id || "";
}

// Whether the person may only read the room shown (the server says so on the body).
function readOnly() {
  return document.body.dataset.post === "read";
}

// Whether a question drawn now takes an answer: not from a reader, not in a closed thread.
function answerable() {
  return !readOnly() && document.getElementById("post")?.dataset.post !== "closed";
}

function hidden(name, value) {
  return el("input", { type: "hidden", name, value });
}

function answerForm(event) {
  const thread = event.data?.thread || event.id;
  const fieldId = `answer-${event.id}`;
  return [
    el("form", { class: "answer js-post", method: "post", action: "/post" }, [
      hidden("room", event.room),
      hidden("thread", thread),
      hidden("reply_to", event.id),
      el("label", { for: fieldId }, ["Answer in the run's thread"]),
      el("textarea", { id: fieldId, name: "text", rows: "2", required: "", maxlength: "16000" }),
      el("button", { class: "primary", type: "submit" }, ["Send the answer"]),
    ]),
    el("p", { class: "run-note" }, [RUN_NOTE]),
  ];
}

export function runCard(event) {
  const data = event.data || {};
  const run = data.run || {};
  const kind = run.kind || "result";
  const card = el("section", { class: `run kind-${kind}`, "aria-label": "Run",
    "data-run": run.run_id || "", "data-kind": kind }, [
    el("div", { class: "run-head" }, [
      el("span", { class: "dot", "aria-hidden": "true" }),
      el("span", { class: "run-name" }, ["Run"]),
      el("span", { class: "run-id" }, [run.run_id || ""]),
      el("span", { class: "run-state" }, [RUN_STATES[kind] || kind]),
    ]),
    textInto(el("div", { class: "run-text" }), data.text || "", false),
  ]);
  // No answer form for a person who may only read the room, or in a thread that is closed.
  if (kind === "question" && answerable()) {
    card.append(...answerForm(event));
  }
  return card;
}

export function notice(event) {
  const data = event.data || {};
  return el("section", { class: "notice", "aria-label": "Run notice", id: `m-${event.id}` }, [
    el("p", { class: "notice-head" }, [
      "Notice about run ",
      el("span", { class: "run-id" }, [data.run_id || ""]),
      " ",
      timeOf(event),
    ]),
    textInto(el("div", { class: "run-text" }), data.text || "", false),
  ]);
}

function avatar(sender, me) {
  if (sender.kind === "agent") {
    return el("span", { class: "avatar agent", "aria-hidden": "true" }, [robot()]);
  }
  const initial = (who(sender, me).slice(0, 1) || "?").toUpperCase();
  return el("span", { class: "avatar person", "aria-hidden": "true" }, [initial]);
}

function classes(sender, me) {
  if (sender.kind === "agent") {
    return "msg from-agent";
  }
  return sender.email === me ? "msg from-person mine" : "msg from-person";
}

export function message(event, me, threadLink) {
  if (event.type === "run.notice") {
    return notice(event);
  }
  const data = event.data || {};
  const sender = event.sender || {};
  const head = el("p", { class: "msg-head" }, [el("span", { class: "who" }, [who(sender, me)])]);
  if (sender.kind === "agent") {
    head.append(el("span", { class: "pill" }, ["agent"]));
  }
  head.append(timeOf(event));
  const body = data.run
    ? runCard(event)
    : textInto(el("div", { class: "msg-text" }), data.text || "", true);
  const main = el("div", { class: "msg-main" }, [head, body]);
  if (threadLink) {
    main.append(el("p", { class: "msg-foot" }, [
      el("a", { class: "replies", href: threadLink, "data-replies": "0" }, [
        readOnly() ? "Open the thread" : "Reply in a thread",
      ]),
    ]));
  }
  return el("article", { class: classes(sender, me), id: `m-${event.id}`, "data-id": event.id }, [
    avatar(sender, me),
    main,
  ]);
}
