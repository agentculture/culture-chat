// The page's one event stream: POST /api/events read with fetch (a POST always carries the
// page's Origin, which the server requires), parsed here, and opened again after it ends, with
// a growing, jittered wait. The server does not replay what a page missed, so the caller
// fetches what it shows again on every "ready" event.

import { EventParser } from "./sse.js";

const FIRST_WAIT = 1000;
const LONGEST_WAIT = 30000;

export function openStream(handlers) {
  let wait = FIRST_WAIT;

  const later = () => {
    const pause = wait / 2 + Math.random() * (wait / 2);
    wait = Math.min(wait * 2, LONGEST_WAIT);
    setTimeout(connect, pause);
  };

  const deliver = (event) => {
    if (event.event === "ready") {
      wait = FIRST_WAIT;
      handlers.onReady();
      return;
    }
    if (event.event !== "chat") {
      return;
    }
    let frame = null;
    try {
      frame = JSON.parse(event.data);
    } catch (error) {
      handlers.onProblem(error);
    }
    if (frame) {
      handlers.onEvent(frame);
    }
  };

  const read = async (response) => {
    const parser = new EventParser();
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          return;
        }
        parser.feed(value).forEach(deliver);
      }
    } catch (error) {
      handlers.onProblem(error);
    }
  };

  async function connect() {
    let response = null;
    try {
      response = await fetch("/api/events", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "text/event-stream" },
      });
    } catch (error) {
      handlers.onProblem(error);
    }
    if (response && (response.status === 401 || response.status === 403)) {
      handlers.onStop(response.status);
      return;
    }
    if (response?.ok && response.body) {
      await read(response);
    }
    handlers.onDown();
    later();
  }

  void connect();
}
