// culture-chat's page script: one event stream per page, forms sent without leaving the page,
// times in the reader's own zone, and sign-in with nothing to type. The page works without it:
// everything is rendered on the server and every form posts.

import { autoSignIn, enhanceForms, say } from "./forms.js";
import { applyEvent, refresh } from "./live.js";
import { openStream } from "./stream.js";
import { localTimes } from "./times.js";

const body = document.body;

function start() {
  localTimes(document);
  if (body.dataset.view === "sign-in") {
    autoSignIn();
    return;
  }
  if (!body.dataset.me) {
    return;
  }
  enhanceForms(() => {
    if (body.dataset.stream !== "open") {
      refresh();
    }
  }, () => {
    void refresh();
  });
  // A change of grant sends the page no event: a person who comes back to the tab gets the
  // page as it is now (a composer where the grant became writable, none where it did not).
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      void refresh();
    }
  });
  openStream({
    // On every ready (the first and each after a reconnect) the page is fetched again: the
    // server does not replay events a page missed while it had no stream.
    onReady() {
      body.dataset.stream = "open";
      refresh();
      say("");
    },
    onEvent: applyEvent,
    onDown() {
      body.dataset.stream = "closed";
    },
    onStop() {
      body.dataset.stream = "stopped";
      say("Signed out. Open the page again to sign in.");
    },
    onProblem() {
      body.dataset.problems = String(Number(body.dataset.problems || "0") + 1);
    },
  });
}

start();
