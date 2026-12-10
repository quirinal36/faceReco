import { expect, test } from './fixtures';

const FRAME = Buffer.concat([
  Buffer.from('--frame\r\nContent-Type: image/jpeg\r\n\r\n'),
  Buffer.from([0xff, 0xd8, 0xff, 0xd9]),
  Buffer.from('\r\n--frame--\r\n'),
]);

function mockStats(page) {
  return page.route('**/api/camera/stats', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      faces_detected: 0, faces_recognized: 0, fps: 30, recognized_faces: [], recent_checkins: [],
    }),
  }));
}

test('reconnects by itself when the camera stream ends instead of freezing', async ({ page }) => {
  let requests = 0;
  await page.route('**/api/camera/stream', (route) => {
    requests += 1;
    return route.fulfill({
      status: 200,
      contentType: 'multipart/x-mixed-replace; boundary=frame',
      body: FRAME,
    });
  });
  await mockStats(page);

  await page.goto('/');
  await expect(page.locator('img[alt="Camera Stream"]')).toHaveAttribute('src', /^blob:/);
  await expect.poll(() => requests, { timeout: 5000 }).toBeGreaterThanOrEqual(2);
  await expect(page.getByText('카메라 연결이 끊겼습니다')).toHaveCount(0);
  await expect(page.getByText('LIVE')).toBeVisible();
});

test('shows the reconnecting overlay while the stream is down and clears it on recovery', async ({ page }) => {
  let available = false;
  await page.route('**/api/camera/stream', (route) => (available
    ? route.fulfill({ status: 200, contentType: 'multipart/x-mixed-replace; boundary=frame', body: FRAME })
    : route.fulfill({ status: 503, contentType: 'application/json', body: '{}' })));
  await mockStats(page);

  await page.goto('/');
  const overlay = page.getByText('카메라 연결이 끊겼습니다. 자동으로 다시 연결하는 중입니다…');
  await expect(overlay).toBeVisible();

  available = true;
  await expect(overlay).toHaveCount(0, { timeout: 15000 });
  await expect(page.locator('img[alt="Camera Stream"]')).toHaveAttribute('src', /^blob:/);
});
