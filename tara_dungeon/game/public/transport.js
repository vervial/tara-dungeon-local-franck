const CSRF = document.querySelector("meta[name=csrf-token]").content;

export async function api(path, data, viewerVersion) {
  const headers = { "Content-Type": "application/json", "X-TARA-CSRF": CSRF };
  if (path === "action") {
    headers["X-TARA-Version"] = viewerVersion;
    headers["X-TARA-Request"] = crypto.randomUUID();
  }
  let response;
  try {
    response = await fetch(
      "/api/" + path,
      data === undefined
        ? {}
        : { method: "POST", headers, body: JSON.stringify(data) },
    );
  } catch (error) {
    throw Error(
      "Connection lost. Refresh state before choosing again; the last action may have resolved.",
    );
  }
  let result;
  try {
    result = await response.json();
  } catch {
    result = { error: response.statusText || `HTTP ${response.status}` };
  }
  if (result.observation)
    result.observation.viewer_version = result.viewer_version;
  if (!response.ok) {
    const error = Error(result.error || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return result;
}
