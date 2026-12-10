import { useTranslation } from 'react-i18next';
import useAuth from '../auth/useAuth';
import LanguageSwitcher from './LanguageSwitcher';

function Header({ onMenuToggle, menuOpen = false }) {
  const { t } = useTranslation();
  const { logout, role, user } = useAuth();

  return (
    <header className="bg-white shadow-sm">
      <div className="px-3 sm:px-6 py-3 sm:py-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center space-x-3">
            {/* 메뉴 버튼: 접혀 있는 왼쪽 메뉴를 연다 */}
            <button
              type="button"
              onClick={onMenuToggle}
              aria-label={t('nav.openMenu')}
              aria-controls="app-sidebar"
              aria-expanded={menuOpen}
              className="p-2 rounded-lg text-gray-600 hover:bg-gray-100 transition-colors"
            >
              <svg className="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>
            <div className="w-8 h-8 sm:w-10 sm:h-10 bg-blue-500 rounded-lg flex items-center justify-center">
              <svg
                className="w-5 h-5 sm:w-6 sm:h-6 text-white"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"
                />
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z"
                />
              </svg>
            </div>
            <h1 className="text-lg sm:text-2xl font-bold text-gray-800">{t('app.title')}</h1>
          </div>
          <div className="flex items-center space-x-2 sm:space-x-4">
            <span className="hidden text-sm text-gray-500 sm:inline">
              {user
                ? t('auth.signedInAs', { name: user.name, role: t(`auth.staffRoles.${user.role}`, { defaultValue: user.role }) })
                : t(`auth.roles.${role}`)}
            </span>
            <LanguageSwitcher />
            <button
              type="button"
              onClick={logout}
              className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm text-gray-700 transition-colors hover:bg-gray-100"
            >
              {t('auth.signOut')}
            </button>
          </div>
        </div>
      </div>
    </header>
  );
}

export default Header;
