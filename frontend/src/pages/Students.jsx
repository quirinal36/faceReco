import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { eduAPI, getHttpStatus } from '../services/api';

const FILTERS = ['all', 'registered', 'unregistered'];

function Students() {
  const { t } = useTranslation();
  const [students, setStudents] = useState([]);
  const [registeredCount, setRegisteredCount] = useState(0);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const fetchStudents = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const response = await eduAPI.getStudents();
      setStudents(response.data.students || []);
      setRegisteredCount(response.data.face_registered_count || 0);
    } catch (requestError) {
      const status = getHttpStatus(requestError);
      setStudents([]);
      setError(status === 503 ? t('students.errors.unavailable') : t('students.errors.failed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    fetchStudents();
  }, [fetchStudents]);

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return students.filter((student) => {
      if (filter === 'registered' && !student.face_registered) return false;
      if (filter === 'unregistered' && student.face_registered) return false;
      if (!needle) return true;
      return [student.name, student.school, student.grade, student.attendance_no]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(needle));
    });
  }, [students, query, filter]);

  return (
    <div className="space-y-4 sm:space-y-6">
      <div>
        <h2 className="text-2xl sm:text-3xl font-bold text-gray-800">{t('students.title')}</h2>
        <p className="text-sm sm:text-base text-gray-600 mt-1 sm:mt-2">{t('students.subtitle')}</p>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:gap-4">
        <div className="bg-white rounded-lg shadow-md p-4 sm:p-6">
          <p className="text-xs sm:text-sm text-gray-600">{t('students.summary.total')}</p>
          <p className="text-xl sm:text-3xl font-bold text-gray-800">{students.length}</p>
        </div>
        <div className="bg-white rounded-lg shadow-md p-4 sm:p-6">
          <p className="text-xs sm:text-sm text-gray-600">{t('students.summary.registered')}</p>
          <p className="text-xl sm:text-3xl font-bold text-green-600">{registeredCount}</p>
        </div>
      </div>

      <div className="bg-white rounded-lg shadow-md p-3 sm:p-4 flex flex-col sm:flex-row gap-3 sm:items-center">
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={t('students.searchPlaceholder')}
          className="flex-1 border rounded-lg px-3 py-2 text-sm sm:text-base focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
        <div className="flex space-x-1 bg-gray-100 rounded-lg p-1">
          {FILTERS.map((option) => (
            <button
              key={option}
              type="button"
              onClick={() => setFilter(option)}
              className={`px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
                filter === option ? 'bg-white text-blue-600 shadow-sm' : 'text-gray-600 hover:text-gray-800'
              }`}
            >
              {t(`students.filters.${option}`)}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={fetchStudents}
          className="px-3 py-2 rounded-lg border border-gray-300 text-sm text-gray-700 hover:bg-gray-100"
        >
          {t('students.refresh')}
        </button>
      </div>

      <div className="bg-white rounded-lg shadow-md overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-gray-500">{t('students.loading')}</div>
        ) : error ? (
          <div role="alert" className="p-8 text-center text-red-600">{error}</div>
        ) : visible.length === 0 ? (
          <div className="p-8 text-center text-gray-500">{t('students.empty')}</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="bg-gray-50">
                <tr>
                  <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">#</th>
                  <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">{t('students.columns.name')}</th>
                  <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase hidden sm:table-cell">{t('students.columns.school')}</th>
                  <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">{t('students.columns.face')}</th>
                  <th className="px-4 py-3 text-right text-xs font-medium text-gray-500 uppercase">{t('students.columns.actions')}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-200">
                {visible.map((student, index) => (
                  <tr key={student.id} className="hover:bg-gray-50">
                    <td className="px-4 py-3 text-sm text-gray-500">{index + 1}</td>
                    <td className="px-4 py-3">
                      <div className="text-sm sm:text-base font-medium text-gray-800">{student.name}</div>
                      <div className="text-xs text-gray-500 sm:hidden">
                        {[student.school, student.grade].filter(Boolean).join(' · ')}
                      </div>
                    </td>
                    <td className="px-4 py-3 text-sm text-gray-600 hidden sm:table-cell">
                      {[student.school, student.grade].filter(Boolean).join(' · ') || '-'}
                    </td>
                    <td className="px-4 py-3">
                      {student.face_registered ? (
                        <span className="inline-flex px-2 py-1 text-xs font-medium rounded-full bg-green-100 text-green-700">
                          {t('students.face.registered', { count: student.sample_count })}
                        </span>
                      ) : (
                        <span className="inline-flex px-2 py-1 text-xs font-medium rounded-full bg-gray-100 text-gray-600">
                          {t('students.face.none')}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Link
                        to={`/register?student=${encodeURIComponent(student.id)}`}
                        className="inline-flex items-center px-3 py-1.5 rounded-lg bg-blue-600 text-white text-sm hover:bg-blue-700"
                      >
                        {student.face_registered ? t('students.actions.addSample') : t('students.actions.register')}
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

export default Students;
