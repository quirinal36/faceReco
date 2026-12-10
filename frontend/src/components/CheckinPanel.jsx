import { useTranslation } from 'react-i18next';

// 학생이 직접 보는 출석 안내 패널. 큰 글씨와 큰 버튼 하나만 둔다.
// view: idle | prompt | already | unmapped | done | failed | register
const tone = {
  idle: 'from-sky-50 to-indigo-50 border-sky-100',
  prompt: 'from-amber-50 to-orange-50 border-amber-200',
  already: 'from-emerald-50 to-teal-50 border-emerald-200',
  unmapped: 'from-slate-50 to-gray-100 border-gray-200',
  done: 'from-emerald-50 to-green-100 border-emerald-200',
  failed: 'from-rose-50 to-red-50 border-rose-200',
  register: 'from-violet-50 to-purple-50 border-violet-200',
};

const emoji = {
  idle: '📷',
  prompt: '👋',
  already: '😊',
  unmapped: '🙋',
  done: '🎉',
  failed: '😢',
  register: '🤔',
};

function CheckinPanel({
  view, name, kind = 'student', submitting = false, onConfirm, onRegisterYes, onRegisterNo,
}) {
  const { t } = useTranslation();
  const key = kind === 'teacher' ? 'teacher' : 'student';

  let title;
  let body;
  if (view === 'prompt') {
    title = t('dashboard.kiosk.hello', { name });
    body = t(`dashboard.kiosk.ask.${key}`);
  } else if (view === 'done') {
    title = t(`dashboard.kiosk.done.${key}`);
    body = t('dashboard.kiosk.doneHint');
  } else if (view === 'already') {
    title = t('dashboard.kiosk.hello', { name });
    body = t(`dashboard.kiosk.already.${key}`);
  } else if (view === 'unmapped') {
    title = t('dashboard.kiosk.hello', { name });
    body = t('dashboard.kiosk.unmapped');
  } else if (view === 'failed') {
    title = t('dashboard.kiosk.failed');
    body = t('dashboard.kiosk.failedHint');
  } else if (view === 'register') {
    title = t('dashboard.kiosk.register.title');
    body = t('dashboard.kiosk.register.ask');
  } else {
    title = t('dashboard.kiosk.idleTitle');
    body = t('dashboard.kiosk.idleBody');
  }

  return (
    <section
      data-testid="checkin-panel"
      data-view={view}
      aria-live="polite"
      className={`flex h-full min-h-[16rem] flex-col items-center justify-center gap-4 rounded-3xl border-2 bg-gradient-to-br p-6 text-center transition-colors duration-300 ${tone[view] || tone.idle}`}
    >
      <div
        aria-hidden="true"
        className={`text-6xl sm:text-7xl ${view === 'idle' ? 'animate-pulse' : ''} ${view === 'prompt' || view === 'done' ? 'animate-bounce' : ''}`}
      >
        {emoji[view] || emoji.idle}
      </div>
      <p className="break-keep text-2xl font-extrabold leading-snug text-gray-800 sm:text-3xl">{title}</p>
      <p className="break-keep text-lg font-medium text-gray-600 sm:text-xl">{body}</p>
      {view === 'prompt' && (
        <button
          type="button"
          onClick={onConfirm}
          disabled={submitting}
          className="mt-2 w-full max-w-xs rounded-2xl bg-orange-500 px-8 py-5 text-2xl font-extrabold text-white shadow-lg transition hover:bg-orange-600 focus:outline-none focus-visible:ring-4 focus-visible:ring-orange-300 active:scale-95 disabled:cursor-wait disabled:opacity-60"
        >
          {submitting ? t('dashboard.kiosk.submitting') : t('dashboard.kiosk.confirm')}
        </button>
      )}
      {view === 'register' && (
        <div className="mt-2 flex w-full max-w-sm gap-3">
          <button
            type="button"
            onClick={onRegisterNo}
            className="flex-1 rounded-2xl border-2 border-gray-300 bg-white px-6 py-5 text-2xl font-extrabold text-gray-600 shadow transition hover:bg-gray-50 focus:outline-none focus-visible:ring-4 focus-visible:ring-gray-300 active:scale-95"
          >
            {t('dashboard.kiosk.register.no')}
          </button>
          <button
            type="button"
            onClick={onRegisterYes}
            className="flex-1 rounded-2xl bg-violet-500 px-6 py-5 text-2xl font-extrabold text-white shadow-lg transition hover:bg-violet-600 focus:outline-none focus-visible:ring-4 focus-visible:ring-violet-300 active:scale-95"
          >
            {t('dashboard.kiosk.register.yes')}
          </button>
        </div>
      )}
    </section>
  );
}

export default CheckinPanel;
