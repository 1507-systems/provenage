/**
 * The one structured log line per request (Workers Logs is on, invocation logs are off; see wrangler.toml).
 *
 * Privacy contract, enforced by tests: the line never holds the visitor IP, cookies, authorization, the
 * query string, any header other than a 200-character-truncated user-agent, or exception messages. The path
 * is not repeated: Cloudflare attaches the request url and path to each event itself.
 *
 * Synchronous and wrapped in try/catch, so it can never break or delay a response.
 */

export type RouteClass = 'index' | 'calendar' | 'mix' | 'other';

/** Only these error class names are ever logged; anything else becomes 'Other'. */
const ERROR_CLASSES = new Set(['Error', 'TypeError', 'RangeError', 'SyntaxError', 'URIError', 'DOMException']);

export function routeClass(pathname: string): RouteClass {
  if (pathname === '/calendar/index.json') return 'index';
  if (pathname.startsWith('/calendar/')) return 'calendar';
  if (pathname.startsWith('/mix/')) return 'mix';
  return 'other';
}

export function errorClass(e: unknown): string {
  const name = e instanceof Error ? e.name : '';
  return ERROR_CLASSES.has(name) ? name : 'Other';
}

function outcome(status: number, thrown: boolean): string {
  if (thrown) return 'error';
  if (status === 304) return 'not_modified';
  if (status >= 200 && status < 300) return 'ok';
  if (status === 404) return 'not_found';
  if (status === 405) return 'method_not_allowed';
  if (status === 503) return 'unavailable';
  return status >= 500 ? 'error' : 'other';
}

export interface LogInput {
  request: Request;
  pathname: string;
  status: number;
  startedAt: number;
  thrown?: string; // error class name, from errorClass()
}

export function logRequest(i: LogInput): void {
  try {
    const ua = i.request.headers.get('User-Agent');
    const line = {
      event: 'request',
      method: i.request.method.slice(0, 16),
      route: routeClass(i.pathname),
      status: i.status,
      ms: Math.max(0, Date.now() - i.startedAt),
      outcome: outcome(i.status, i.thrown !== undefined),
      conditional: i.request.headers.has('If-None-Match') || i.request.headers.has('If-Modified-Since'),
      error: i.thrown,
      ua: ua === null ? undefined : ua.slice(0, 200),
    };
    console.log(JSON.stringify(line));
  } catch {
    // Logging must never affect the response.
  }
}
