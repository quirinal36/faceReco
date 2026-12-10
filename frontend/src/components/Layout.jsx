import { useCallback, useState } from 'react';
import { Outlet } from 'react-router-dom';
import Header from './Header';
import Sidebar from './Sidebar';

function Layout() {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const closeSidebar = useCallback(() => setSidebarOpen(false), []);

  return (
    <div className="min-h-screen bg-gray-50">
      <Header menuOpen={sidebarOpen} onMenuToggle={() => setSidebarOpen((open) => !open)} />
      <div className="flex">
        <Sidebar isOpen={sidebarOpen} onClose={closeSidebar} />
        <main className="flex-1 p-3 sm:p-6 w-0 min-w-0">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

export default Layout;
