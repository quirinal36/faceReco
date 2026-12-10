import { expect, test } from './fixtures';

// 카메라 스트림과 stats 를 가짜로 흘려 "인식 → 확인 → 등록 → 3초 뒤 초기 화면" 흐름을 본다.
async function mockCamera(page, getPrompt) {
  await page.route('**/api/camera/stream', (route) => route.fulfill({
    status: 200,
    contentType: 'multipart/x-mixed-replace; boundary=frame',
    body: Buffer.concat([
      Buffer.from('--frame\r\nContent-Type: image/jpeg\r\n\r\n'),
      Buffer.from([0xff, 0xd8, 0xff, 0xd9]),
      Buffer.from('\r\n--frame--\r\n'),
    ]),
  }));
  await page.route('**/api/camera/stats', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      faces_detected: 1, faces_recognized: 1, fps: 30, recognized_faces: [], recent_checkins: [],
      checkin_prompt: getPrompt(),
    }),
  }));
}

for (const person of [
  { kind: 'student', name: '김준희', ask: '출석 등록 할까요?', done: '출석이 등록되었습니다.' },
  { kind: 'teacher', name: 'leehg', ask: '출근 등록 할까요?', done: '출근이 등록되었습니다.' },
]) {
  test(`${person.kind}: greets, confirms, then returns to the idle screen`, async ({ page }) => {
    let status = 'ready';
    const confirmed = [];
    await mockCamera(page, () => ({ face_id: 'face-1', name: person.name, kind: person.kind, status }));
    await page.route('**/api/checkin/confirm', (route) => {
      confirmed.push(route.request().postDataJSON());
      status = 'already';
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, outcome: 'recorded', kind: person.kind, name: person.name }),
      });
    });

    await page.goto('/');
    const panel = page.getByTestId('checkin-panel');
    await expect(panel).toContainText(`${person.name} 님 안녕하세요.`);
    await expect(panel).toContainText(person.ask);

    await panel.getByRole('button', { name: '확인' }).click();
    await expect(panel).toContainText(person.done);
    expect(confirmed).toEqual([{ face_id: 'face-1' }]);

    // 같은 사람이 계속 서 있어도 3초 뒤에는 초기 화면으로 돌아간다.
    await expect(panel).toHaveAttribute('data-view', 'idle', { timeout: 5000 });
    await expect(panel).toContainText('카메라에 가까이 오세요.');
    await expect(panel).toContainText('얼굴을 인식해 출석을 등록합니다.');
    await expect(panel.getByRole('button')).toHaveCount(0);
  });
}

test('shows the idle screen when nobody is recognized and a failure message when saving fails', async ({ page }) => {
  let prompt = null;
  await mockCamera(page, () => prompt);
  await page.route('**/api/checkin/confirm', (route) => route.fulfill({
    status: 409, contentType: 'application/json', body: JSON.stringify({ detail: 'gone' }),
  }));

  await page.goto('/');
  const panel = page.getByTestId('checkin-panel');
  await expect(panel).toHaveAttribute('data-view', 'idle');
  await expect(panel).toContainText('카메라에 가까이 오세요.');

  prompt = { face_id: 'face-1', name: '김준희', kind: 'student', status: 'ready' };
  await panel.getByRole('button', { name: '확인' }).click();
  await expect(panel).toContainText('등록하지 못했어요.');
  // 실패한 뒤에는 다시 누를 수 있도록 안내가 돌아온다.
  await expect(panel.getByRole('button', { name: '확인' })).toBeVisible({ timeout: 5000 });
});

test('the side menu stays folded until the menu button is pressed', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mockCamera(page, () => null);
  await page.goto('/');
  const studentsLink = page.locator('nav a[href="/students"]');
  const menuButton = page.getByRole('button', { name: '메뉴 열기' });

  await expect(menuButton).toHaveAttribute('aria-expanded', 'false');
  await expect(studentsLink).not.toBeInViewport();

  await menuButton.click();
  await expect(studentsLink).toBeInViewport();
  await studentsLink.click();
  await expect(page).toHaveURL(/\/students$/);
  await expect(studentsLink).not.toBeInViewport();

  await menuButton.click();
  await expect(studentsLink).toBeInViewport();
  await page.keyboard.press('Escape');
  await expect(studentsLink).not.toBeInViewport();
});

async function mockUnknownCamera(page, getFaces) {
  await page.route('**/api/camera/stream', (route) => route.fulfill({
    status: 200,
    contentType: 'multipart/x-mixed-replace; boundary=frame',
    body: Buffer.concat([
      Buffer.from('--frame\r\nContent-Type: image/jpeg\r\n\r\n'),
      Buffer.from([0xff, 0xd8, 0xff, 0xd9]),
      Buffer.from('\r\n--frame--\r\n'),
    ]),
  }));
  let polls = 0;
  await page.route('**/api/camera/stats', (route) => {
    polls += 1;
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        faces_detected: 1, faces_recognized: 0, fps: 30, recent_checkins: [], checkin_prompt: null,
        recognized_faces: getFaces(),
      }),
    });
  });
  return () => polls;
}

const UNKNOWN = [{ name: 'Unknown', confidence: null }];

test('asks an unrecognized person to register after 5 seconds and opens registration on yes', async ({ page }) => {
  const polls = await mockUnknownCamera(page, () => UNKNOWN);
  await page.goto('/');
  const panel = page.getByTestId('checkin-panel');

  await expect(panel).toHaveAttribute('data-view', 'register', { timeout: 10000 });
  expect(polls()).toBeGreaterThanOrEqual(15); // 250ms polling for ~5s
  await expect(panel).toContainText('얼굴 인식 등록을 하러 가시겠습니까?');

  await panel.getByRole('button', { name: '예' }).click();
  await expect(page).toHaveURL(/\/register$/);
});

test('"no" dismisses the question until that person leaves the camera', async ({ page }) => {
  let faces = UNKNOWN;
  await mockUnknownCamera(page, () => faces);
  await page.goto('/');
  const panel = page.getByTestId('checkin-panel');

  await expect(panel).toHaveAttribute('data-view', 'register', { timeout: 10000 });
  await panel.getByRole('button', { name: '아니요' }).click();
  await expect(panel).toHaveAttribute('data-view', 'idle');
  await page.waitForTimeout(6500);
  await expect(panel).toHaveAttribute('data-view', 'idle');

  faces = [];
  await page.waitForTimeout(1500);
  faces = UNKNOWN;
  await expect(panel).toHaveAttribute('data-view', 'register', { timeout: 10000 });
});
