import { Tooltip, message } from 'antd'
import { CheckCircleIcon, FileZipIcon, HardDrivesIcon, WarningIcon, XCircleIcon } from '../ui/icons'
import type { BuildResult } from '../../api/types'
import { VERIFY_META } from '../../utils/statusMeta'
import { hasBuildResult } from './stages'
import { formatImageSize } from '../../utils/bytes'
import BuildRecordFiles from './BuildRecordFiles'
import BuildRelease from './BuildRelease'
import BuildImage from './BuildImage'

/**
 * Verification, artifact and preflight checks of one build. Shared by the live
 * task page and the history page, which used to carry a copy each and drifted.
 */
export default function BuildResultPanel({ result, taskId, live = false }: {
  result: BuildResult | null | undefined; taskId?: string; live?: boolean
}) {
  if (!hasBuildResult(result)) return null
  const verify = result.verify ? VERIFY_META[result.verify.status] : null

  return (
    <div className="glass-card p-5 mb-6">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-base font-medium" style={{ color: 'var(--ink)' }}>
          Build result
        </h3>
        {verify && (
          <span
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium"
            style={{ backgroundColor: verify.bg, color: verify.color }}
          >
            {verify.icon}
            {verify.label}
          </span>
        )}
      </div>

      {result.verify?.target && result.verify.status !== 'skipped' && (
        <p className="text-xs mb-2" style={{ color: 'var(--ink-faint)' }}>
          {result.verify.target === 'image'
            ? `Smoke test: started the Docker image${result.verify.container ? ` as ${result.verify.container} (removed afterwards)` : ''}.`
            : 'Smoke test: ran the binary on the build host.'}
        </p>
      )}

      {verify && result.verify?.detail && (
        <div
          className="text-sm mb-4 px-3 py-2 rounded-lg"
          style={{ background: verify.bg, color: verify.color, lineHeight: 1.6 }}
        >
          {result.verify.detail}
        </div>
      )}

      {result.port_check?.message && (
        <div
          className="text-sm mb-4 px-3 py-2 rounded-lg flex items-start gap-2"
          style={{ background: 'color-mix(in srgb, var(--color-signal-500) 14%, transparent)', color: 'var(--color-signal-400)', lineHeight: 1.6 }}
          role="alert"
        >
          <WarningIcon style={{ marginTop: 3 }} />
          <span>
            {result.port_check.message}
            {result.port_check.suggested != null && (
              <>
                {' '}Suggested port: <b>{result.port_check.suggested}</b>.
              </>
            )}
          </span>
        </div>
      )}

      {result.artifact && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
          <div className="rounded-lg p-3 bg-void-950">
            <div className="text-xs mb-1" style={{ color: 'var(--ink-faint)' }}>
              <FileZipIcon className="mr-1" />
              Artifact size
            </div>
            <div className="text-lg font-semibold text-[var(--ink)]">{result.artifact.size_human}</div>
          </div>
          <div className="rounded-lg p-3 bg-void-950">
            <div className="text-xs mb-1" style={{ color: 'var(--ink-faint)' }}>
              File count
            </div>
            <div className="text-lg font-semibold" style={{ color: 'var(--ink)' }}>
              {result.artifact.file_count}
            </div>
          </div>
          {result.artifact.sha256 && (
            <div className="rounded-lg p-3 col-span-2 bg-void-950">
              <div className="text-xs mb-1" style={{ color: 'var(--ink-faint)' }}>
                SHA-256
              </div>
              <Tooltip title="Click to copy the full hash">
                <code
                  className="text-xs font-mono break-all cursor-pointer hover:text-cyber-300"
                  style={{ color: 'var(--ink-muted)' }}
                  onClick={() => {
                    navigator.clipboard?.writeText(result.artifact?.sha256 || '')
                    message.success('SHA-256 copied to clipboard.')
                  }}
                >
                  {result.artifact.sha256.slice(0, 32)}…
                </code>
              </Tooltip>
            </div>
          )}
        </div>
      )}

      {result.image && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
          <div className="rounded-lg p-3 col-span-2 md:col-span-3 bg-void-950 min-w-0">
            <div className="text-xs mb-1" style={{ color: 'var(--ink-faint)' }}>
              <HardDrivesIcon className="mr-1" />
              Docker image
            </div>
            <code className="text-sm font-mono break-all" style={{ color: 'var(--ink)' }}>
              {result.image.name}
            </code>
          </div>
          {result.image.size_bytes != null && (
            <div className="rounded-lg p-3 col-span-2 md:col-span-1 bg-void-950">
              <div className="text-xs mb-1" style={{ color: 'var(--ink-faint)' }}>
                Image size
              </div>
              <div className="text-lg font-semibold" style={{ color: 'var(--ink)' }}>
                {formatImageSize(result.image.size_bytes)}
              </div>
            </div>
          )}
          {result.image.run_command && (
            <div className="rounded-lg p-3 col-span-2 md:col-span-4 bg-void-950 min-w-0">
              <div className="flex items-center justify-between gap-2 mb-1">
                <span className="text-xs" style={{ color: 'var(--ink-faint)' }}>
                  Run it{result.image.user ? ` — runs as ${result.image.user}` : ''}
                </span>
                <button
                  type="button"
                  className="text-xs hover:text-cyber-300"
                  style={{ color: 'var(--ink-muted)' }}
                  onClick={() => {
                    navigator.clipboard?.writeText(result.image?.run_command || '')
                    message.success('Command copied.')
                  }}
                >
                  Copy
                </button>
              </div>
              <code className="text-xs font-mono break-all" style={{ color: 'var(--ink-muted)' }}>
                {result.image.run_command}
              </code>
            </div>
          )}
        </div>
      )}

      {result.records && taskId && <BuildRecordFiles records={result.records} taskId={taskId} />}
      {taskId && <BuildRelease taskId={taskId} live={live} />}
      {taskId && result.image && <BuildImage taskId={taskId} live={live} />}

      {result.isolation && (
        <p className="text-sm mb-4" style={{ color: 'var(--ink-muted)' }}>
          {result.isolation.isolated
            ? 'Isolated: ran as an account of its own.'
            : <><span style={{ color: 'var(--color-signal-400)' }}>Not isolated.</span> {result.isolation.reason}</>}
        </p>
      )}

      {result.compile_cache && (
        <p className="text-sm mb-4" style={{ color: 'var(--ink-muted)' }}>
          Compile cache: reused {result.compile_cache.hits} of {result.compile_cache.hits + result.compile_cache.compiled} C files.
        </p>
      )}

      {result.preflight && result.preflight.length > 0 && (
        <div>
          <div className="text-xs mb-2" style={{ color: 'var(--ink-faint)' }}>
            Preflight checks
          </div>
          <div className="space-y-1.5">
            {result.preflight.map((c) => (
              <div key={c.label} className="flex items-start gap-2 text-sm">
                <span
                  className={c.passed ? 'text-matrix-400' : c.critical ? 'text-alert-400' : 'text-signal-400'}
                  style={{ marginTop: 2 }}
                >
                  {c.passed ? <CheckCircleIcon /> : c.critical ? <XCircleIcon /> : <WarningIcon />}
                </span>
                <span className="w-28 flex-shrink-0" style={{ color: 'var(--ink)' }}>
                  {c.label}
                </span>
                <span className="text-xs flex-1 min-w-0 break-words" style={{ color: 'var(--ink-faint)', lineHeight: 1.6 }}>
                  {c.detail}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {result.report_file && (
        <div className="text-xs mt-4" style={{ color: 'var(--ink-faint)' }}>
          A build report was generated: <code style={{ color: 'var(--ink-muted)' }}>{result.report_file}</code>{' '}
          (included in the download).
        </div>
      )}
    </div>
  )
}
