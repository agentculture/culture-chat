// Text a person typed and did not send, kept when the page fetches itself again.
// A refresh replaces the message list, and with it every answer form of a run's question; it
// replaces the message box when the person may no longer post. Before the swap the text of every
// field is taken; after it, each text goes back into the field of the same id. A text whose
// field is gone (a grant made read-only, a thread closed, a question that takes no answer any
// more) is shown below the page's main column, read-only, so the person can copy it.

const HOLDER = "unsent";

function fields() {
  return [...document.querySelectorAll("textarea[id]:not([readonly])")];
}

function holder() {
  let node = document.getElementById(HOLDER);
  if (!node) {
    node = document.createElement("section");
    node.id = HOLDER;
    node.className = "unsent";
    node.setAttribute("aria-label", "Text that was not sent");
    const title = document.createElement("p");
    title.textContent = "Not sent. Your text is kept here so you can copy it.";
    node.append(title);
    document.getElementById("main")?.append(node);
  }
  return node;
}

function showUnsent(text) {
  const box = document.createElement("textarea");
  box.readOnly = true;
  box.rows = 2;
  box.setAttribute("aria-label", "Text that was not sent");
  box.value = text;
  holder().append(box);
}

// Call before a swap; call what it returns after the swap.
export function keepDrafts() {
  const active = document.activeElement;
  const focused = active instanceof HTMLTextAreaElement ? active.id : "";
  const kept = fields()
    .filter((field) => field.value !== "")
    .map((field) => ({
      id: field.id,
      field,
      text: field.value,
      start: field.selectionStart,
      end: field.selectionEnd,
    }));
  return () => {
    kept.forEach((draft) => {
      const now = document.getElementById(draft.id);
      if (!(now instanceof HTMLTextAreaElement)) {
        showUnsent(draft.text);
        return;
      }
      if (now !== draft.field) {
        now.value = draft.text;
        now.setSelectionRange(draft.start, draft.end);
      }
      if (draft.id === focused && document.activeElement !== now) {
        now.focus({ preventScroll: true });
      }
    });
  };
}
