// The drawing of a room: the vectors of its messages, drawn by the cited embeddings-tumbler
// script (vendor/embeddings-tumbler.js, loaded before this module). The program's /api/vectors
// gives ids and numbers only, for the messages the person's own node session returned; no
// message text reaches the drawing (every point's label is empty). The full set is read first,
// then what the embed program writes is appended, every POLL_MS while the page is shown.

const POLL_MS = 15000;
const stage = document.getElementById("drawing");
const count = document.getElementById("drawing-count");
const state = { cursor: "0", held: new Set(), messages: 0, viewer: null, busy: false };

function say(text) {
  if (count) {
    count.textContent = text;
  }
}

function address(since) {
  return `/api/vectors?${new URLSearchParams({ room: stage.dataset.room, since })}`;
}

// The rows of an answer not drawn yet, as one Float32Array (the answer is little-endian float32,
// base64, row after row; "since" is inclusive, so an answer may repeat ids already held).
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
  say(`${drawn} of ${state.messages} messages drawn, embedded by ${answer.model}.`);
  return true;
}

// Read from the cursor on until the program says there is no more.
async function read() {
  const response = await fetch(address(state.cursor), {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    say("The vectors could not be read. The page tries again in a moment.");
    return;
  }
  const answer = await response.json();
  if (show(answer) && answer.more === true) {
    await read(); // the next part starts where this one ended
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
}

start();
