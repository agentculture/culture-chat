// The drawing of a room: the vectors of its messages, drawn by the cited embeddings-tumbler
// script (vendor/embeddings-tumbler.js, loaded before this module). The program's /api/vectors
// gives ids and numbers only, for the messages the person's own node session returned; no
// message text reaches the drawing (every point's label is empty). The full set is read first,
// then what the embed program writes is appended, every POLL_MS while the page is shown, and at
// once when a page that was not shown (a tab opened in the background) is shown. The
// cursor is the last row an answer gave; an answer that does not move it ends the reading, so a
// page never asks again and again for the same part. Vectors of two models are two different
// spaces: when an answer names another model than the drawing holds (the operator changed the
// embed program's model), the drawing is read afresh from the start, never appended to.

const POLL_MS = 15000;
const stage = document.getElementById("drawing");
const count = document.getElementById("drawing-count");
const state = {
  cursor: "0",
  held: new Set(),
  messages: 0,
  model: null,
  viewer: null,
  busy: false,
};

function say(text) {
  if (count) {
    count.textContent = text;
  }
}

function address(since) {
  return `/api/vectors?${new URLSearchParams({ room: stage.dataset.room, since })}`;
}

// The rows of an answer not drawn yet, as one Float32Array (the answer is little-endian float32,
// base64, row after row; an id already held, say after a reload of the data, is skipped).
function fresh(answer) {
  const raw = atob(answer.vectors);
  const view = new DataView(Uint8Array.from(raw, (c) => c.codePointAt(0)).buffer);
  const dim = answer.dimension;
  const ids = [];
  const values = [];
  answer.ids.forEach((id, row) => {
    if (state.held.has(id)) {
      return;
    }
    ids.push(id);
    for (let j = 0; j < dim; j += 1) {
      values.push(view.getFloat32((row * dim + j) * 4, true));
    }
  });
  return { ids, vectors: Float32Array.from(values) };
}

function dataSet(answer, part, op) {
  const set = {
    schema_version: 1,
    kind: "embeddings-tumbler/data",
    op,
    model: answer.model,
    dimension: answer.dimension,
    count: part.ids.length,
    text_included: false,
    vectors: part.vectors,
    points: part.ids.map((id) => ({ id, label: "" })),
  };
  if (op === "replace") {
    set.provenance = {
      source: "the messages of one culture-chat room",
      producer: "culture-chat embed",
      synthetic: false,
      seed: null,
      limitations: ["a message is drawn once the embed program has embedded it"],
      uncertain: [],
      endpoint: "model gateway",
    };
  }
  return set;
}

function show(answer) {
  const part = fresh(answer);
  const op = state.held.size === 0 && state.cursor === "0" ? "replace" : "append";
  if (op === "replace" || part.ids.length > 0) {
    const result = state.viewer.update(dataSet(answer, part, op));
    if (!result.ok) {
      say(`The drawing refused the vectors: ${result.message}`);
      return false;
    }
  }
  part.ids.forEach((id) => state.held.add(id));
  state.cursor = answer.cursor;
  state.messages = answer.messages;
  const drawn = state.held.size;
  const older = answer.not_drawn > 0 ? ` ${answer.not_drawn} older messages are not drawn.` : "";
  if (drawn === 0) {
    const why =
      state.messages === 0
        ? "This room has no messages yet."
        : `None of this room's ${state.messages} latest messages has a vector.`;
    say(
      `Nothing to draw yet. ${why} Vectors are made by the embed program, ` +
        "which the node's operator turns on for a room.",
    );
    return true;
  }
  say(`${drawn} of ${state.messages} messages drawn, embedded by ${answer.model}.${older}`);
  return true;
}

// Whether the answer's vectors are of the model the drawing holds. When not, the drawing is
// forgotten so the next read starts from the beginning and replaces it.
function sameModel(answer) {
  if (state.model === null || answer.model === state.model) {
    state.model = answer.model;
    return true;
  }
  state.model = null;
  state.cursor = "0";
  state.held.clear();
  return false;
}

// Read from the cursor on until the program says there is no more, or an answer does not move
// the cursor on. A change of model starts the reading over once (``again``).
async function read(again = true) {
  const before = state.cursor;
  const response = await fetch(address(before), {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    const later = response.status === 429 ? " (too many requests)" : "";
    say(`The vectors could not be read${later}. The page tries again in a moment.`);
    return;
  }
  const answer = await response.json();
  if (!sameModel(answer)) {
    if (again) {
      await read(false); // from the start, with the new model's vectors only
    }
    return;
  }
  if (show(answer) && answer.more === true && answer.cursor !== before) {
    await read(again); // the next part starts after the last row of this one
  }
}

async function poll() {
  if (state.busy || document.hidden) {
    return;
  }
  state.busy = true;
  try {
    await read();
  } catch {
    say("The vectors could not be read. The page tries again in a moment.");
  } finally {
    state.busy = false;
  }
}

function start() {
  const tumbler = globalThis.EmbeddingsTumbler;
  if (!stage || !tumbler) {
    say("The drawing could not be loaded.");
    return;
  }
  state.viewer = tumbler.mount(stage, { searchPanel: false, masthead: false });
  void poll();
  setInterval(() => {
    void poll();
  }, POLL_MS);
  document.addEventListener("visibilitychange", () => {
    void poll(); // a page opened while not shown has read nothing yet
  });
}

start();
