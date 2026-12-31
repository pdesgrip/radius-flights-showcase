#!/usr/bin/env node
/**
 * A stand-in for a server that is NOT the demo, for checking the Postman
 * collection's demo guard (scripts/check_postman_guard.sh).
 *
 *   node scripts/postman_guard_stub.js <port> [delay_ms] [host]
 *
 * GET / answers 200 with HTML that carries no data-demo="true" marker, after
 * a delay (default 1500 ms), so a request sent while the guard's probe is
 * still pending is caught too. Every request is logged to stdout the moment
 * it arrives, as "<METHOD> <path>", before any delay. Anything under /api/
 * answers 200 with an empty JSON object: the point is to see whether the
 * request arrives at all, not what it gets back.
 */
const http = require('node:http');

const port = Number(process.argv[2] || 8001);
const delayMs = Number(process.argv[3] || 1500);
const host = process.argv[4] || '127.0.0.1';

const server = http.createServer((req, res) => {
  process.stdout.write(`${req.method} ${req.url}\n`);
  if (req.url === '/' || req.url === '') {
    setTimeout(() => {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end('<!DOCTYPE html><html lang="en"><head><title>not the demo</title></head><body>development</body></html>');
    }, delayMs);
    return;
  }
  if (req.url === '/healthz') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{"status":"ok"}');
    return;
  }
  res.writeHead(200, { 'content-type': 'application/json' });
  res.end('{}');
});

server.listen(port, host, () => {
  process.stdout.write(`listening ${port} delay=${delayMs}\n`);
});
