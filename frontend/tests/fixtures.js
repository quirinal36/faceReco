import { expect, test as base } from '@playwright/test';

export const SYNTHETIC_OPERATOR_TOKEN = 'synthetic-playwright-operator-token-00000000';

export const test = base.extend({
  syntheticOperatorSession: [async ({ page }, use) => {
    await page.addInitScript((token) => {
      sessionStorage.setItem('facereco.auth.token', token);
      sessionStorage.setItem('facereco.auth.role', 'operator');
    }, SYNTHETIC_OPERATOR_TOKEN);

    await page.route('**/api/auth/whoami', async (route) => {
      const authorization = route.request().headers().authorization;
      await route.fulfill({
        status: authorization === `Bearer ${SYNTHETIC_OPERATOR_TOKEN}` ? 200 : 401,
        contentType: 'application/json',
        body: JSON.stringify(
          authorization === `Bearer ${SYNTHETIC_OPERATOR_TOKEN}`
            ? { role: 'operator' }
            : { detail: 'Authentication required' },
        ),
      });
    });

    await page.route('**/api/camera/release', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true }),
    }));
    await page.route('**/api/camera/reopen', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true }),
    }));
    await page.route('**/api/edu/students*', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        students: [
          { id: 'student-1', name: '테스트 사용자', school: '테스트중', grade: '중2', status: 'active', face_registered: false, sample_count: 0 },
          { id: 'student-2', name: '등록된 학생', school: null, grade: null, status: 'active', face_registered: true, face_id: 'person_x', sample_count: 2 },
        ],
        total: 2,
        face_registered_count: 1,
      }),
    }));
    await page.route('**/api/edu/roster*', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        date: '2026-11-20', weekday: 5, expected_count: 1, checked_in_count: 0, not_yet_count: 1,
        rows: [{ enrollment_id: 'e1', student_id: 'student-1', name: '테스트 사용자', subject: '수학', teacher: '선생님',
          start_time: '14:00', duration_minutes: 100, checked_in_at: null, source: null, face_registered: false }],
        extras: [],
      }),
    }));

    await use();
  }, { auto: true }],
});

export { expect };
