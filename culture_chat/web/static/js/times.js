// Times: the server writes them in UTC; the page shows them in the reader's own time.

export function localTimes(root) {
  root.querySelectorAll("time[datetime]").forEach((node) => {
    const when = new Date(node.getAttribute("datetime"));
    if (Number.isNaN(when.getTime())) {
      return;
    }
    node.textContent = when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    node.title = when.toLocaleString();
  });
}
