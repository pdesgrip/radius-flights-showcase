import { test, expect } from '@playwright/test';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import { assertDemoServer, DEMO_MARK, NotADemoServerError } from '../support/demoGuard';

/**
 * Proves the guard in global-setup.ts: it lets a demo server through and
 * stops the run on anything else. Fake servers (node:http) stand in for the
 * three cases, so the proof does not need a second Python process.
 */
type Handler = (req: http.IncomingMessage, res: http.ServerResponse) => void;

async function serve(handler: Handler): Promise<{ url: string; close: () => Promise<void> }> {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    close: () => new Promise<void>((resolve, reject) => server.close((err) => (err ? reject(err) : resolve()))),
  };
}

const page = (html: string): Handler => (req, res) => {
  if (req.url === '/healthz') {
    res.writeHead(200, { 'content-type': 'application/json' }).end('{"status":"ok"}');
  } else {
    res.writeHead(200, { 'content-type': 'text/html' }).end(html);
  }
};

test.describe('the demo guard (global setup)', () => {
  test('accepts a server whose page is marked as the demo', async () => {
    const fake = await serve(page(`<!DOCTYPE html><html lang="en" ${DEMO_MARK}><body>demo</body></html>`));
    try {
      await expect(assertDemoServer(fake.url)).resolves.toBeUndefined();
    } finally {
      await fake.close();
    }
  });

  test('refuses a server whose page is not marked as the demo', async () => {
    const fake = await serve(page('<!DOCTYPE html><html lang="en"><body>not the demo</body></html>'));
    try {
      await expect(assertDemoServer(fake.url)).rejects.toThrow(NotADemoServerError);
      await expect(assertDemoServer(fake.url)).rejects.toThrow(/NOT in demo mode/);
    } finally {
      await fake.close();
    }
  });

  test('refuses a server behind a beta gate, naming the cause', async () => {
    const fake = await serve((req, res) => {
      if (req.url === '/healthz') res.writeHead(200).end('{"status":"ok"}');
      else res.writeHead(401, { 'www-authenticate': 'Basic realm="beta"' }).end();
    });
    try {
      await expect(assertDemoServer(fake.url)).rejects.toThrow(/BETA_PASSWORD/);
    } finally {
      await fake.close();
    }
  });

  test('refuses when there is no healthy server at all', async () => {
    const fake = await serve((_req, res) => res.writeHead(503).end());
    try {
      await expect(assertDemoServer(fake.url)).rejects.toThrow(/healthz answered 503/);
    } finally {
      await fake.close();
    }
  });

  test('the server under test passes the same guard', async ({ baseURL }) => {
    expect(baseURL).toBeTruthy();
    await expect(assertDemoServer(baseURL as string)).resolves.toBeUndefined();
  });
});
