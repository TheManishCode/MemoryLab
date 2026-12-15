/** The Content-Security-Policy, built per request. Production has no 'unsafe-inline' and no 'unsafe-eval': scripts and styles
 *  run only with this request's nonce ('strict-dynamic' lets the nonced bootstrap load Next's chunks). Development adds
 *  'unsafe-eval' because React's dev tooling needs it; a test pins that production never does. */

export interface CspOptions {
  nonce: string;
  dev: boolean;
  apiOrigin: string; // where signed frame/export URLs and the WebSocket live
  objectOrigin?: string; // the bucket a presigned frame/export URL points at, when the store is an S3 bucket (BLOCKED B-2)
  wsOrigin: string;
  reportUri?: string;
  upgrade?: boolean; // upgrade-insecure-requests: only where the site itself is https (on http://localhost it would turn the API's http frame URLs into https)
}

export function buildCsp({ nonce, dev, apiOrigin, objectOrigin, wsOrigin, reportUri, upgrade = !dev }: CspOptions): string {
  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    "script-src": ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'", ...(dev ? ["'unsafe-eval'"] : [])],
    "style-src": ["'self'", `'nonce-${nonce}'`],
    // With a bucket backend the API answers a frame request with a 302 to a presigned URL on the bucket's own origin,
    // so that origin has to be allowed here or every frame is blocked and the run view is silently empty.
    "img-src": ["'self'", "data:", apiOrigin, ...(objectOrigin ? [objectOrigin] : [])],
    "font-src": ["'self'"],
    "connect-src": ["'self'", wsOrigin, ...(dev ? ["ws://localhost:*"] : [])],
    "media-src": ["'none'"],
    "object-src": ["'none'"],
    "frame-src": ["'none'"],
    "worker-src": ["'none'"],
    "manifest-src": ["'self'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };
  if (upgrade) directives["upgrade-insecure-requests"] = [];
  if (reportUri) directives["report-uri"] = [reportUri];
  return Object.entries(directives)
    .map(([name, values]) => [name, ...values].join(" "))
    .join("; ");
}

export function newNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}
