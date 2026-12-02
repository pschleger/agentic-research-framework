// Requests to the page's own server.

export class RequestFailed extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// The JSON at `path`. A request the server refuses or does not answer throws
// RequestFailed with the server's own message when it gave one.
export async function api(path) {
  let response;
  try {
    response = await fetch(path, { headers: { Accept: "application/json" } });
  } catch {
    throw new RequestFailed(0, "The server does not answer. Start it again with arf-ui.");
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    throw new RequestFailed(response.status,
      body?.error ?? `The server answered with HTTP status ${response.status}.`);
  }
  return body;
}
