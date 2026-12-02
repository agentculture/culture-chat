// Server-sent events, read from a fetch body: the text/event-stream format, parsed by hand.
// Lines end with "\n" (a "\r" before it is dropped); a blank line ends an event; a line that
// starts with ":" is a comment (the server's keep-alive); "field: value" sets a field.

export class EventParser {
  constructor() {
    this.buffer = "";
    this.reset();
  }

  reset() {
    this.name = "message";
    this.data = [];
    this.id = null;
  }

  // Feed a decoded chunk; returns the events it completed, as {event, data, id}.
  feed(chunk) {
    this.buffer += chunk;
    const done = [];
    let end = this.buffer.indexOf("\n");
    while (end !== -1) {
      let line = this.buffer.slice(0, end);
      this.buffer = this.buffer.slice(end + 1);
      if (line.endsWith("\r")) {
        line = line.slice(0, -1);
      }
      const event = this.line(line);
      if (event) {
        done.push(event);
      }
      end = this.buffer.indexOf("\n");
    }
    return done;
  }

  line(line) {
    if (line === "") {
      const event = this.data.length
        ? { event: this.name, data: this.data.join("\n"), id: this.id }
        : null;
      this.reset();
      return event;
    }
    if (line.startsWith(":")) {
      return null;
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }
    if (field === "event") {
      this.name = value;
    } else if (field === "data") {
      this.data.push(value);
    } else if (field === "id") {
      this.id = value;
    }
    return null;
  }
}
