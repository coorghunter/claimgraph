const configuredApiUrl = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
export const API_BASE_URL = (configuredApiUrl || "http://localhost:8000").replace(
  /\/+$/,
  "",
);

let accessToken: string | null = null;

export const accessTokenStore = {
  get(): string | null {
    return accessToken;
  },
  set(token: string): void {
    accessToken = token;
  },
  clear(): void {
    accessToken = null;
  },
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type ApiRequestInit = RequestInit & {
  anonymous?: boolean;
};

export async function apiRequest<T>(
  path: string,
  init: ApiRequestInit = {},
): Promise<T> {
  const response = await apiFetch(path, init, "application/json");

  if (response.status === 204) {
    return undefined as T;
  }

  await ensureSuccess(response);
  const responseText = await response.text();
  if (!responseText) return undefined as T;
  try {
    return JSON.parse(responseText) as T;
  } catch {
    throw new ApiError("The API returned an invalid response.", response.status);
  }
}

export async function apiRequestBlob(
  path: string,
  init: ApiRequestInit = {},
): Promise<Blob> {
  const response = await apiFetch(path, init, "application/pdf,image/jpeg");
  await ensureSuccess(response);
  return response.blob();
}

export function apiUpload<T>(
  path: string,
  body: FormData,
  onProgress: (percentage: number) => void,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `${API_BASE_URL}${normalizePath(path)}`);
    request.withCredentials = false;
    request.setRequestHeader("Accept", "application/json");
    const token = accessTokenStore.get();
    if (token) {
      request.setRequestHeader("Authorization", `Bearer ${token}`);
    }
    request.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable || event.total <= 0) return;
      onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
    });
    request.addEventListener("load", () => {
      if (request.status < 200 || request.status >= 300) {
        let payload: unknown;
        if (request.responseText) {
          try {
            payload = JSON.parse(request.responseText) as unknown;
          } catch {
            reject(
              new ApiError(
                "The API returned an invalid response.",
                request.status,
              ),
            );
            return;
          }
        }
        reject(
          new ApiError(getErrorMessage(payload, request.status), request.status),
        );
        return;
      }

      if (!request.responseText) {
        resolve(undefined as T);
        return;
      }
      try {
        resolve(JSON.parse(request.responseText) as T);
      } catch {
        reject(
          new ApiError(
            "The API returned an invalid response.",
            request.status,
          ),
        );
      }
    });
    request.addEventListener("error", () => {
      reject(new ApiError("Could not reach the API. Check the connection.", 0));
    });
    request.addEventListener("abort", () => {
      reject(new DOMException("The upload was aborted.", "AbortError"));
    });
    request.send(body);
  });
}

async function apiFetch(
  path: string,
  init: ApiRequestInit,
  accept: string,
): Promise<Response> {
  const { anonymous = false, headers: requestHeaders, ...requestInit } = init;
  const headers = new Headers(requestHeaders);
  headers.set("Accept", accept);

  if (
    requestInit.body !== undefined &&
    !(requestInit.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const token = accessTokenStore.get();
  if (!anonymous && token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  return fetch(`${API_BASE_URL}${normalizePath(path)}`, {
    ...requestInit,
    headers,
    cache: "no-store",
    credentials: "omit",
  });
}

async function ensureSuccess(response: Response): Promise<void> {
  if (response.ok) return;
  const responseText = await response.text();
  let payload: unknown;
  if (responseText) {
    try {
      payload = JSON.parse(responseText) as unknown;
    } catch {
      throw new ApiError(
        "The API returned an invalid response.",
        response.status,
      );
    }
  }

  throw new ApiError(getErrorMessage(payload, response.status), response.status);
}

function normalizePath(path: string): string {
  return path.startsWith("/") ? path : `/${path}`;
}

function getErrorMessage(payload: unknown, status: number): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  return `Request failed with status ${status}.`;
}
