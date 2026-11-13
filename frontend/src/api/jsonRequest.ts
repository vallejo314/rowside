type JsonRequestOptions = {
  headers?: Record<string, string>;
  signal?: AbortSignal;
};

/** Send JSON while leaving response decoding and error policy to the endpoint. */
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
