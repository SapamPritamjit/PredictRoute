import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { DEFAULT_API_TARGET, resolveApiTarget } from './apiProxyTarget.js';

const viteConfigSource = readFileSync(new URL('../../vite.config.js', import.meta.url), 'utf8');

test('defaults the Vite API proxy to the documented FastAPI port', () => {
  assert.equal(resolveApiTarget({}), DEFAULT_API_TARGET);
  assert.equal(DEFAULT_API_TARGET, 'http://127.0.0.1:8000');
});

test('proxies the /api path to the configured FastAPI target', () => {
  assert.match(viteConfigSource, /'\/api': \{ target: apiTarget, changeOrigin: true \}/);
});

test('uses a trimmed PREDICTROUTE_API_TARGET override', () => {
  assert.equal(
    resolveApiTarget({ PREDICTROUTE_API_TARGET: ' https://localhost:9001/ ' }),
    'https://localhost:9001',
  );
});

test('rejects non-HTTP proxy targets', () => {
  assert.throws(
    () => resolveApiTarget({ PREDICTROUTE_API_TARGET: 'file:///tmp/api' }),
    /absolute HTTP or HTTPS URL/,
  );
});
