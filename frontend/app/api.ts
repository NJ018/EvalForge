const api = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

async function authorizedFetch(
  path: string,
  token: string,
  options: RequestInit = {},
): Promise<Response> {
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`${api}/api/v1${path}`, { ...options, headers });
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new Error(result?.error?.message ?? "The API could not complete the request.");
  }
  return response;
}

export async function request<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  return (await authorizedFetch(path, token, options)).json();
}

export function saveDownload(data: Blob, filename: string) {
  const url = URL.createObjectURL(data);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function download(path: string, token: string, filename: string) {
  const response = await authorizedFetch(path, token);
  saveDownload(await response.blob(), filename);
}

export function post<T>(path: string, token: string, body: object = {}): Promise<T> {
  return request<T>(path, token, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
