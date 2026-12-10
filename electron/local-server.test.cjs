const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { startLocalServer } = require('./local-server.cjs');

test('local PIN translation, token passthrough, and failed attempt limit', async () => {
  const received = [];
  const backend = http.createServer((req, res) => {
    received.push(req.headers.authorization);
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ role: 'operator' }));
  });
  await new Promise(resolve => backend.listen(0, '127.0.0.1', resolve));
  const proxy = await startLocalServer(__dirname, backend.address().port, {
    pin: '142536', operatorToken: 'private-backend-token',
  });
  const request = token => fetch(`http://127.0.0.1:${proxy.address().port}/api/auth/whoami`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  try {
    assert.equal((await request('142536')).status, 200);
    assert.equal(received.at(-1), 'Bearer private-backend-token');
    await request('existing-token');
    assert.equal(received.at(-1), 'Bearer existing-token');
    await request();
    assert.equal(received.at(-1), undefined);
    for (let i = 0; i < 5; i++) assert.equal((await request('000000')).status, 401);
    assert.equal((await request('142536')).status, 429);
    assert.equal(received.length, 3);
  } finally {
    await Promise.all([new Promise(resolve => proxy.close(resolve)), new Promise(resolve => backend.close(resolve))]);
  }
});
