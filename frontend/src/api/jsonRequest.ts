/** Shared JSON `POST` transport leaving response decoding and error policy to each endpoint. */

type JsonRequestOptions = {
  headers?: Record<string, string>;
  signal?: AbortSignal;
};

/** Send a `POST` request with a JSON-serialized body and `Content-Type: application/json`. */
async function postJson(
  url: string,
  body: unknown,
  { headers = {}, signal }: JsonRequestOptions = {},
): Promise<Response> {
  return fetch(url, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export { postJson };
