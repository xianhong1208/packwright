import { useQuery } from '@tanstack/react-query'
import api from '../../api/client'
import type { IsolationStatus } from '../../api/types'

/**
 * Whether the code of a build can read this service's files. A server where it can
 * keeps building (BUILD_ISOLATION=auto), so this page is where it shows, with what
 * stands in the way.
 */
export default function BuildIsolation() {
  const { data } = useQuery<IsolationStatus>({
    queryKey: ['buildIsolation'],
    queryFn: async () => (await api.get('/monitoring/isolation')).data,
    refetchInterval: 60_000,
  })
  if (!data) return null
  return (
    <section className="glass-card p-5 mb-4" aria-labelledby="build-isolation">
      <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2">
        <h2 id="build-isolation" className="text-[17px] font-semibold m-0" style={{ color: 'var(--ink)' }}>Build isolation</h2>
        <span className="text-sm" style={{ color: data.available ? 'var(--color-teal-400)' : 'var(--color-signal-400)' }}>
          {data.available ? 'On' : 'Off'}
        </span>
      </div>
      <p className="m-0 text-sm" style={{ color: 'var(--ink-muted)' }}>
        {data.available ? (
          <>Each Git build runs as an account of its own and cannot read Packwright’s files or another build’s.{' '}
            {data.mode === 'required'
              ? 'Builds of a folder on this server cannot be isolated and are refused.'
              : 'Builds of a folder on this server run as the service’s account.'}</>
        ) : data.mode === 'required' ? (
          'This server cannot isolate builds, and BUILD_ISOLATION=required refuses the ones it cannot isolate: no build starts until this is fixed.'
        ) : (
          'Builds run as the service’s account: the code of any project built here can read Packwright’s .env and database, and other builds.'
        )}
      </p>
      {data.problems.length > 0 && (
        <ul className="m-0 mt-2 pl-5 text-sm break-words" style={{ color: 'var(--ink)' }}>
          {data.problems.map((problem) => <li key={problem}>{problem}</li>)}
        </ul>
      )}
      {data.notices.map((notice) => (
        <p key={notice} className="m-0 mt-2 text-[13px]" style={{ color: 'var(--ink-faint)' }}>{notice}</p>
      ))}
    </section>
  )
}
