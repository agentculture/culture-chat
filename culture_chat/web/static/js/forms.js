// The page's forms with script: a message is sent as JSON to /api/messages and the stream
// brings it back; Enter sends, Shift+Enter starts a new line. Without script the same forms
// post to /post and the server answers with the page again.

const status = () => document.getElementById("status");
const MESSAGES = {
  not_permitted: "This is not allowed here.",
  not_member: "Join the room first.",
  thread_closed: "This thread is closed.",
  archived: "This room is archived.",
  too_large: "The message is too long.",
  node_unavailable: "The chat node did not answer. Try again.",
  database_unavailable: "The chat's database did not answer. Try again in a moment.",
};
const SIGN_IN_KEY = "culture-chat-sign-in";
const SIGN_IN_PAUSE = 30000;

export function say(text) {
  const node = status();
  if (!node) {
    return;
  }
  node.textContent = text;
  node.classList.toggle("shown", text !== "");
}

function payload(form) {
  const data = new FormData(form);
  const field = (name) => {
    const value = data.get(name);
    return typeof value === "string" ? value : "";
  };
  const out = { room: field("room"), text: field("text") };
  ["thread", "reply_to"].forEach((name) => {
    const value = field(name);
    if (value) {
      out[name] = value;
    }
  });
  return out;
}

// Refusals that mean the page shows a control the person may no longer use: fetch it again.
const STALE_PAGE = new Set(["not_permitted", "thread_closed"]);

async function send(form, afterSend, afterRefusal) {
  const body = payload(form);
  if (!body.text.trim()) {
    return;
  }
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    const response = await fetch("/api/messages", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (response.status === 401) {
      location.reload();
      return;
    }
    const answer = await response.json();
    if (response.ok) {
      form.reset();
      say("");
      afterSend();
    } else {
      say(MESSAGES[answer.error] || "The message was not sent.");
      if (STALE_PAGE.has(answer.error)) {
        afterRefusal();
      }
    }
  } catch {
    say("The message was not sent: the connection failed.");
  } finally {
    button.disabled = false;
  }
}

export function enhanceForms(afterSend, afterRefusal) {
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.classList.contains("js-post")) {
      return;
    }
    event.preventDefault();
    void send(form, afterSend, afterRefusal);
  });
  document.addEventListener("keydown", (event) => {
    const field = event.target;
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) {
      return;
    }
    if (field instanceof HTMLTextAreaElement && field.form?.classList.contains("js-post")) {
      event.preventDefault();
      field.form.requestSubmit();
    }
  });
}

function recentlyTried() {
  try {
    const last = Number(sessionStorage.getItem(SIGN_IN_KEY) || "0");
    sessionStorage.setItem(SIGN_IN_KEY, String(Date.now()));
    return Date.now() - last < SIGN_IN_PAUSE;
  } catch {
    return false;
  }
}

// Nothing to type: the private network already says who this is, so the sign-in form is sent
// once by itself (not again within 30 seconds, so a browser that keeps no cookie cannot loop).
export function autoSignIn() {
  const form = document.querySelector("form[data-auto=yes]");
  if (form && !recentlyTried()) {
    form.requestSubmit();
  }
}
