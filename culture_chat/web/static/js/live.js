// What an event from the stream changes on the page, and fetching the page again.
// The one stream carries every room the person may reach: an event of the room shown is added
// to it, a mention of the person in another room raises that room's count in the list. A
// compaction of the room shown fetches the page again: the server draws its marker and the load.

import { message } from "./render.js";
import { localTimes } from "./times.js";

const body = document.body;
const SHOWN = new Set(["message.post", "run.notice"]);
const ROOMS_CHANGED = new Set(["room.create", "room.update", "member.join", "member.leave"]);
// The parts of a page fetched again after a reconnect: everything that shows the room.
const REFRESHED = ["#messages", "#load", "nav.rooms", ".room-head", "aside.details"];
// Mentions counted since the page was opened, by room; kept when the list is fetched again.
const counts = new Map();
// Events added while a fetch of the page is under way: added again to the fresh page.
let during = null;
let refreshing = null;

function threadUrl(room, root) {
  return `/thread?${new URLSearchParams({ room, root })}`;
}

function mentionsMe(event) {
  const mentions = event.data?.mentions || [];
  return mentions.some((m) => m.kind === "person" && m.email === body.dataset.me);
}

// The node for an event in this view, or null when this view does not show it.
function nodeFor(event) {
  const thread = event.data?.thread;
  const view = body.dataset.view;
  if (view === "room" && event.type === "message.post" && !thread) {
    return message(event, body.dataset.me, threadUrl(event.room, event.id));
  }
  const root = body.dataset.root;
  if (view === "thread" && (event.id === root || thread === root)) {
    return message(event, body.dataset.me, null);
  }
  return null;
}

function add(event) {
  const log = document.getElementById("messages");
  if (!log || document.getElementById(`m-${event.id}`)) {
    return;
  }
  const node = nodeFor(event);
  if (!node) {
    return;
  }
  log.querySelectorAll(".empty").forEach((empty) => empty.remove());
  log.append(node);
}

function countReply(event) {
  const root = event.data?.thread;
  if (body.dataset.view !== "room" || event.type !== "message.post" || !root) {
    return;
  }
  const link = document.querySelector(`#m-${CSS.escape(root)} .replies`);
  if (!link) {
    return;
  }
  const count = Number(link.dataset.replies || "0") + 1;
  link.dataset.replies = String(count);
  link.textContent = count === 1 ? "1 reply" : `${count} replies`;
}

function showCounts() {
  counts.forEach((count, room) => {
    const badge = document.querySelector(`nav.rooms a[data-room="${CSS.escape(room)}"] .badge`);
    if (badge) {
      badge.textContent = `${count} for you`;
      badge.hidden = false;
    }
  });
}

export function applyEvent(frame) {
  const event = frame?.event;
  if (!event) {
    return;
  }
  if (ROOMS_CHANGED.has(event.type)) {
    void refresh();
    return;
  }
  if (event.type === "room.compaction" && event.room === body.dataset.room) {
    void refresh();
    return;
  }
  if (!SHOWN.has(event.type)) {
    return;
  }
  if (event.room !== body.dataset.room) {
    if (mentionsMe(event)) {
      counts.set(event.room, (counts.get(event.room) || 0) + 1);
      showCounts();
    }
    return;
  }
  if (during) {
    during.push(event);
  }
  add(event);
  countReply(event);
}

// The composer's place: replaced only when its state changed (a grant made read-only or
// writable, a thread closed), so a composer that stays keeps its draft.
function swapPost(fresh) {
  if (fresh.body.dataset.post) {
    body.dataset.post = fresh.body.dataset.post;
  } else {
    delete body.dataset.post;
  }
  const now = document.querySelector("#post");
  const next = fresh.querySelector("#post");
  if (now && next && now.dataset.post !== next.dataset.post) {
    now.replaceWith(document.adoptNode(next));
  }
}

function swap(text) {
  const fresh = new DOMParser().parseFromString(text, "text/html");
  if (fresh.body.dataset.view !== body.dataset.view) {
    location.reload();
    return;
  }
  REFRESHED.forEach((selector) => {
    const now = document.querySelector(selector);
    const next = fresh.querySelector(selector);
    if (now && next) {
      now.replaceWith(document.adoptNode(next));
    }
  });
  swapPost(fresh);
  (during || []).forEach(add);
  showCounts();
  localTimes(document);
  body.dataset.refreshed = String(Number(body.dataset.refreshed || "0") + 1);
}

// This page's own address, built from what the server wrote on the body (never from the address
// bar); null for a page that has nothing to refresh.
function ownAddress() {
  const { view, room, root } = body.dataset;
  const query = (fields) => new URLSearchParams(fields).toString();
  if (view === "rooms") {
    return "/";
  }
  if (view === "room" && room) {
    return `/room?${query({ id: room })}`;
  }
  if (view === "thread" && room && root) {
    return `/thread?${query({ room, root })}`;
  }
  if ((view === "threads" || view === "runs") && room) {
    return `/${view}?${query({ room })}`;
  }
  return null;
}

// Fetch this page again and put its fresh parts in place (a composer whose state did not change
// stays, with its draft).
export function refresh() {
  if (refreshing) {
    return refreshing;
  }
  const address = ownAddress();
  if (address === null) {
    return Promise.resolve();
  }
  during = [];
  refreshing = fetch(address, { credentials: "same-origin", cache: "no-store" })
    .then((response) => (response.ok ? response.text() : null))
    .then((text) => {
      if (text !== null) {
        swap(text);
      }
    })
    .catch(() => {
      body.dataset.refreshFailed = "yes";
    })
    .finally(() => {
      during = null;
      refreshing = null;
    });
  return refreshing;
}
